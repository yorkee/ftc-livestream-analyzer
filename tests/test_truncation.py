"""Regression tests for conservative single-boundary-digit corrections."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import requests

from ftc_analyzer.match_verification import verify_windows, verify_with_first
from ftc_analyzer.championship_finals import FinalsContext
from ftc_analyzer.truncation import fetch_event_roster
from ftc_analyzer.publication import prepare_report
from ftc_analyzer.first_assisted import suggest_corrections

EVENT, VIDEO = "TEST", "abcdefghijk"
EXPECTED = [10024, 16182, 11846, 19250]
SEEN = [10024, 16182, 1184, 1925]


def match(n, teams=EXPECTED, level="qual", description=None, series=1):
    return dict(tournamentLevel=level, matchNumber=n, series=series,
                description=description,
                teams=[dict(teamNumber=t, station=side) for t, side in
                       zip(teams, ("Red1", "Red2", "Blue1", "Blue2"))])


def window(teams=SEEN, **kwargs):
    return dict(dict(match_number=1, match_phase="qualification",
                     team_numbers_seen=teams, team_number_votes={str(t): 20 for t in teams},
                     frames_seen=20, estimated_start_seconds=123, start_estimate_samples=3,
                     window_classification="played", needs_review=False,
                     eligible_for_verification=True, countdown_progression=True,
                     youtube_link=f"https://www.youtube.com/watch?v={VIDEO}&t=123s"), **kwargs)


def verify(w, roster=None, official=None, **kwargs):
    return verify_windows([w], official if official is not None else [match(1)], 2026, EVENT, VIDEO,
                          roster_lookup=lambda _: set(EXPECTED if roster is None else roster),
                          **kwargs)[0]


class TruncationTests(unittest.TestCase):
    def test_leading_trailing_correction_and_audit(self):
        w = window([10024, 16182, 1184, 9250])
        row = verify(w)
        self.assertEqual(row["verification_status"], "verified")
        self.assertEqual(row["truncation_correction"]["original_ocr_teams"], sorted(w["team_numbers_seen"]))
        self.assertEqual(row["team_numbers_seen"], sorted(EXPECTED))
        self.assertEqual(row["team_number_votes"], w["team_number_votes"])
        self.assertEqual(row["estimated_start_seconds"], 123)
        self.assertEqual(w["team_numbers_seen"], [10024, 16182, 1184, 9250])
        self.assertEqual(prepare_report([row])["p_windows"], [row])
        self.assertEqual(verify(row)["truncation_correction"], row["truncation_correction"])
        self.assertEqual(verify(row, roster=[])["verification_status"], "review")

    def test_one_exact_team_three_unique_boundary_truncations(self):
        seen = [10024, 6182, 1184, 9250]
        row = verify(window(seen))
        self.assertEqual(row["verification_status"], "verified")
        self.assertEqual(row["team_numbers_seen"], sorted(EXPECTED))
        self.assertEqual(row["truncation_correction"]["exact_teams"], [10024])
        self.assertEqual({x["ocr"]: x["official"] for x in row["truncation_correction"]["replacements"]},
                         {6182: 16182, 1184: 11846, 9250: 19250})
        self.assertEqual(verify(row)["truncation_correction"], row["truncation_correction"])
        for roster in (EXPECTED+[6182], EXPECTED+[26182], EXPECTED+[92501]):
            with self.subTest(roster=roster):
                self.assertEqual(verify(window(seen), roster=roster)["verification_status"], "review")
        weak_votes = {str(t): 20 if t != 6182 else 13 for t in seen}
        self.assertEqual(verify(window(seen, team_number_votes=weak_votes))["verification_status"], "review")

    def test_zero_exact_teams_stays_in_review(self):
        row = verify(window([1002, 6182, 1184, 9250]))
        self.assertEqual(row["verification_status"], "review")
        self.assertNotIn("truncation_correction", row)
        self.assertIn("at least one exact team anchor", row["verification_reason"])

    def test_real_participant_or_ambiguous_completion(self):
        for roster in (EXPECTED+[1184], EXPECTED+[21184], EXPECTED+[19251], []):
            with self.subTest(roster=roster):
                row = verify(window(), roster=roster)
                self.assertEqual(row["verification_status"], "review")
                self.assertNotIn("truncation_correction", row)
                self.assertEqual(row["team_numbers_seen"], SEEN)

    def test_user_example_does_not_guess_unrelated_number(self):
        row = verify(window([1184,1925,10024,16182]),
                     roster=[10024,11618,11846,19250],
                     official=[match(1,[10024,11618,11846,19250])])
        self.assertEqual(row["verification_status"], "review")
        self.assertNotIn("truncation_correction", row)

    def test_votes_and_contradictory_team(self):
        for votes in ({str(t): 20 if t != 1184 else 13 for t in SEEN},
                      {**{str(t): 20 for t in SEEN}, "25252": 5}, {}):
            with self.subTest(votes=votes):
                self.assertEqual(verify(window(team_number_votes=votes),
                                        roster=EXPECTED+[25252])["verification_status"], "review")
        self.assertEqual(verify(window(frames_seen=2, team_number_votes={str(t):2 for t in SEEN}))["verification_status"], "review")

    def test_alliance_checks(self):
        sides = dict(red={"10024":20,"16182":20},blue={"1184":20,"1925":20})
        row = verify(window(team_alliance_votes=sides))
        self.assertTrue(row["truncation_correction"]["alliance_checked"])
        self.assertEqual(verify(window(team_alliance_votes=dict(red=sides["blue"],blue=sides["red"])))["verification_status"], "review")

    def test_no_override_of_gameplay_or_prior_edit(self):
        for kw in (dict(eligible_for_verification=False), dict(countdown_progression=False),
                   dict(first_assisted_correction={"reason":"prior"}), dict(manual_correction={"reason":"prior"})):
            row = verify(window(**kw))
            self.assertNotIn("truncation_correction", row)
            self.assertNotIn(row["verification_status"], ("verified", "ocr_validated"))

    def test_playoff_and_finals_publishing_identity(self):
        p = match(1, level="playoff", description="Upper Bracket Round 1 Match M 1")
        row = verify(window(match_phase="playoff"), playoff_official=[p])
        self.assertEqual(row["verification_status"], "ocr_validated")
        self.assertEqual(row["validation_method"], "first_playoff")
        self.assertIn("truncation_correction", prepare_report([row])["p_windows"][0])
        # Explicit finals labels do not match an ordinary playoff.
        f = match(1, level="playoff", description="Finals 1")
        self.assertEqual(verify(window(match_phase="playoff"), playoff_official=[f])["verification_status"], "review")
        final = verify(window(match_phase="finals"), finals_context=FinalsContext("PARENT",(f,)))
        self.assertEqual(final["verification_status"], "verified")
        self.assertEqual(final["target_event_code"], "PARENT")
        self.assertEqual(final["truncation_correction"]["event_code"], "PARENT")
        self.assertEqual(prepare_report([final])["p_windows"], [final])

    def test_api_failure_does_not_assume_roster_or_playoff(self):
        with patch("ftc_analyzer.truncation.fetch_event_roster", side_effect=requests.Timeout) as fetch:
            rows = verify_with_first([window(), window()], [match(1)], 2026, EVENT, VIDEO, "user","token")
        fetch.assert_called_once()
        self.assertTrue(all(r["verification_status"] == "review" for r in rows))
        with patch("ftc_analyzer.match_verification.fetch_official_matches", side_effect=requests.Timeout):
            row = verify_with_first([window(match_phase="playoff")], [], 2026, EVENT, VIDEO, "user","token")[0]
        self.assertEqual(row["verification_status"], "review")

    def test_exact_does_not_fetch_roster(self):
        with patch("ftc_analyzer.truncation.fetch_event_roster") as fetch:
            row = verify_with_first([window(EXPECTED)], [match(1)], 2026, EVENT, VIDEO, "user","token")[0]
        self.assertEqual(row["verification_status"], "verified")
        fetch.assert_not_called()

    def test_unrelated_fourth_team_never_bulk_corrected(self):
        w = window([10024,16182,11846,55555])
        suggestions = suggest_corrections([w], [match(1)], 2026, EVENT, VIDEO)
        self.assertEqual(suggestions[0]["confidence"], "review")

    def test_actual_nw_marie_saved_ocr_report(self):
        fixture = json.loads((Path(__file__).parent / "fixtures/nw_marie_truncation.json").read_text())
        rows = fixture["windows"]
        qualifiers = [match(int(n), teams) for n, teams in fixture["qualifications"].items()]
        playoffs = [match(1, x["teams"], "playoff", x["label"], x["n"]) for x in fixture["playoffs"]]
        finals = FinalsContext("USMINWCMP", tuple(
            match(n,[5957,10255,10653,15104],"playoff",f"Finals {n}") for n in (1,2)))
        report = verify_windows(rows, qualifiers, 2026, fixture["event_code"], fixture["video_id"],
                                roster_lookup=lambda code: set(fixture["roster"]),
                                playoff_official=playoffs, finals_context=finals)
        corrected = [(r["match_phase"],r["match_number"]) for r in report if r.get("truncation_correction")
                     and r["verification_status"] in ("verified","ocr_validated")]
        self.assertEqual(corrected, [("qualification",n) for n in (47,50,51,52,55,56,58,61,65,68,70)] +
                         [("playoff",n) for n in (1,3,5,9)])
        self.assertEqual(sum(r["verification_status"] in ("verified","ocr_validated") for r in report),34)
        self.assertEqual(sum(r["verification_status"] == "review" for r in report),5)
        self.assertEqual(sum(r["verification_status"] == "duplicate" for r in report),2)
        self.assertEqual([r["duplicate_of_row"] for r in report if r["verification_status"] == "duplicate"], [31,31])
        self.assertEqual([r["match_number"] for r in report if r["match_phase"] == "finals" and
                          r["verification_status"] == "verified"],[1,2])
        for before, after in zip(rows, report):
            self.assertEqual(before["estimated_start_seconds"], after["estimated_start_seconds"])
            self.assertEqual(before["team_number_votes"], after["team_number_votes"])

    def test_finals_check_all_division_rosters(self):
        f = match(1, level="playoff", description="Finals 1")
        context = FinalsContext("PARENT", (f,), ("PARENT","DIV1","DIV2"))
        rosters = {"PARENT":set(EXPECTED), "DIV1":{10024,11846}, "DIV2":{16182,19250,1184}}
        result = verify_windows([window(match_phase="finals")], [], 2026, EVENT, VIDEO,
                                finals_context=context, roster_lookup=rosters.get)[0]
        self.assertEqual(result["verification_status"], "review")
        self.assertIn("real participant",result["verification_reason"])

    def test_roster_pagination_and_incomplete_data(self):
        def page(n, teams):
            r = Mock()
            r.json.return_value = dict(teams=[{"teamNumber":t} for t in teams], pageCurrent=n,
                                       pageTotal=2, teamCountTotal=4, teamCountPage=len(teams))
            return r
        with patch("ftc_analyzer.truncation.requests.get",side_effect=[page(1,EXPECTED[:2]),page(2,EXPECTED[2:])]) as get:
            self.assertEqual(fetch_event_roster(2026,EVENT,"u","t"),set(EXPECTED))
            self.assertEqual([c.kwargs["params"] for c in get.call_args_list],
                             [{"eventCode":EVENT,"page":1},{"eventCode":EVENT,"page":2}])
        with patch("ftc_analyzer.truncation.requests.get",side_effect=[page(1,EXPECTED[:2]),page(2,EXPECTED[2:3])]):
            with self.assertRaises(ValueError):
                fetch_event_roster(2026,EVENT,"u","t")


if __name__ == "__main__":
    unittest.main()
