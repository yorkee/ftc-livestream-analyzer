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
        for field in ("target_event_code", "official_match_number", "first_series", "validation_method",
                      "duplicate_of_row", "duplicate_original_status", "duplicate_original_reason"):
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
    mark_duplicate_occurrences(report, windows, season, event_code, expected_video_id)
    return report


# Match the publication RPC's existing-occurrence tolerance. A match identity
# alone is not enough: a replay or another stream can be a distinct recording.
DUPLICATE_START_TOLERANCE = 15


def mark_duplicate_occurrences(report, sources, season, event, expected_video):
    """Ignore redundant OCR windows only after an accepted occurrence exists.

    Use original source metadata (review rows intentionally have no published
    video ID). Keep independent starts and ambiguous cases, and preserve all
    original evidence and the previous reason in the report.
    """
    accepted = {"verified", "ocr_validated"}

    def optional_integer(value):
        try:
            return integer(value)
        except (ValueError, TypeError):
            return None

    def source_key(source, row):
        try:
            v = video_id(source.get("youtube_link"))
            if (v != expected_video or source.get("youtube_video_id") not in (None, v)
                    or source.get("season_year", int(season)) != int(season)
                    or str(source.get("event_code", event)).upper() != event.upper()):
                return None
            p, n = phase(row.get("match_phase")), integer(row["match_number"])
            if p not in ("qualification", "playoff", "finals") or n <= 0:
                return None
            return (v, p, n)
        except (ValueError, TypeError, KeyError):
            return None

    def team_set(row, field="team_numbers_seen"):
        try:
            teams = tuple(sorted(integer(t) for t in row[field]))
            return teams if len(teams) == len(set(teams)) == 4 and min(teams) > 0 else None
        except (ValueError, TypeError, KeyError):
            return None

    def first_verified(row):
        teams = team_set(row)
        return (teams is not None and teams == team_set(row, "official_teams")
                and (row["verification_status"] == "verified"
                     or row.get("validation_method") == "first_playoff"))

    def mark_duplicate(i, canonical, reason):
        row = report[i]
        row.update(duplicate_original_status=row["verification_status"],
                   duplicate_original_reason=row["verification_reason"],
                   verification_status="duplicate",
                   verification_reason=f"{reason} (row {canonical + 1})",
                   duplicate_of_row=canonical + 1)

    keys = [source_key(source, row) for source, row in zip(sources, report)]
    starts = [optional_integer(r.get("estimated_start_seconds")) for r in report]
    teams = [team_set(r) for r in report]
    def near_start(i, j):
        return (starts[i] is not None and starts[j] is not None
                and abs(starts[i] - starts[j]) <= DUPLICATE_START_TOLERANCE)

    # Prefer manual confirmation and stronger verified evidence to an OCR-only
    # occurrence. Keep exactly one canonical row per nearby start and roster.
    groups = defaultdict(list)
    for i, row in enumerate(report):
        if (keys[i] is not None and starts[i] is not None and teams[i] is not None
                and row["verification_status"] in accepted):
            groups[keys[i], teams[i]].append(i)

    def quality(i):
        row = report[i]
        return (not bool(row.get("manual_correction")), not first_verified(row),
                bool(row.get("truncation_correction")),
                -(optional_integer(row.get("frames_seen")) or 0),
                -(optional_integer(row.get("start_estimate_samples")) or 0), i)

    canonical_rows = []
    for indices in groups.values():
        retained = []
        for i in sorted(indices, key=quality):
            matches = [j for j in retained if near_start(i, j)]
            if matches:
                canonical = min(matches, key=lambda j: (abs(starts[i] - starts[j]), quality(j)))
                mark_duplicate(i, canonical, "Same match, teams and nearby start as verified occurrence")
            else:
                retained.append(i)
                canonical_rows.append(i)

    # A FIRST-confirmed recording can also establish that a nearby OCR error
    # is a redundant observation, even if the OCR team set or label is wrong.
    # Never suppress a separate played occurrence or an explicit manual edit.
    for i, row in enumerate(report):
        if (keys[i] is None or row["verification_status"] not in ("review", "excluded")
                or row.get("manual_correction") or row.get("first_assisted_correction")):
            continue
        matches = []
        for j in canonical_rows:
            if keys[i][:2] != keys[j][:2]:
                continue
            same_identity = keys[i] == keys[j]
            same_teams = teams[i] is not None and teams[i] == teams[j]
            if near_start(i, j):
                if same_identity and same_teams:
                    matches.append(j)
                elif first_verified(report[j]) and (same_identity or same_teams):
                    matches.append(j)
            elif (starts[i] is None and same_identity and same_teams
                  and first_verified(report[j]) and row.get("countdown_progression") is not True):
                # A timerless scoreboard fragment contained inside the verified
                # observation's time window is not a second played match.
                first, last = (optional_integer(row.get(k)) for k in ("first_seen_seconds", "last_seen_seconds"))
                anchor_first, anchor_last = (optional_integer(report[j].get(k)) for k in ("first_seen_seconds", "last_seen_seconds"))
                if (None not in (first, last, anchor_first, anchor_last)
                        and anchor_first <= first <= last <= anchor_last):
                    matches.append(j)
        if len(matches) == 1:
            mark_duplicate(i, matches[0], "Redundant OCR observation of an already verified recording")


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
