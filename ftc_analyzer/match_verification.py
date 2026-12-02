"""Verify OCR occurrences against official FIRST match results."""
import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit, parse_qs
import requests
from ftc_analyzer.first_api import BASE_URL

def fetch_official_matches(season, event_code, username, token):
    if not re.fullmatch(r"[A-Za-z0-9]+", event_code):
        raise ValueError("Invalid FIRST event code")
    matches = []
    for level in ("qual",):
        response = requests.get(f"{BASE_URL}/{int(season)}/matches/{event_code}",
                                params={"tournamentLevel": level},
                                auth=(username, token), timeout=45,
                                headers={"Accept": "application/json"})
        response.raise_for_status()
        payload = response.json()
        records = payload.get("matches", payload.get("Matches"))
        if not isinstance(records, list):
            raise ValueError(f"Unexpected FIRST {level} match results")
        for record in records:
            normalized = phase(record.get("tournamentLevel"))
            expected = phase(level)
            if normalized != expected:
                raise ValueError(f"Unexpected FIRST tournament level {record.get('tournamentLevel')!r} for {level} request")
            matches.append(record)
    if not matches:
        raise ValueError("FIRST returned no official match results")
    return matches

def phase(value):
    return {"qual":"qualification", "qualification":"qualification",
            "playoff":"playoff", "elimination":"playoff", "elim":"playoff"}.get(str(value).strip().lower())

def integer(value):
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError("Expected nonnegative integer")
    return int(value)

def video_id(url):
    p = urlsplit(url or "")
    if p.scheme != "https":
        raise ValueError("Expected HTTPS YouTube link")
    if p.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com") and p.path == "/watch":
        v = parse_qs(p.query).get("v", [""])[0]
    elif p.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com") and re.fullmatch(r"/(?:live|shorts)/[A-Za-z0-9_-]{11}/?", p.path):
        v = p.path.strip("/").split("/")[1]
    elif p.hostname == "youtu.be":
        v = p.path.strip("/")
    else:
        raise ValueError("Unsupported YouTube URL")
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", v):
        raise ValueError("Invalid YouTube video ID")
    return v

def verify_windows(windows, official, season, event_code, expected_video_id):
    index = defaultdict(list)
    for match in official:
        p = phase(match.get("tournamentLevel"))
        if p is None:
            continue
        index[p, integer(match["matchNumber"])].append(match)
    report = []
    for window in windows:
        row = dict(window)
        row.update(season_year=int(season), event_code=event_code.upper(),
                   verification_status="excluded", verification_reason="Not eligible",
                   official_teams=None, youtube_video_id=None)
        report.append(row)
        if window.get("eligible_for_verification") is not True:
            continue
        row["verification_status"] = "review"
        try:
            correction = window.get("manual_correction") or {}
            manual = correction.get("confirmed_played") is True and bool(str(correction.get("reason", "")).strip())
            if window.get("window_classification") != "played" or window.get("needs_review") is not False or (not manual and (window.get("countdown_progression") is not True or integer(window["start_estimate_samples"]) < 2)):
                raise ValueError("Insufficient gameplay evidence")
            if window.get("season_year", int(season)) != int(season) or str(window.get("event_code", event_code)).upper() != event_code.upper():
                raise ValueError("Embedded event metadata mismatch")
            v = video_id(window.get("youtube_link"))
            if v != expected_video_id or window.get("youtube_video_id", v) != v:
                raise ValueError("Video identity mismatch")
            start = integer(window["estimated_start_seconds"])
            observed = [integer(t) for t in window["team_numbers_seen"]]
            if len(observed) != 4 or len(set(observed)) != 4 or min(observed) <= 0:
                raise ValueError("Expected four distinct teams")
            key = phase(window.get("match_phase")), integer(window["match_number"])
            if key[0] not in ("qualification", "playoff") or key[1] <= 0:
                raise ValueError("Invalid match identity")
            if key[0] == "playoff":
                row.update(verification_status="ocr_validated",
                           verification_reason="Manually confirmed playoff; official match lookup skipped" if manual else "Playoff OCR evidence passed; official match lookup skipped",
                           validation_method="manual" if manual else "ocr",
                           youtube_video_id=v, youtube_link=f"https://www.youtube.com/watch?v={v}&t={start}s")
                continue
            matches = index.get(key, [])
            row["official_available_match_numbers"] = sorted(n for p, n in index if p == key[0])
            row["official_candidate_count"] = len(matches)
            if not matches:
                raise ValueError("Official match missing")
            if len(matches) != 1:
                raise ValueError("Official match ambiguous")
            match = matches[0]
            teams = [integer(t["teamNumber"]) for t in match["teams"]]
            row["official_teams"] = sorted(teams)
            if len(teams) != 4 or sorted(teams) != sorted(observed):
                raise ValueError("Official team mismatch")
            row.update(verification_status="verified", verification_reason="Exact official match and team set",
                       youtube_video_id=v, youtube_link=f"https://www.youtube.com/watch?v={v}&t={start}s")
        except (ValueError, TypeError, KeyError) as exc:
            row["verification_reason"] = str(exc)
    # Preserve separate plays; exact duplicate occurrences require review.
    counts = Counter((r["youtube_video_id"], r.get("match_phase"), r.get("match_number"), r.get("estimated_start_seconds"))
                     for r in report if r["verification_status"] in ("verified", "ocr_validated"))
    for r in report:
        if r["verification_status"] in ("verified", "ocr_validated") and counts[(r["youtube_video_id"], r.get("match_phase"), r.get("match_number"), r.get("estimated_start_seconds"))] > 1:
            r.update(verification_status="review", verification_reason="Duplicate occurrence")
    return report
