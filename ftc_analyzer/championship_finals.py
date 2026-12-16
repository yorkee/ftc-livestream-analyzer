"""Discover a championship's true event and verify explicitly labeled finals.

Only official completed playoff results are accepted, never guessed division
winners or a presumed best-of-three length.
"""
from dataclasses import dataclass
import re
import requests

from .first_api import BASE_URL
from .match_labels import finals_number


@dataclass(frozen=True)
class FinalsContext:
    event_code: str
    # FIRST's official matchNumber + series, not the displayed Finals N.
    matches: tuple
    roster_event_codes: tuple = ()


def event_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9]+", value):
        raise ValueError("Invalid FIRST event code")
    return value.upper()


def resolve_finals_event(events, source):
    source = event_code(source)
    by_code = {}
    for entry in events:
        code = event_code(entry["code"])
        if code in by_code:
            raise ValueError("Duplicate FIRST event code")
        by_code[code] = entry
    if source not in by_code:
        raise ValueError("Recording event missing from FIRST directory")
    parent = by_code[source].get("divisionCode")
    if parent:
        parent = event_code(parent)
        if parent == source or parent not in by_code or by_code[parent].get("divisionCode"):
            raise ValueError("Invalid FIRST division relationship")
        return parent
    # A standalone event can also have explicit Finals N labels; verify them
    # against its own official results, never route to an unrelated event.
    return source


def fetch_finals_context(season, source, username, token):
    from .match_verification import fetch_official_matches
    response = requests.get(f"{BASE_URL}/{int(season)}/events",
                            auth=(username, token), timeout=45,
                            headers={"Accept": "application/json"})
    response.raise_for_status()
    events = response.json().get("events")
    if not isinstance(events, list):
        raise ValueError("Unexpected FIRST event directory")
    target = resolve_finals_event(events, source)
    matches = fetch_official_matches(season, target, username, token,
                                     level="playoff", allow_empty=True)
    divisions = {event_code(entry["code"]) for entry in events
                 if str(entry.get("divisionCode") or "").upper() == target}
    return FinalsContext(target, tuple(matches), tuple(sorted(divisions | {target})))


def official_final(matches, number):
    """Require an unambiguous explicit Finals description and official identity."""
    from .match_verification import integer, phase
    candidates = []
    for match in matches:
        if phase(match.get("tournamentLevel")) != "playoff":
            continue
        if finals_number(match.get("description")) != number:
            continue
        candidates.append(match)
    if not candidates:
        raise ValueError("Official championship final missing or not yet played")
    if len(candidates) != 1:
        raise ValueError("Official championship final ambiguous")
    match = candidates[0]
    match_number, series = integer(match["matchNumber"]), integer(match["series"])
    if match_number <= 0 or series <= 0:
        raise ValueError("Invalid official finals match/series identity")
    # Finals 2 and 3 can be games 2 and 3 of a single series. Keep
    # the raw official identity rather than turning the display label into
    # a series number. Accept either numbering layout only when the
    # explicit official description and unique identity also agree.
    if number not in (match_number, series):
        raise ValueError(
            f"Official Finals {number} disagrees with matchNumber={match_number}, series={series}")
    for other in matches:
        if other is match or phase(other.get("tournamentLevel")) != "playoff":
            continue
        if (integer(other["matchNumber"]), integer(other["series"])) == (match_number, series):
            raise ValueError("Official championship final identity is not unique")
    return match, match_number, series
