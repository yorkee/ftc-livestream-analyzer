import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from ftc_analyzer.queue_publication import auto_publish
from ftc_analyzer.publication import select_publication_subset


class QueuePublicationTests(unittest.TestCase):
    def run_case(self, rows, preview, actual=None, recheck=None):
        publisher = Mock()
        publisher.publish.side_effect = [preview, actual] if recheck is None else [preview, recheck, actual]
        job = dict(id=1, season_year=2026, event_code="TEST", youtube_video_id="abcdefghijk")
        with tempfile.TemporaryDirectory() as folder, patch(
            "ftc_analyzer.queue_publication.fetch_official_matches", return_value=[]
        ), patch("ftc_analyzer.queue_publication.verify_with_first", return_value=rows):
            try:
                result = auto_publish(job, [], Path(folder), Mock(), "user", "token", publisher)
            except ValueError:
                result = None
        return result, publisher.publish.call_args_list

    def test_success(self):
        counts = dict(insert_count=1, skip_count=0, review_count=0)
        result, calls = self.run_case([dict(verification_status="verified")], counts, counts)
        self.assertTrue(result["published"])
        self.assertEqual([c.kwargs["dry_run"] for c in calls], [True, False])

    def test_review_only_never_writes(self):
        result, calls = self.run_case([dict(verification_status="review")], {})
        self.assertIsNone(result)
        self.assertEqual(calls, [])

    def test_verified_rows_publish_without_review_rows(self):
        eligible = [dict(verification_status="verified", match_number=2, match_phase="finals"),
                    dict(verification_status="ocr_validated", match_number=3, match_phase="playoff")]
        review = [dict(verification_status="review", match_number=60),
                  dict(verification_status="suspected_invalid", match_number=61)]
        counts = dict(insert_count=1, skip_count=1, review_count=0)
        result, calls = self.run_case(eligible + review, counts, counts)
        self.assertTrue(result["published"])
        self.assertEqual(result["publication_status"], "partially_published")
        self.assertEqual(result["verification_review_count"], 2)
        self.assertEqual([c.args[0] for c in calls], [eligible, eligible])
        self.assertEqual([c.kwargs["dry_run"] for c in calls], [True, False])

    def test_preview_review_blocks_write(self):
        result, calls = self.run_case([dict(verification_status="verified")],
                                      dict(insert_count=0, skip_count=0, review_count=1))
        self.assertIsNone(result)
        self.assertEqual(len(calls), 1)

    def test_rejected_playoffs_do_not_block_finals(self):
        # Marie Curie NW Day 2 shape: 26 eligible, seven unknown-team
        # division playoffs; two official parent finals pass.
        event, parent = "USMINWCMPMC", "USMINWCMP"
        rows = [dict(verification_status="verified", event_code=event, match_phase="qualification", match_number=n)
                for n in range(1,15)]
        rows += [dict(verification_status="ocr_validated", event_code=event, match_phase="playoff", match_number=n)
                 for n in range(1,11)]
        rows += [dict(verification_status="verified", event_code=event, match_phase="finals", match_number=n,
                      target_event_code=parent, official_match_number=n, first_series=1)
                 for n in (1,2)]
        rejected = {15,16,17,19,20,22,23}
        preview = dict(insert_count=19, skip_count=0, review_count=7, update_count=0,
                       results=[dict(index=i, action="review" if i in rejected else "insert",
                                     reason="unknown_team" if i in rejected else "verified")
                                for i in range(1,27)])
        subset = [r for i,r in enumerate(rows,1) if i not in rejected]
        counts = dict(insert_count=19, skip_count=0, review_count=0, update_count=0)
        result, calls = self.run_case(rows, preview, counts, recheck=counts)
        self.assertTrue(result["published"])
        self.assertEqual(result["publication_status"], "partially_published")
        self.assertEqual(result["database_review_count"], 7)
        self.assertEqual(result["database_deferred_count"], 7)
        self.assertEqual([c.args[0] for c in calls], [rows, subset, subset])
        self.assertEqual([c.kwargs["dry_run"] for c in calls], [True, True, False])
        self.assertEqual([w["match_number"] for w in subset if w["match_phase"] == "finals"], [1,2])

    def test_same_identity_with_review_is_deferred_entirely(self):
        rows = [dict(event_code="DIV", match_phase="playoff", match_number=n) for n in (1,1,2)]
        preview = dict(insert_count=2, skip_count=0, review_count=1, update_count=0,
                       results=[dict(index=1, action="insert"),
                                dict(index=2, action="review", reason="conflicting_batch_roster"),
                                dict(index=3, action="insert")])
        subset, deferred = select_publication_subset(rows, preview)
        self.assertEqual(subset, rows[2:])
        self.assertEqual([r["index"] for r in deferred], [1,2])
        self.assertEqual(deferred[0]["deferred_reason"], "another_occurrence_of_match_requires_review")

    def test_invalid_preview_indexes_fail_closed(self):
        rows = [dict(event_code="DIV", match_phase="playoff", match_number=n) for n in (1,2)]
        preview = dict(insert_count=1, skip_count=0, review_count=1,
                       results=[dict(index=1, action="insert"), dict(index=1, action="review")])
        with self.assertRaises(ValueError):
            select_publication_subset(rows, preview)

    def test_second_preview_review_prevents_write(self):
        rows = [dict(verification_status="verified", event_code="DIV", match_phase="qualification", match_number=n)
                for n in (1,2)]
        preview = dict(insert_count=1, skip_count=0, review_count=1,
                       results=[dict(index=1, action="insert"), dict(index=2, action="review", reason="unknown_team")])
        result, calls = self.run_case(rows, preview, None, recheck=dict(insert_count=0, skip_count=0, review_count=1))
        self.assertIsNone(result)
        self.assertEqual([c.kwargs["dry_run"] for c in calls], [True,True])

    def test_duplicate_only_is_success(self):
        result, calls = self.run_case([dict(verification_status="ocr_validated")],
                                      dict(insert_count=0, skip_count=1, review_count=0))
        self.assertTrue(result["published"])
        self.assertEqual(result["publication_status"], "published")
        self.assertEqual(len(calls), 1)
