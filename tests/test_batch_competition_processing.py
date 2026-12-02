import unittest
from ftc_analyzer.competition_queue import process_batch, QueueConflict


class BatchTests(unittest.TestCase):
    def test_failure_does_not_stop_batch(self):
        jobs = [{"id": n, "status": "pending", "attempts": 0} for n in range(5)]
        calls = []
        def processor(queue, job, data_dir, interval, height, notify):
            calls.append(job["id"])
            if job["id"] == 1:
                raise RuntimeError("OCR failure")
            if job["id"] == 3:
                raise QueueConflict("Already claimed")
            return {"frames": 10}
        outcomes = process_batch(None, jobs, ".", processor=processor)
        self.assertEqual(calls, list(range(5)))
        self.assertEqual([o["status"] for o in outcomes],
                         ["completed", "failed", "completed", "skipped", "completed"])

    def test_duplicate_and_ineligible_jobs(self):
        pending = {"id": 1, "status": "pending", "attempts": 0}
        jobs = [pending, pending, {"id": 2, "status": "failed", "attempts": 1},
                {"id": 3, "status": "pending", "attempts": 5}]
        calls = []
        def processor(queue, job, *args):
            calls.append(job["id"])
            return {}
        outcomes = process_batch(None, jobs, ".", processor=processor)
        self.assertEqual(calls, [1])
        self.assertEqual([o["status"] for o in outcomes],
                         ["completed", "skipped", "skipped"])


if __name__ == "__main__":
    unittest.main()
