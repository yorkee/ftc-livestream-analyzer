"""Conservative, auditable repair of a single missing boundary digit.

Never infer a roster from a match number alone. No gameplay, identity, or
timestamp evidence is changed, and the original per-frame votes are retained.
"""
import re

import requests

from .first_api import BASE_URL


def fetch_event_roster(season, event_code, username, token):
    """Read the complete event-specific roster, checking every page."""
    from .match_verification import integer
    if not re.fullmatch(r"[A-Za-z0-9]+", event_code):
        raise ValueError("Invalid FIRST event code")
    roster = set()
    expected_total = expected_pages = None
    page = 1
    while True:
        response = requests.get(
            f"{BASE_URL}/{int(season)}/teams",
            params={"eventCode": event_code, "page": page},
            auth=(username, token), timeout=45, headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        records = payload["teams"]
        total, pages = integer(payload["teamCountTotal"]), integer(payload["pageTotal"])
        if (not isinstance(records, list) or not records or not 1 <= pages <= 100
                or integer(payload["pageCurrent"]) != page
                or integer(payload["teamCountPage"]) != len(records)):
            raise ValueError("Incomplete FIRST event roster page")
        if expected_total is None:
            expected_total, expected_pages = total, pages
        if (total, pages) != (expected_total, expected_pages):
            raise ValueError("FIRST event roster pagination changed")
        for record in records:
            number = integer(record["teamNumber"])
            if number <= 0 or number in roster:
                raise ValueError("Invalid or duplicate FIRST roster team")
            roster.add(number)
        if page == pages:
            break
        page += 1
    if len(roster) != expected_total:
        raise ValueError("Incomplete FIRST event roster")
    return roster


def boundary_digit_missing(observed, official):
    short, full = str(observed), str(official)
    return (len(short) >= 3 and len(full) == len(short) + 1
            and (full.startswith(short) or full.endswith(short)))


def correct_truncations(window, observed, official_records, event_code, roster_lookup):
    """Return an audit record only when every mismatch is independently justified.

    Raises ValueError for a reason that can be displayed in review. A full event
    roster (not just four scheduled teams) is mandatory.
    """
    from .match_verification import integer
    expected = {integer(t["teamNumber"]) for t in official_records}
    observed = set(observed)
    if len(official_records) != 4 or len(expected) != 4 or min(expected) <= 0:
        raise ValueError("Official match does not contain four distinct teams")
    if window.get("manual_correction") or window.get("first_assisted_correction"):
        raise ValueError("Previously edited identity requires manual review")
    exact_teams = observed & expected
    if not exact_teams:
        raise ValueError("Truncation requires at least one exact team anchor")
    short, missing = observed - expected, expected - observed
    if any(not any(boundary_digit_missing(a, b) for b in missing) for a in short):
        raise ValueError("Team mismatch is not exclusively single boundary-digit truncation")
    frames = integer(window.get("frames_seen", 0))
    votes = {integer(t): integer(n) for t, n in (window.get("team_number_votes") or {}).items()}
    if (frames < 3 or any(n > frames for n in votes.values())
            or any(votes.get(t, 0) < 3 or votes.get(t, 0) * 3 < frames * 2 for t in observed)):
        raise ValueError("Truncation lacks two-thirds frame agreement (minimum three votes per team)")
    roster = roster_lookup(event_code) if roster_lookup else None
    if not roster or not expected <= roster:
        raise ValueError("Complete official event roster unavailable for truncation check")
    if any(t in roster for t in short):
        raise ValueError("Mismatched OCR team is a real participant; no automatic correction")
    if any(t in roster - expected and n >= 2 and n * 4 >= frames for t, n in votes.items()):
        raise ValueError("Conflicting event team appears in at least one-quarter of frames")
    replacements = {}
    for t in sorted(short):
        candidates = {c for c in roster if boundary_digit_missing(t, c)}
        if len(candidates) != 1 or not candidates <= missing:
            raise ValueError(f"OCR team {t} has no unique missing-team completion in the event roster")
        replacements[t] = candidates.pop()
    if set(replacements.values()) != missing or len(replacements) != len(missing):
        raise ValueError("Truncation completions are not one-to-one")

    # New windows retain alliance votes. Older windows still require an
    # exact anchor and the full-roster checks, but have no side information.
    sides = window.get("team_alliance_votes")
    official_sides = {}
    for record in official_records:
        station = str(record.get("station") or "").lower()
        if station.startswith(("red", "blue")):
            official_sides[integer(record["teamNumber"])] = "red" if station.startswith("red") else "blue"
    if sides and len(official_sides) == 4:
        for t in observed:
            side = official_sides[replacements.get(t, t)]
            wrong = "blue" if side == "red" else "red"
            def side_votes(color):
                data = sides.get(color, {})
                return integer(data.get(str(t), data.get(t, 0)))
            if side_votes(side) * 3 < frames * 2 or side_votes(wrong) * 4 >= frames:
                raise ValueError(f"Alliance evidence disagrees or is insufficient for OCR team {t}")

    return {
        "method": "single_boundary_digit_v2", "event_code": event_code,
        "exact_teams": sorted(exact_teams),
        "original_ocr_teams": sorted(observed), "official_teams": sorted(expected),
        "frames_seen": frames, "event_roster_size": len(roster),
        "alliance_checked": bool(sides and len(official_sides) == 4),
        "replacements": [{"ocr": a, "official": b, "votes": votes[a]} for a, b in replacements.items()],
    }
