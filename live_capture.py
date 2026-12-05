"""Live capture and archived simulation; raw OCR only, no publication."""
import argparse
from collections import Counter, deque
import json
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("url")
    p.add_argument("--simulate-live", action="store_true")
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--duration", type=int)
    p.add_argument("--delay", type=int)
    p.add_argument("--interval", type=int, default=5)
    p.add_argument("--output", type=Path, default=Path("data/live_probe"))
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--keep-frames", action="store_true")
    a = p.parse_args()
    delay = a.delay if a.delay is not None else (0 if a.simulate_live else 300)
    if delay < 0 or a.interval <= 0 or a.start < 0 or (a.duration is not None and a.duration <= 0):
        p.error("Invalid timing parameters")
    if a.start and not a.simulate_live:
        p.error("--start requires --simulate-live")
    for tool in ("yt-dlp", "ffmpeg"):
        if not shutil.which(tool):
            p.error(f"{tool} not found on PATH")
    if not a.no_ocr:
        import cv2
        from ftc_analyzer.video_ocr import run_ocr, format_timestamp, build_observed_match_windows
    a.output.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="capture-", dir=a.output))
    print(f"Output: {run}", flush=True)
    base = ["yt-dlp", "--no-playlist", "-f", "bv[height<=720]"]
    if not a.simulate_live:
        print("Waiting for broadcast...", flush=True)
        status = subprocess.run(
            ["yt-dlp", "--wait-for-video", "30", "--skip-download",
             "--print", "%(live_status)s", "--", a.url],
            capture_output=False, stdout=subprocess.PIPE, text=True, check=True)
        if status.stdout.strip() != "is_live":
            raise SystemExit(f"Expected active livestream, got {status.stdout!r}")
    print(f"Waiting {delay} seconds", flush=True)
    time.sleep(delay)
    jobs = queue.Queue(maxsize=120)
    errors = []
    sentinel = object()

    def worker():
        recent = deque()
        retained = deque()
        emitted = []
        counts = Counter()
        total_time = max_time = 0.0
        with (run / "ocr.jsonl").open("w", encoding="utf-8") as out, (run / "detected_matches.jsonl").open("w", encoding="utf-8") as matches:
            while True:
                item = jobs.get()
                try:
                    if item is sentinel:
                        return
                    if errors:
                        continue
                    started = time.monotonic()
                    image = cv2.imread(item["frame_path"])
                    if image is None:
                        raise RuntimeError("Unreadable completed JPEG")
                    item["height"], item["width"] = image.shape[:2]
                    item["timestamp"] = format_timestamp(item["timestamp_seconds"])
                    rows = run_ocr([item], enable_voting=False, enable_schedule=False)
                    for row in rows:
                        out.write(json.dumps(row) + "\n")
                        out.flush()
                        print(f'OCR {row["timestamp"]}: {row.get("scoreboard_format")} match={row.get("match_number_candidate")} red={row.get("red_team_numbers")} blue={row.get("blue_team_numbers")}', flush=True)
                        counts["processed"] += 1
                        counts[row.get("scoreboard_format", "unknown")] += 1
                        recent.append(row)
                        # Retain match evidence beyond the 60-second recent-frame horizon.
                        while recent and row["timestamp_seconds"] - recent[0]["timestamp_seconds"] > 300:
                            recent.popleft()
                        if row.get("scoreboard_format") == "live":
                            for window in build_observed_match_windows(list(recent), a.interval):
                                start = window.get("estimated_start_seconds")
                                if (start is None or window.get("needs_review")
                                        or window.get("start_estimate_samples", 0) < 2
                                        or not window.get("countdown_progression")):
                                    continue
                                if any(abs(start - old) <= 30 for old in emitted):
                                    continue
                                consensus = set(window.get("team_numbers_seen", []))
                                votes = Counter()
                                for evidence in recent:
                                    if not window["first_seen_seconds"] <= evidence["timestamp_seconds"] <= window["last_seen_seconds"]:
                                        continue
                                    if evidence.get("match_number_candidate") != window["match_number"]:
                                        continue
                                    red = tuple(sorted(evidence.get("red_team_numbers") or []))
                                    blue = tuple(sorted(evidence.get("blue_team_numbers") or []))
                                    if len(red) == len(blue) == 2 and len(set(red + blue)) == 4 and set(red + blue) == consensus:
                                        votes[(red, blue)] += 1
                                if not votes:
                                    continue
                                (red, blue), support = votes.most_common(1)[0]
                                if support < 2 or support * 2 <= sum(votes.values()):
                                    continue
                                record = {**window, "red_team_numbers": list(red),
                                    "blue_team_numbers": list(blue), "alliance_support": support,
                                    "source_url": a.url, "detection_method": "live",
                                    "processing_mode": "simulation" if a.simulate_live else "live",
                                    "ocr_version": row.get("ocr_version"),
                                    "batch_validated": False, "overridable": True,
                                    "video_origin_verified": False, "publication_eligible": False,
                                    "detected_at_video_seconds": row["timestamp_seconds"]}
                                matches.write(json.dumps(record) + "\n")
                                matches.flush()
                                emitted.append(start)
                                print(f'MATCH DETECTED {window["match_number"]} start={format_timestamp(start)} red={list(red)} blue={list(blue)} anchor={window["start_estimate_method"]}', flush=True)
                        if not a.keep_frames:
                            retained.append((row["timestamp_seconds"], Path(row["frame_path"])))
                            while retained and row["timestamp_seconds"] - retained[0][0] > 60:
                                _, expired = retained.popleft()
                                expired.unlink(missing_ok=True)
                        elapsed = time.monotonic() - started
                        total_time += elapsed
                        max_time = max(max_time, elapsed)
                        stats = {"processed": counts["processed"], "skipped": counts["skipped"],
                            "scoreboard": counts["live"], "queue_depth": jobs.qsize(),
                            "detected_matches": len(emitted), "average_processing_seconds": total_time / counts["processed"],
                            "max_processing_seconds": max_time}
                        tmp = run / "stats.tmp"
                        tmp.write_text(json.dumps(stats, indent=2), encoding="utf-8")
                        tmp.replace(run / "stats.json")
                except Exception as exc:
                    errors.append(str(exc))
                finally:
                    jobs.task_done()

    source = decoder = thread = None
    with tempfile.TemporaryDirectory(prefix="ftc-live-segment-") as temp:
        try:
            with (run / "yt-dlp.log").open("w") as dl, (run / "ffmpeg.log").open("w") as log, (run / "frames.jsonl").open("w") as manifest:
                if a.simulate_live:
                    resolved = subprocess.run(
                        base + ["-g", "--", a.url],
                        stdout=subprocess.PIPE, stderr=dl, text=True, check=True)
                    urls = resolved.stdout.strip().splitlines()
                    if len(urls) != 1 or not urls[0].startswith(("https://", "http://")):
                        raise RuntimeError("Expected one direct video URL")
                    input_args = ["-re", "-ss", str(a.start), "-i", urls[0]]
                    print(f"Starting simulation at video second {a.start}", flush=True)
                else:
                    source = subprocess.Popen(base + ["--live-from-start"] +
                        ["-o", "-", "--", a.url], stdout=subprocess.PIPE, stderr=dl)
                    input_args = ["-i", "pipe:0"]
                decoder = subprocess.Popen(
                    ["ffmpeg", "-hide_banner", "-nostdin"] + input_args +
                    ["-vf", f"fps=1/{a.interval},showinfo", "-q:v", "2"] +
                    (["-t", str(a.duration)] if a.duration else []) +
                    ["-atomic_writing", "1", str(run / "frame_%08d.jpg")],
                    stdin=source.stdout if source else subprocess.DEVNULL,
                    stderr=subprocess.PIPE, text=True)
                if source:
                    source.stdout.close()
                if not a.no_ocr:
                    thread = threading.Thread(target=worker, daemon=True)
                    thread.start()
                pending = []

                def deliver(final=False):
                    while pending:
                        item = pending[0]
                        if not Path(item["frame_path"]).is_file():
                            if final:
                                pending.pop(0)
                                continue
                            break
                        pending.pop(0)
                        manifest.write(json.dumps(item) + "\n")
                        manifest.flush()
                        if thread:
                            while True:
                                if errors or not thread.is_alive():
                                    raise RuntimeError(f"OCR worker failed: {errors}")
                                try:
                                    jobs.put(item, timeout=1)
                                    break
                                except queue.Full:
                                    pass

                for line in decoder.stderr:
                    log.write(line)
                    log.flush()
                    m = re.search(r"\bn:\s*(\d+).*?\bpts_time:\s*([-+\d.eE]+)", line)
                    if m:
                        index = int(m.group(1))
                        pts = float(m.group(2))
                        pending.append({"frame_index": index,
                            "frame_path": str(run / f"frame_{index+1:08d}.jpg"),
                            "decoder_pts_seconds": pts,
                            "timestamp_seconds": a.start + pts,
                            "video_origin_verified": False})
                    deliver()
                code = decoder.wait()
                deliver(final=True)
                if code:
                    raise RuntimeError(f"FFmpeg exited {code}; inspect {run}")
                if source and not a.duration and source.wait() != 0:
                    raise RuntimeError(f"yt-dlp failed; inspect {run}")
        finally:
            for proc in (decoder, source):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            if thread:
                while thread.is_alive():
                    try:
                        jobs.put(sentinel, timeout=1)
                        break
                    except queue.Full:
                        pass
                thread.join()
    if errors:
        raise RuntimeError(f"OCR failed: {errors}")
    print(f"Capture ended: {run}. Verify timestamp origin before using links.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
