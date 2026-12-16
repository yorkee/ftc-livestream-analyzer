"""Verify OCR occurrences against official FIRST match results."""
import re
from collections import defaultdict
from urllib.parse import urlsplit, parse_qs
import requests
from ftc_analyzer.first_api import BASE_URL

def fetch_official_matches(season, event_code, username, token, *, level="qual", allow_empty=False):
    if not re.fullmatch(r"[A-Za-z0-9]+", event_code):
        raise ValueError("Invalid FIRST event code")
    if level not in ("qual", "playoff"):
        raise ValueError("Invalid FIRST tournament level")
    matches = []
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
    if not matches and not allow_empty:
        raise ValueError("FIRST returned no official match results")
    return matches

def phase(value):
    return {"qual":"qualification", "qualification":"qualification",
            "playoff":"playoff", "elimination":"playoff", "elim":"playoff",
            "finals":"finals", "final":"finals"}.get(str(value).strip().lower())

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

def official_playoff(matches, number):
    """Resolve ordinary bracket labels without treating Finals N as playoff N."""
    from .match_labels import finals_number
    candidates = []
    for match in matches:
        if phase(match.get("tournamentLevel")) != "playoff":
            continue
        description = str(match.get("description") or "")
        if finals_number(description) is not None:
            continue
        # FIRST bracket labels include e.g. "Upper Bracket Round 1 Match M 1".
        label = re.search(r"\b(?:match\s+(?:M\s*)?|playoffs?\s+|M\s*)(\d+)\s*$", description, re.I)
        if not label or int(label[1]) != number:
            continue
        # FIRST may use matchNumber=1 and series=N, or matchNumber=N.
        if number not in (integer(match["matchNumber"]), integer(match["series"])):
            continue
        candidates.append(match)
    if len(candidates) != 1:
        raise ValueError("Official playoff match missing or ambiguous")
    chosen = candidates[0]
    identity = integer(chosen["matchNumber"]), integer(chosen["series"])
    if min(identity) <= 0 or sum(
        (integer(m["matchNumber"]), integer(m["series"])) == identity
        for m in matches if phase(m.get("tournamentLevel")) == "playoff"
    ) != 1:
        raise ValueError("Official playoff match identity is not unique")
    return chosen


def check_teams(row, window, observed, match, event, roster_lookup, mismatch_reason):
    from .truncation import correct_truncations
    teams = [integer(t["teamNumber"]) for t in match["teams"]]
    row["official_teams"] = sorted(teams)
    if len(teams) == len(set(teams)) == 4 and sorted(teams) == sorted(observed):
        return False
    try:
        audit = correct_truncations(window, observed, match["teams"], event, roster_lookup)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ValueError(f"{mismatch_reason}: {exc}") from exc
    row["truncation_correction"] = audit
    row["team_numbers_seen"] = sorted(teams)
    return True


def verify_windows(windows, official, season, event_code, expected_video_id, *, finals_context=None, finals_error=None,
                   playoff_official=None, playoff_error=None, roster_lookup=None):
    index = defaultdict(list)
    for match in official:
        p = phase(match.get("tournamentLevel"))
        if p is None:
            continue
        index[p, integer(match["matchNumber"])].append(match)
    report = []
    for window in windows:
        window = dict(window)
        # Re-verifying an exported report must re-evaluate the original evidence,
        # not mistake an assisted team set for exact OCR.
        previous = window.pop("truncation_correction", None)
        if previous is not None:
            window["team_numbers_seen"] = previous.get("original_ocr_teams") if isinstance(previous, dict) else None
        row = dict(window)
        # Never retain publication routing from imported/unverified metadata.
        for field in ("target_event_code", "official_match_number", "first_series", "validation_method", "duplicate_of_row"):
            row.pop(field, None)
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
            if v != expected_video_id or window.get("youtube_video_id") not in (None, v):
                raise ValueError("Video identity mismatch")
            start = integer(window["estimated_start_seconds"])
            observed = [integer(t) for t in window["team_numbers_seen"]]
            if len(observed) != 4 or len(set(observed)) != 4 or min(observed) <= 0:
                raise ValueError("Expected four distinct teams")
            key = phase(window.get("match_phase")), integer(window["match_number"])
            if key[0] not in ("qualification", "playoff", "finals") or key[1] <= 0:
                raise ValueError("Invalid match identity")
            if key[0] == "finals":
                from .championship_finals import official_final
                if (window.get("countdown_progression") is not True
                        or integer(window["start_estimate_samples"]) < 2):
                    raise ValueError("Finals require countdown evidence")
                if finals_context is None:
                    raise ValueError(finals_error or "FIRST championship finals context unavailable")
                match, match_number, series = official_final(finals_context.matches, key[1])
                def final_roster(code):
                    # Parent APIs can list only the finalists. Also rule out
                    # real teams registered in any participating division.
                    codes = finals_context.roster_event_codes or (code,)
                    if not roster_lookup:
                        return None
                    parts = [roster_lookup(c) for c in codes]
                    return set().union(*parts) if all(parts) else None
                repaired = check_teams(row, window, observed, match, finals_context.event_code,
                                       final_roster, "Official championship final team mismatch")
                row.update(verification_status="verified",
                           verification_reason="Official finals identity and roster-assisted truncation" if repaired else "Exact official finals label, match identity and team set",
                           target_event_code=finals_context.event_code,
                           official_match_number=match_number, first_series=series,
                           validation_method="first_finals",
                           youtube_video_id=v, youtube_link=f"https://www.youtube.com/watch?v={v}&t={start}s")
                continue
            if key[0] == "playoff":
                if playoff_official is not None:
                    match = official_playoff(playoff_official, key[1])
                    repaired = check_teams(row, window, observed, match, event_code.upper(),
                                           roster_lookup, "Official playoff team mismatch")
                    reason = "Official playoff identity and roster-assisted truncation" if repaired else "Exact official playoff match and team set"
                    method = "first_playoff"
                else:
                    if playoff_error:
                        raise ValueError(playoff_error)
                    reason = "Manually confirmed playoff; official match lookup skipped" if manual else "Playoff OCR evidence passed; official match lookup skipped"
                    method = "manual" if manual else "ocr"
                row.update(verification_status="ocr_validated", verification_reason=reason,
                           validation_method=method, youtube_video_id=v,
                           youtube_link=f"https://www.youtube.com/watch?v={v}&t={start}s")
                continue
            matches = index.get(key, [])
            row["official_available_match_numbers"] = sorted(n for p, n in index if p == key[0])
            row["official_candidate_count"] = len(matches)
            if not matches:
                raise ValueError("Official match missing")
            if len(matches) != 1:
                raise ValueError("Official match ambiguous")
            match = matches[0]
            repaired = check_teams(row, window, observed, match, event_code.upper(),
                                   roster_lookup, "Official team mismatch")
            row.update(verification_status="verified",
                       verification_reason="Official match identity and roster-assisted truncation" if repaired else "Exact official match and team set",
                       youtube_video_id=v, youtube_link=f"https://www.youtube.com/watch?v={v}&t={start}s")
        except (ValueError, TypeError, KeyError) as exc:
            row["verification_reason"] = str(exc)
    # Only validated occurrences can establish a canonical recording.
    groups = defaultdict(list)
    def signature(row):
        try:
            teams = tuple(sorted(integer(t) for t in row["team_numbers_seen"]))
            if len(teams) != 4 or len(set(teams)) != 4 or min(teams) <= 0:
                return None
            v = video_id(row.get("youtube_link"))
            if v != expected_video_id or row.get("youtube_video_id", v) != v:
                return None
            if row.get("season_year") != int(season) or str(row.get("event_code", event_code)).upper() != event_code.upper():
                return None
            return (v, phase(row.get("match_phase")), integer(row["match_number"]),
                    integer(row["estimated_start_seconds"]), teams)
        except (ValueError, TypeError, KeyError):
            return None

    keys = [signature(row) for row in report]
    for i, row in enumerate(report):
        if keys[i] is not None and row["verification_status"] in ("verified", "ocr_validated"):
            groups[keys[i]].append(i)
    for key, indices in groups.items():
        canonical = next((i for i in indices if report[i].get("manual_correction")), indices[0])
        for i, row in enumerate(report):
            if i != canonical and keys[i] == key:
                row.update(verification_status="duplicate",
                           verification_reason=f"Same match, teams and timestamp as row {canonical + 1}",
                           duplicate_of_row=canonical + 1)
        if len(indices) > 1:
            for i in range(indices[0] + 1, indices[-1]):
                row = report[i]
                other = keys[i]
                if (other is not None and other[:4] == key[:4] and other != key
                        and row["verification_status"] == "review"
                        and not row.get("manual_correction")):
                    row.update(verification_status="suspected_invalid",
                               verification_reason="Conflicting OCR teams between identical validated occurrences")
    return report


def verify_with_first(windows, official, season, event, video, username, token):
    """Cross-check archived identities; fetch complete rosters only for repairs."""
    from .truncation import fetch_event_roster
    rosters = {}
    def roster_lookup(code):
        if code not in rosters:
            try:
                rosters[code] = fetch_event_roster(season, code, username, token)
            except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
                rosters[code] = None
        return rosters[code]
    playoff_official = None
    playoff_error = None
    if any(phase(w.get("match_phase")) == "playoff" and
           w.get("eligible_for_verification") is True for w in windows):
        try:
            playoff_official = fetch_official_matches(season, event, username, token,
                                                      level="playoff", allow_empty=True)
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            playoff_error = f"FIRST playoff results unavailable ({type(exc).__name__}); retry verification"

    context = None
    error = None
    if any(phase(w.get("match_phase")) == "finals" and
           w.get("eligible_for_verification") is True for w in windows):
        from .championship_finals import fetch_finals_context
        try:
            context = fetch_finals_context(season, event, username, token)
        except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
            # Never publish finals on API failure; leave a reviewable report.
            error = f"FIRST championship finals unavailable ({type(exc).__name__})"
    return verify_windows(windows, official, season, event, video,
                          finals_context=context, finals_error=error, playoff_official=playoff_official,
                          playoff_error=playoff_error, roster_lookup=roster_lookup)


def verify_live_final(record, username, token):
    """Live finals are never OCR-only publications. Results may arrive later."""
    if not username or not token:
        raise ValueError("FIRST credentials required for live finals")
    window = dict(record, youtube_link=record.get("youtube_url"),
                  eligible_for_verification=True)
    row = verify_with_first([window], [], record["season_year"],
                            record["event_code"], record["youtube_video_id"],
                            username, token)[0]
    if row["verification_status"] != "verified":
        raise ValueError(row["verification_reason"])
    return row
