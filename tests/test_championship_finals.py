"""Regression for FTC Michigan SE championship finals and ordinary matches."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from tempfile import TemporaryDirectory

from ftc_analyzer.championship_finals import FinalsContext, resolve_finals_event, fetch_finals_context
from ftc_analyzer.match_verification import verify_windows, verify_with_first, verify_live_final
from ftc_analyzer.publication import prepare_report
from ftc_analyzer.queue_publication import auto_publish
from ftc_analyzer.competition_queue import CompetitionQueue, rebuild_saved_job_windows
from ftc_analyzer.video_ocr import build_observed_match_windows, detect_match_number
from live_capture import parse_label

PARENT = "USMISECMP"
WOODIE = PARENT + "WF"
MARIE = PARENT + "MC"
VIDEO = "KCJcjR78468"
TEAMS = [10016, 10644, 13684, 24253]
EVENTS = [{"code": PARENT}, {"code": WOODIE, "divisionCode": PARENT},
          {"code": MARIE, "divisionCode": PARENT}, {"code": "OTHER"}]


def official(n, teams=TEAMS):
    # Fixture mirrors FIRST public Finals 1/1, 1/2, 1/3 URLs; actual
    # authenticated response still needs a DEV smoke test.
    return dict(tournamentLevel="playoff", description=f"Finals {n}",
                matchNumber=n, series=1, teams=[{"teamNumber": t} for t in teams])


def windows(source=WOODIE, video=VIDEO):
    rows = json.loads((Path(__file__).parent / "fixtures/woodie_day2_finals.json").read_text())
    result = build_observed_match_windows(rows, 10)
    for w in result:
        w.update(season_year=2026, event_code=source, youtube_video_id=video,
                 youtube_link=f"https://www.youtube.com/watch?v={video}&t={w['estimated_start_seconds']}s")
    return result


class FinalsTests(unittest.TestCase):
    def test_saved_woodie_frames(self):
        result = windows()
        self.assertEqual(len(result), 3)
        self.assertEqual([w["match_number"] for w in result], [1, 2, 3])
        self.assertEqual([w["estimated_start_seconds"] for w in result], [29415, 31417, 32907])
        self.assertEqual([w["frames_seen"] for w in result], [30, 32, 29])
        for w in result:
            self.assertEqual(w["match_phase"], "finals")
            self.assertEqual(w["team_numbers_seen"], TEAMS)
            self.assertTrue(w["eligible_for_verification"])
            self.assertFalse(w["needs_review"])

    def test_labels(self):
        for label in ("Finals Match 2", "Finals 2", "Final Match 2", "Final 2"):
            self.assertEqual(detect_match_number(label), 2)
            self.assertEqual(parse_label(label), ("finals", 2, None))
        self.assertEqual(parse_label("Qualification 2 of 30"), ("qualification", 2, 30))
        self.assertEqual(parse_label("Playoff Match 2"), ("playoff", 2, None))
        self.assertIsNone(parse_label("Semifinal Match 2"))
        self.assertIsNone(parse_label("Finals 0"))
        self.assertIsNone(parse_label("Finals 2 Qualification 3"))

    def test_parent_lookup_both_divisions(self):
        for event in (WOODIE, MARIE, PARENT):
            self.assertEqual(resolve_finals_event(EVENTS, event), PARENT)
        self.assertEqual(resolve_finals_event(EVENTS, "OTHER"), "OTHER")
        with self.assertRaises(ValueError):
            resolve_finals_event([{"code": WOODIE, "divisionCode": "MISSING"}], WOODIE)

    def test_fetch_parent_playoff_results(self):
        with patch("ftc_analyzer.championship_finals.requests.get") as get:
            get.return_value.json.return_value = {"events": EVENTS}
            with patch("ftc_analyzer.match_verification.fetch_official_matches",
                       return_value=[official(1), official(2)]) as fetch:
                context = fetch_finals_context(2026, MARIE, "user", "token")
                fetch.assert_called_once_with(2026, PARENT, "user", "token", level="playoff", allow_empty=True)
        self.assertEqual(context.event_code, PARENT)
        self.assertEqual(len(context.matches), 2)

    def test_parent_routing_and_two_streams(self):
        for source, video in ((WOODIE, VIDEO), (MARIE, "54EtO5LzLLU")):
            result = verify_windows(windows(source, video), [], 2026, source, video,
                                    finals_context=FinalsContext(PARENT, tuple(official(n) for n in range(1, 4))))
            self.assertTrue(all(w["verification_status"] == "verified" for w in result))
            self.assertEqual([(w["target_event_code"], w["official_match_number"], w["first_series"])
                              for w in result], [(PARENT, n, 1) for n in range(1, 4)])
            self.assertEqual(prepare_report(result)["p_event_code"], source)

    def test_alternate_official_numbering_preserves_raw_identity(self):
        records = tuple(dict(official(n), matchNumber=1, series=n) for n in range(1, 4))
        result = verify_windows(windows(), [], 2026, WOODIE, VIDEO,
                                finals_context=FinalsContext(PARENT, records))
        self.assertTrue(all(w["verification_status"] == "verified" for w in result))
        self.assertEqual([(w["official_match_number"], w["first_series"]) for w in result],
                         [(1, n) for n in range(1, 4)])
        self.assertEqual(len(prepare_report(result)["p_windows"]), 3)
        with self.assertRaises(ValueError):
            prepare_report([dict(result[1], official_match_number=3, first_series=3)])

    def test_two_games_only_and_split_streams(self):
        context = FinalsContext(PARENT, (official(1), official(2)))
        for source, video, idx in ((WOODIE, VIDEO, 0), (MARIE, "54EtO5LzLLU", 1)):
            result = verify_windows([windows(source, video)[idx]], [], 2026, source, video,
                                    finals_context=context)
            self.assertEqual(result[0]["verification_status"], "verified")
        result = verify_windows(windows()[:2], [], 2026, WOODIE, VIDEO, finals_context=context)
        self.assertEqual([w["verification_status"] for w in result], ["verified", "verified"])
        result = verify_windows(windows()[2:], [], 2026, WOODIE, VIDEO, finals_context=context)
        self.assertEqual(result[0]["verification_status"], "review")

    def test_fail_closed(self):
        for records in ((), (official(1, [1, 2, 3, 4]),), (official(1), official(1)),
                        (dict(official(1), matchNumber=2, series=2),),
                        (official(1), dict(official(2), matchNumber=1)), (dict(official(1), description="Playoff Match 1"),)):
            result = verify_windows(windows()[:1], [], 2026, WOODIE, VIDEO,
                                    finals_context=FinalsContext(PARENT, records))
            self.assertEqual(result[0]["verification_status"], "review")
            self.assertNotIn("target_event_code", result[0])
        with patch("ftc_analyzer.championship_finals.fetch_finals_context", side_effect=ValueError("no directory")):
            result = verify_with_first(windows(), [], 2026, WOODIE, VIDEO, "user", "token")
        self.assertTrue(all(r["verification_status"] == "review" for r in result))

    def test_dedup_and_mixed_batch(self):
        final = windows()[0]
        qual = dict(final, match_phase="qualification", match_number=1)
        official_qual = dict(official(1), tournamentLevel="qual")
        result = verify_windows([qual, final, final], [official_qual], 2026, WOODIE, VIDEO,
                                finals_context=FinalsContext(PARENT, (official(1),)))
        self.assertEqual([r["verification_status"] for r in result], ["verified", "verified", "duplicate"])
        payload = prepare_report(result)
        self.assertEqual(len(payload["p_windows"]), 2)
        self.assertNotIn("target_event_code", payload["p_windows"][0])
        self.assertEqual(payload["p_windows"][1]["target_event_code"], PARENT)
        with self.assertRaises(ValueError):
            prepare_report([dict(result[0], target_event_code="OTHER")])
        with self.assertRaises(ValueError):
            prepare_report([dict(result[1], verification_status="ocr_validated")])

    def test_live_requires_official_verification(self):
        record = dict(windows()[0], detection_method="live", processing_mode="live",
                      publication_eligible=True, verification_status="pending_first")
        record["youtube_url"] = record["youtube_link"]
        with patch("ftc_analyzer.championship_finals.fetch_finals_context",
                   return_value=FinalsContext(PARENT, (official(1),))):
            verified = verify_live_final(record, "user", "token")
            self.assertEqual(verified["verification_status"], "verified")
            self.assertEqual(prepare_report([verified])["p_event_code"], WOODIE)
        with patch("ftc_analyzer.championship_finals.fetch_finals_context",
                   return_value=FinalsContext(PARENT, ())):
            with self.assertRaises(ValueError):
                verify_live_final(record, "user", "token")

    def test_rebuild_completed_job(self):
        rows = json.loads((Path(__file__).parent / "fixtures/woodie_day2_finals.json").read_text())
        job = dict(id=124, season_year=2026, event_code=WOODIE, youtube_video_id=VIDEO)
        rebuilt = rebuild_saved_job_windows(job, rows)
        self.assertEqual(rebuilt, windows())

    def test_queue_counts_parent_finals_without_unrelated_matches(self):
        job = dict(id=124, season_year=2026, event_code=WOODIE,
                   youtube_video_id=VIDEO, status="completed")
        event_response = Mock(ok=True)
        event_response.json.return_value = [{"event_code": WOODIE, "parent_event_code": PARENT}]
        videos = Mock(ok=True, headers={"Content-Range": "0-2/3"})
        videos.json.return_value = [{"youtube_video_id": VIDEO, "ftc_matches": match}
                                    for match in (
                                        {"event_code": PARENT, "match_phase": "playoff", "first_series": 1},
                                        {"event_code": "OTHER", "match_phase": "playoff", "first_series": 1},
                                        {"event_code": PARENT, "match_phase": "playoff", "first_series": 0},
                                    )]
        with patch("ftc_analyzer.competition_queue.requests.get", side_effect=[event_response, videos]):
            CompetitionQueue("https://example.invalid", "test")._publication_counts([job])
        self.assertEqual(job["published_recordings"], 1)
        self.assertEqual(job["display_status"], "published")
        job["result_summary"] = {"publication_status": "partially_published",
                                 "verification_review_count": 1}
        with patch("ftc_analyzer.competition_queue.requests.get", side_effect=[event_response, videos]):
            CompetitionQueue("https://example.invalid", "test")._publication_counts([job])
        self.assertEqual(job["display_status"], "partially_published")

    def test_queue_publishes_verified_finals_despite_bad_qualification(self):
        # Replay the real Woodie finals evidence and simulate the unrelated
        # qualification review that previously blocked job 124 entirely.
        observed = windows()
        qual = dict(observed[0], match_phase="qualification", match_number=60)
        official_qual = dict(official(60, [1, 2, 3, 4]), tournamentLevel="qual")
        job = dict(id=124, season_year=2026, event_code=WOODIE, youtube_video_id=VIDEO)
        publisher = Mock()
        count = dict(insert_count=3, update_count=0, skip_count=0, review_count=0)
        publisher.publish.side_effect = [count, count]
        with TemporaryDirectory() as temp, patch("ftc_analyzer.queue_publication.fetch_official_matches",
                                                  return_value=[official_qual]), patch(
            "ftc_analyzer.championship_finals.fetch_finals_context",
            return_value=FinalsContext(PARENT, tuple(official(n) for n in range(1, 4)))
        ):
            result = auto_publish(job, [qual, *observed], Path(temp), Mock(), "user", "token", publisher)
            report = json.loads((Path(temp) / "verification_report.json").read_text())
        self.assertEqual([r["verification_status"] for r in report], ["review", "verified", "verified", "verified"])
        self.assertEqual(result["publication_status"], "partially_published")
        self.assertEqual(result["verification_review_count"], 1)
        actual = publisher.publish.call_args.args[0]
        self.assertEqual([(w["target_event_code"], w["official_match_number"], w["first_series"])
                          for w in actual], [(PARENT, n, 1) for n in range(1, 4)])

    def test_queue_preserves_source_job_and_updates_live(self):
        publisher = Mock()
        publisher.publish.return_value = dict(insert_count=0, update_count=1, skip_count=0, review_count=0)
        job = dict(id=124, season_year=2026, event_code=WOODIE, youtube_video_id=VIDEO)
        with TemporaryDirectory() as temp, patch("ftc_analyzer.championship_finals.fetch_finals_context",
                                                  return_value=FinalsContext(PARENT, (official(1),))):
            result = auto_publish(job, windows()[:1], Path(temp), Mock(), "user", "token", publisher)
        self.assertTrue(result["published"])
        self.assertEqual(result["update_count"], 1)
        self.assertEqual([c.kwargs["dry_run"] for c in publisher.publish.call_args_list], [True, False])
        self.assertEqual(publisher.publish.call_args.kwargs["processing_job_id"], 124)
        self.assertEqual(publisher.publish.call_args.args[0][0]["target_event_code"], PARENT)


if __name__ == "__main__":
    unittest.main()
