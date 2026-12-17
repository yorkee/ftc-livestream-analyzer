"""A verified recording resolves redundant OCR windows, not independent replays."""
import unittest

from ftc_analyzer.match_verification import verify_windows
from ftc_analyzer.publication import prepare_report
from ftc_analyzer.queue_publication import publication_summary


VIDEO = "abcdefghijk"
EVENT = "TEST"
ROSTER = [10024, 16182, 11846, 19250]
OTHER = [4321, 7654, 8765, 12345]


def official(number=1, teams=ROSTER, level="qual", description=None):
    return dict(tournamentLevel=level, matchNumber=number, series=number,
                description=description, teams=[{"teamNumber": t} for t in teams])


def window(**kwargs):
    return dict(dict(match_number=1, match_phase="qualification",
                     team_numbers_seen=ROSTER, estimated_start_seconds=200,
                     first_seen_seconds=190, last_seen_seconds=360, frames_seen=17,
                     eligible_for_verification=True, window_classification="played",
                     countdown_progression=True, start_estimate_samples=3, needs_review=False,
                     season_year=2026, event_code=EVENT,
                     youtube_link=f"https://www.youtube.com/watch?v={VIDEO}&t=200s"), **kwargs)


def verify(rows, matches=None, **kwargs):
    return verify_windows(rows, [official()] if matches is None else matches,
                          2026, EVENT, VIDEO, **kwargs)


class DuplicateOccurrenceTests(unittest.TestCase):
    def test_same_match_nearby_and_mismatched_ocr_ignored(self):
        rows = [window(team_numbers_seen=OTHER, estimated_start_seconds=199),
                window(), window(estimated_start_seconds=215, frames_seen=6)]
        report = verify(rows)
        self.assertEqual([r["verification_status"] for r in report],
                         ["duplicate", "verified", "duplicate"])
        self.assertEqual([report[i]["duplicate_of_row"] for i in (0, 2)], [2, 2])
        self.assertEqual(report[0]["duplicate_original_status"], "review")
        self.assertEqual(report[0]["team_numbers_seen"], OTHER)
        self.assertIn("Official team mismatch", report[0]["duplicate_original_reason"])
        self.assertEqual(len(prepare_report(report)["p_windows"]), 1)
        summary = publication_summary(report, {"insert_count": 1})
        self.assertEqual(summary["publication_status"], "published")
        self.assertEqual(summary["verification_review_count"], 0)
        self.assertEqual(summary["duplicate_ignored_count"], 2)

    def test_wrong_label_with_same_roster_and_start_is_duplicate(self):
        rows = [window(), window(match_number=2, estimated_start_seconds=202)]
        report = verify(rows, [official(), official(2, OTHER)])
        self.assertEqual([r["verification_status"] for r in report], ["verified", "duplicate"])
        self.assertEqual(report[1]["duplicate_of_row"], 1)
        # A separate official result must never be collapsed just because it
        # starts near another recording.
        report = verify([rows[0], window(match_number=2, team_numbers_seen=OTHER, estimated_start_seconds=202)],
                        [official(), official(2, OTHER)])
        self.assertEqual([r["verification_status"] for r in report], ["verified", "verified"])

    def test_replay_at_distinct_start_preserved(self):
        report = verify([window(), window(estimated_start_seconds=520),
                         window(estimated_start_seconds=544, team_numbers_seen=OTHER)])
        self.assertEqual([r["verification_status"] for r in report], ["verified", "verified", "review"])

    def test_other_video_event_phase_and_manual_edit_not_ignored(self):
        report = verify([window(),
                         window(youtube_link="https://www.youtube.com/watch?v=zyxwvutsrqp"),
                         window(event_code="OTHER"),
                         window(match_phase="finals"),
                         window(team_numbers_seen=OTHER, manual_correction={"reason": "manual"})])
        self.assertEqual([r["verification_status"] for r in report],
                         ["verified", "review", "review", "review", "review"])

    def test_no_verified_anchor_does_not_ignore_review(self):
        report = verify([window(team_numbers_seen=OTHER), window(team_numbers_seen=OTHER)])
        self.assertEqual([r["verification_status"] for r in report], ["review", "review"])
        report = verify([window(match_phase="playoff"),
                         window(match_phase="playoff", needs_review=True, team_numbers_seen=OTHER)], [])
        self.assertEqual([r["verification_status"] for r in report], ["ocr_validated", "review"])

    def test_first_verified_playoff_can_ignore_review(self):
        report = verify([window(match_phase="playoff"),
                         window(match_phase="playoff", team_numbers_seen=OTHER)], [],
                        playoff_official=[official(1, level="playoff", description="Playoff Match 1")])
        self.assertEqual([r["verification_status"] for r in report], ["ocr_validated", "duplicate"])

    def test_excluded_timerless_fragment_inside_verified_window(self):
        report = verify([window(),
                         window(eligible_for_verification=False, estimated_start_seconds=None,
                                countdown_progression=False, first_seen_seconds=230, last_seen_seconds=240),
                         window(eligible_for_verification=False, estimated_start_seconds=None,
                                countdown_progression=False, first_seen_seconds=500, last_seen_seconds=510)])
        self.assertEqual([r["verification_status"] for r in report], ["verified", "duplicate", "excluded"])

    def test_reverification_recalculates_duplicate_status(self):
        report = verify([window(), window(team_numbers_seen=OTHER)])
        self.assertEqual(report[1]["verification_status"], "duplicate")
        report = verify(report, [])
        self.assertEqual([r["verification_status"] for r in report], ["review", "review"])
        self.assertNotIn("duplicate_of_row", report[1])
        self.assertNotIn("duplicate_original_reason", report[1])

    def test_ambiguous_nearby_anchors_do_not_hide_review(self):
        report = verify([window(estimated_start_seconds=200), window(estimated_start_seconds=230),
                         window(estimated_start_seconds=215, team_numbers_seen=OTHER)])
        self.assertEqual([r["verification_status"] for r in report], ["verified", "verified", "review"])


if __name__ == "__main__":
    unittest.main()
