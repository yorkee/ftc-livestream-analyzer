"""Suggest identity corrections without manufacturing gameplay evidence."""
from copy import deepcopy
from collections import Counter
from ftc_analyzer.match_verification import phase, integer, video_id

def suggest_corrections(windows, official, season, event, expected_video_id):
    candidates = []
    for match in official:
        try:
            if phase(match.get("tournamentLevel")) != "qualification":
                continue
            number = integer(match["matchNumber"])
            teams = tuple(sorted(integer(t["teamNumber"]) for t in match["teams"]))
            if number > 0 and len(teams) == len(set(teams)) == 4 and min(teams) > 0:
                candidates.append((number, teams))
        except (KeyError, ValueError, TypeError):
            continue
    number_counts = Counter(n for n, _ in candidates)
    suggestions = []
    for i, row in enumerate(windows):
        try:
            if row.get("manual_correction") or phase(row.get("match_phase")) in ("playoff", "finals"):
                continue
            if row.get("window_classification") == "waiting":
                continue
            if row.get("season_year", int(season)) != int(season) or str(row.get("event_code", event)).upper() != event.upper():
                continue
            if video_id(row.get("youtube_link")) != expected_video_id or row.get("youtube_video_id", expected_video_id) != expected_video_id:
                continue
            number = integer(row["match_number"])
            observed = {integer(t) for t in row["team_numbers_seen"]}
            evidence = (row.get("countdown_progression") is True and
                        integer(row.get("start_estimate_samples", 0)) >= 2 and
                        row.get("estimated_start_seconds") is not None)
            if evidence:
                integer(row["estimated_start_seconds"])
            exact = [(n,t) for n,t in candidates if set(t) == observed]
            near = [(n,t) for n,t in candidates if n == number and len(observed & set(t)) >= 3]
            choices = set(exact + near)
            if len(choices) != 1:
                continue
            n, teams = next(iter(choices))
            if number_counts[n] != 1:
                continue
            if n == number and set(teams) == observed and row.get("eligible_for_verification") is True:
                continue
            high = set(teams) == observed and evidence and phase(row.get("match_phase")) == "qualification" and row.get("window_classification") == "played" and row.get("needs_review") is False
            suggestions.append(dict(row=i, match_number=n, teams=list(teams),
                confidence="high" if high else "review",
                reason="Exact official team set" if set(teams)==observed else "Match number and at least three official teams agree"))
        except (ValueError, TypeError, KeyError):
            continue
    # Multiple candidate occurrences of a match are never bulk corrected.
    proposed = {s["row"]: s["match_number"] for s in suggestions}
    occurrences = Counter()
    for i, row in enumerate(windows):
        if i in proposed:
            occurrences[proposed[i]] += 1
        elif phase(row.get("match_phase")) == "qualification" and row.get("eligible_for_verification") is True:
            try:
                occurrences[integer(row["match_number"])] += 1
            except (ValueError, TypeError, KeyError):
                pass
    for s in suggestions:
        if occurrences[s["match_number"]] > 1:
            s["confidence"] = "review"
            s["reason"] += "; multiple occurrences, inspect video"
    return suggestions

def apply_correction(row, suggestion):
    """Only change identity; preserve timestamps, eligibility and original OCR."""
    edited = deepcopy(row)
    edited["first_assisted_correction"] = {
        "original": deepcopy(row.get("first_assisted_correction", {}).get("original", row)),
        "reason": suggestion["reason"],
        "confidence": suggestion["confidence"],
    }
    edited.pop("truncation_correction", None)
    edited.update(match_number=suggestion["match_number"], match_phase="qualification",
                  team_numbers_seen=list(suggestion["teams"]))
    return edited
