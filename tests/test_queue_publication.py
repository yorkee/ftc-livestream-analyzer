import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from ftc_analyzer.queue_publication import auto_publish


class QueuePublicationTests(unittest.TestCase):
    def run_case(self, rows, preview, actual=None):
        publisher = Mock()
        publisher.publish.side_effect = [preview, actual]
        job = dict(id=1, season_year=2026, event_code="TEST", youtube_video_id="abcdefghijk")
        with tempfile.TemporaryDirectory() as folder, patch(
            "ftc_analyzer.queue_publication.fetch_official_matches", return_value=[]
        ), patch("ftc_analyzer.queue_publication.verify_windows", return_value=rows):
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

    def test_review_blocks_all_writes(self):
        result, calls = self.run_case([dict(verification_status="review")], {})
        self.assertIsNone(result)
        self.assertEqual(calls, [])

    def test_preview_review_blocks_write(self):
        result, calls = self.run_case([dict(verification_status="verified")],
                                      dict(insert_count=0, skip_count=0, review_count=1))
        self.assertIsNone(result)
        self.assertEqual(len(calls), 1)

    def test_duplicate_only_is_success(self):
        result, calls = self.run_case([dict(verification_status="ocr_validated")],
                                      dict(insert_count=0, skip_count=1, review_count=0))
        self.assertTrue(result["published"])
        self.assertEqual(len(calls), 1)
