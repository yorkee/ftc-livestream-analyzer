"""Live capture and archived simulation; raw OCR only, no publication."""
import argparse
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
        from ftc_analyzer.video_ocr import run_ocr, format_timestamp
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
        with (run / "ocr.jsonl").open("w", encoding="utf-8") as out:
            while True:
                item = jobs.get()
                try:
                    if item is sentinel:
                        return
                    if errors:
                        continue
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
                except Exception as exc:
                    errors.append(str(exc))
                finally:
                    jobs.task_done()

    source = decoder = thread = None
    with tempfile.TemporaryDirectory(prefix="ftc-live-segment-") as temp:
        try:
            with (run / "yt-dlp.log").open("w") as dl, (run / "ffmpeg.log").open("w") as log, (run / "frames.jsonl").open("w") as manifest:
                if a.simulate_live and (a.start or a.duration):
                    end = str(a.start + a.duration) if a.duration else "inf"
                    subprocess.run(base + ["--download-sections", f"*{a.start}-{end}",
                        "--force-keyframes-at-cuts", "-o", str(Path(temp) / "segment.%(ext)s"),
                        "--", a.url], stdout=dl, stderr=dl, check=True)
                    files = list(Path(temp).glob("segment.*"))
                    if len(files) != 1:
                        raise RuntimeError("Expected one downloaded segment")
                    input_args = ["-re", "-i", str(files[0])]
                else:
                    source = subprocess.Popen(base + ([] if a.simulate_live else ["--live-from-start"]) +
                        ["-o", "-", "--", a.url], stdout=subprocess.PIPE, stderr=dl)
                    input_args = (["-re"] if a.simulate_live else []) + ["-i", "pipe:0"]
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
