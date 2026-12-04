"""Experimental live capture probe; no OCR or publication."""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--delay", type=int, default=300)
    parser.add_argument("--interval", type=int, default=5)
    parser.add_argument("--output", type=Path, default=Path("data/live_probe"))
    args = parser.parse_args()
    if args.delay < 0 or args.interval <= 0:
        parser.error("delay must be nonnegative and interval positive")
    for tool in ("yt-dlp", "ffmpeg"):
        if not shutil.which(tool):
            parser.error(f"{tool} not found on PATH")
    args.output.mkdir(parents=True, exist_ok=True)
    run = args.output / time.strftime("%Y%m%d-%H%M%S")
    run.mkdir()
    print(f"Output: {run}", flush=True)
    print("Waiting for broadcast...", flush=True)
    status = subprocess.run(
        ["yt-dlp", "--wait-for-video", "30", "--skip-download",
         "--print", "%(live_status)s", "--", args.url],
        stdout=subprocess.PIPE, text=True, check=True)
    if status.stdout.strip() != "is_live":
        raise SystemExit(f"Expected active livestream, got {status.stdout!r}")
    print(f"Live detected; waiting {args.delay} seconds", flush=True)
    time.sleep(args.delay)
    source = decoder = None
    try:
        with (run / "yt-dlp.log").open("w") as download_log, (run / "ffmpeg.log").open("w") as decode_log, (run / "frames.jsonl").open("w") as manifest:
            source = subprocess.Popen(
                ["yt-dlp", "--live-from-start", "--no-playlist",
                 "-f", "bv[height<=720]", "-o", "-", "--", args.url],
                stdout=subprocess.PIPE, stderr=download_log)
            decoder = subprocess.Popen(
                ["ffmpeg", "-hide_banner", "-nostdin", "-i", "pipe:0",
                 "-vf", f"fps=1/{args.interval},showinfo", "-q:v", "2",
                 str(run / "frame_%08d.jpg")],
                stdin=source.stdout, stderr=subprocess.PIPE, text=True)
            source.stdout.close()
            for line in decoder.stderr:
                decode_log.write(line)
                decode_log.flush()
                match = re.search(r"\bn:\s*(\d+).*?\bpts_time:\s*([-+\d.eE]+)", line)
                if match:
                    index = int(match.group(1)) + 1
                    pts = float(match.group(2))
                    record = {"frame": f"frame_{index:08d}.jpg",
                              "decoder_pts_seconds": pts,
                              "video_origin_verified": False}
                    manifest.write(json.dumps(record) + "\n")
                    manifest.flush()
                    print(f"Frame {index}: decoder PTS {pts:.3f}s", flush=True)
            decoder_code = decoder.wait()
            source_code = source.wait()
            if decoder_code or source_code:
                raise SystemExit(f"Capture failed: yt-dlp={source_code}, ffmpeg={decoder_code}; inspect {run}")
    finally:
        for process in (decoder, source):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    print("Capture ended. Verify frame files and timestamp origin before using links.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
