"""Validate live detection JSONL against FIRST schedules without publishing."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re


def alliances(match):
    sides = {"red": set(), "blue": set()}
    for team in match.get("teams", []):
        station = str(team.get("station", "")).lower()
        if team.get("surrogate") is True and not team.get("teamNumber"):
            continue
        for side in sides:
            if station.startswith(side):
                sides[side].add(int(team["teamNumber"]))
    return sides["red"], sides["blue"]


def validate(record, schedules):
    phase = str(record.get("match_phase", "")).lower()
    level = {"qualification": "qual", "qual": "qual", "playoff": "playoff", "finals": "finals"}.get(phase)
    if not level:
        return "schedule_not_found", "Unknown match phase"
    if schedules.get(level) is None:
        return "schedule_unavailable", "FIRST schedule unavailable"
    try:
        number = int(record["match_number"])
        red = set(map(int, record["red_team_numbers"]))
        blue = set(map(int, record["blue_team_numbers"]))
        if len(red) != 2 or len(blue) != 2 or red & blue:
            return "schedule_mismatch", "Expected four distinct teams"
    except (KeyError, TypeError, ValueError):
        return "schedule_mismatch", "Invalid match or team numbers"
    if level == "finals":
        from ftc_analyzer.championship_finals import official_final
        try:
            match, _, _ = official_final(schedules[level], number)
            candidates = [match]
        except (KeyError, TypeError, ValueError) as exc:
            return "schedule_not_found", str(exc)
    else:
        candidates = [m for m in schedules[level]
                      if str(m.get("matchNumber")) == str(number)]
    if not candidates:
        return "schedule_not_found", "Match number absent from schedule"
    complete = False
    for match in candidates:
        try:
            expected_red, expected_blue = alliances(match)
        except (KeyError, TypeError, ValueError):
            continue
        if len(expected_red) != 2 or len(expected_blue) != 2 or expected_red & expected_blue:
            continue
        complete = True
        if (red, blue) == (expected_red, expected_blue):
            return "schedule_validated", "Match number and both alliances agree"
    if not complete:
        return "schedule_unavailable", "Official alliances incomplete"
    return "schedule_mismatch", "Alliance assignments differ from official schedule"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--season", required=True, type=int)
    p.add_argument("--event", required=True)
    p.add_argument("--input", required=True, type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--schedule-json", type=Path, help="Offline fixture keyed by qual/playoff/finals")
    a = p.parse_args()
    output = a.output or a.input.with_name(a.input.stem + ".validated.jsonl")
    if output.resolve() == a.input.resolve():
        p.error("Output must differ from input")
    records = [json.loads(line) for line in a.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    if a.schedule_json:
        schedules = json.loads(a.schedule_json.read_text(encoding="utf-8"))
    else:
        from dotenv import load_dotenv
        from ftc_analyzer.first_api import fetch_event_schedule
        load_dotenv()
        username, token = os.getenv("FIRST_API_USERNAME"), os.getenv("FIRST_API_TOKEN")
        if not username or not token:
            p.error("Set FIRST_API_USERNAME and FIRST_API_TOKEN in .env")
        schedules = {}
        for level in ("qual", "playoff"):
            try:
                schedules[level] = fetch_event_schedule(a.season, a.event, level, username, token)
            except Exception as exc:
                print(f"{level}: schedule unavailable ({type(exc).__name__})")
                schedules[level] = None
        if any(str(record.get("match_phase")).lower() == "finals" for record in records):
            from ftc_analyzer.championship_finals import fetch_finals_context
            try:
                context = fetch_finals_context(a.season, a.event, username, token)
                schedules["finals"] = context.matches
            except Exception as exc:
                print(f"finals: official results unavailable ({type(exc).__name__})")
                schedules["finals"] = None
    counts = Counter()
    with output.open("x", encoding="utf-8") as out:
        for record in records:
            status, reason = validate(record, schedules)
            counts[status] += 1
            result = {**record, "schedule_validation": status,
                      "schedule_validation_reason": reason,
                      "validation_season": a.season, "validation_event_code": a.event,
                      "schedule_source": "fixture" if a.schedule_json else "FIRST",
                      "publication_eligible": False}
            out.write(json.dumps(result) + "\n")
            print(f'Match {record.get("match_number")}: {status} — {reason}')
    print(dict(counts))
    print(f"Report: {output}")


if __name__ == "__main__":
    main()
