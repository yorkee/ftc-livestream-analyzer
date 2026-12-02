import unittest

from ftc_analyzer.match_verification import video_id, verify_windows


class YouTubeVerificationTests(unittest.TestCase):
    def test_supported_urls(self):
        for url in (
            "https://www.youtube.com/watch?v=abcdefghijk&t=30s",
            "https://youtu.be/abcdefghijk",
            "https://www.youtube.com/live/abcdefghijk?si=example",
            "https://m.youtube.com/live/abcdefghijk/",
            "https://youtube.com/shorts/abcdefghijk",
        ):
            with self.subTest(url=url):
                self.assertEqual(video_id(url), "abcdefghijk")

    def test_invalid_urls(self):
        for url in (
            "https://example.com/live/abcdefghijk",
            "http://youtube.com/live/abcdefghijk",
            "https://youtube.com/live/short",
            "https://youtube.com/live/abcdefghijk/extra",
            "https://youtube.com/@channel/streams",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    video_id(url)

    def test_live_source_with_canonical_match_link(self):
        expected = video_id("https://www.youtube.com/live/abcdefghijk")
        window = dict(
            eligible_for_verification=True, window_classification="played",
            needs_review=False, countdown_progression=True,
            start_estimate_samples=2, estimated_start_seconds=30,
            team_numbers_seen=[1, 2, 3, 4], match_phase="qualification",
            match_number=1,
            youtube_link="https://www.youtube.com/watch?v=abcdefghijk&t=30s",
        )
        official = [dict(tournamentLevel="qual", matchNumber=1,
                         teams=[dict(teamNumber=n) for n in range(1, 5)])]
        report = verify_windows([window], official, 2026, "TEST", expected)
        self.assertEqual(report[0]["verification_status"], "verified")
        self.assertEqual(report[0]["youtube_link"], window["youtube_link"])
        window["youtube_link"] = "https://www.youtube.com/watch?v=zyxwvutsrqp"
        report = verify_windows([window], official, 2026, "TEST", expected)
        self.assertEqual(report[0]["verification_reason"], "Video identity mismatch")


if __name__ == "__main__":
    unittest.main()
