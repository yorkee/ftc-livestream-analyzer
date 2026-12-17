"""Live capture and archived simulation; raw OCR only, no publication."""
import argparse
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs


def parse_label(text):
    qual = re.search(r'\bQualification\s+(\d{1,3})(?:\s+of\s+(\d{1,3}))?\b', text, re.I)
    playoff = re.search(r'\bPlayoff\s+Match\s+(\d{1,3})\b', text, re.I)
    from ftc_analyzer.match_labels import finals_number
    final = finals_number(text)
    if final is not None:
        return ("finals", final, None) if not qual and not playoff else None
    if bool(qual) == bool(playoff):
        return None
    if qual:
        number = int(qual[1])
        total = int(qual[2]) if qual[2] else None
        return ('qualification', number, total) if number > 0 and (total is None or number <= total) else None
    return ('playoff', int(playoff[1]), None) if int(playoff[1]) > 0 else None


def read_label(image):
    import cv2
    import pytesseract
    h, w = image.shape[:2]
    labels = []
    for top in (0, h - round(h * 170 / 720)):
        crop = image[top:top + round(h * 50 / 720), round(w * 720 / 1280):round(w * 1055 / 1280)]
        if crop.size:
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
            gray = cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            text = pytesseract.image_to_string(gray, config='--psm 7', timeout=5).strip()
            label = parse_label(text)
            if label:
                labels.append((label, text))
    return labels[0] if len(labels) == 1 else (None, '')

from collections import Counter, deque
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path


def capture():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("url")
    p.add_argument("--simulate-live", action="store_true")
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--offset", type=int, help="Seek to live DASH fragment")
    p.add_argument("--duration", type=int)
    p.add_argument("--delay", type=int)
    p.add_argument("--interval", type=int, default=5)
    p.add_argument("--output", type=Path, default=Path("data/live_probe"))
    p.add_argument("--no-ocr", action="store_true")
    p.add_argument("--keep-frames", action="store_true")
    publication = p.add_mutually_exclusive_group()
    publication.add_argument("--auto-publish", action="store_true")
    publication.add_argument("--preview-publish", action="store_true")
    p.add_argument("--season", type=int)
    p.add_argument("--event")
    p.add_argument("--no-recovery", action="store_true")
    a = p.parse_args()
    if a.offset == 0:
        a.offset = None
    if a.offset is not None and (a.offset < 0 or a.simulate_live or a.start):
        p.error("--offset requires real live capture and cannot be combined with --start")
    if (a.auto_publish or a.preview_publish) and (a.simulate_live or a.no_ocr or not a.season or not re.fullmatch(r"[A-Z0-9]+", a.event or "")):
        p.error("--auto-publish requires real live OCR, --season and --event")
    if a.auto_publish or a.preview_publish:
        from dotenv import load_dotenv
        from ftc_analyzer.publication import Publisher
        load_dotenv()
        publisher = Publisher()
    parsed = urlparse(a.url)
    video_id = parsed.path.strip("/") if parsed.hostname == "youtu.be" else parse_qs(parsed.query).get("v", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        p.error("Use a YouTube watch or youtu.be URL")
    delay = a.delay if a.delay is not None else (0 if a.simulate_live else 300)
    if delay < 0 or a.interval <= 0 or a.start < 0 or (a.duration is not None and a.duration <= 0):
        p.error("Invalid timing parameters")
    for tool in ("yt-dlp", "ffmpeg"):
        if not shutil.which(tool):
            p.error(f"{tool} not found on PATH")
    if not a.no_ocr:
        import cv2
        from ftc_analyzer.video_ocr import run_ocr, format_timestamp, build_observed_match_windows
    a.output.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="capture-", dir=a.output))
    print(f"Output: {run}", flush=True)
    if os.environ.get("FTC_LIVE_SESSION"):
        atomic_json(Path(os.environ["FTC_LIVE_SESSION"]) / "active.json", {"run": str(run.resolve())})
    base = ["yt-dlp", "--no-playlist", "-f", "bv[height<=720]"]
    archived = False
    archive_start = 0
    if not a.simulate_live:
        print("Waiting for broadcast...", flush=True)
        try:
            status = subprocess.run(
            ["yt-dlp", "--wait-for-video", "30", "--skip-download",
             "--print", "%(live_status)s", "--", a.url],
                capture_output=False, stdout=subprocess.PIPE, text=True, check=True, timeout=90)
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise CaptureInterrupted(f"Broadcast probe failed: {exc}") from exc
        state = status.stdout.strip()
        if state == "was_live":
            archived = True
            archive_start = a.offset if a.offset is not None else a.start
            delay = 0
            print(f"Recovering ended broadcast from video second {archive_start}", flush=True)
        elif state == "post_live":
            raise CaptureInterrupted("Broadcast archive is still processing")
        elif state != "is_live":
            raise SystemExit(f"Expected active or archived livestream, got {state!r}")
    print(f"Waiting {delay} seconds", flush=True)
    time.sleep(delay)
    jobs = queue.Queue(maxsize=120)
    errors = []
    sentinel = object()

    publish_jobs = queue.Queue()
    def publish_worker():
        with (run / "publication.jsonl").open("a", encoding="utf-8") as audit:
            while True:
                record = publish_jobs.get()
                if record is sentinel:
                    return
                for attempt in range(3):
                    try:
                        verified_record = record
                        if record.get("match_phase") == "finals":
                            from ftc_analyzer.match_verification import verify_live_final
                            verified_record = verify_live_final(record, os.getenv("FIRST_API_USERNAME"), os.getenv("FIRST_API_TOKEN"))
                        preview = publisher.publish([verified_record], dry_run=True)
                        if preview.get("review_count"):
                            result = {"status": "review", "preview": preview}
                        elif a.preview_publish:
                            result = {"status": "preview", "preview": preview}
                        else:
                            result = {"status": "published", "result": publisher.publish([verified_record], dry_run=False)}
                        break
                    except Exception as exc:
                        result = {"status": "failed", "error": str(exc)}
                        if attempt < 2:
                            time.sleep(5 * (attempt + 1))
                audit.write(json.dumps({"record": record, **result}) + "\n")
                audit.flush()
                print("PUBLICATION", result["status"], record["match_number"], result.get("error", ""), flush=True)

    publication_thread = None
    if a.auto_publish or a.preview_publish:
        publication_thread = threading.Thread(target=publish_worker, daemon=True)
        publication_thread.start()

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
                        if row.get("scoreboard_format") == "live":
                            label, raw = read_label(image)
                            row["match_label_raw"] = raw
                            row["match_phase"] = label[0] if label else None
                            row["qualification_total"] = label[2] if label else None
                            row["match_number_candidate"] = label[1] if label else None
                            row["ocr_text"] = raw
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
                                        or window.get("start_estimate_samples", 0) < 3
                                        or window.get("match_phase") not in ("qualification", "playoff", "finals")
                                        or not window.get("countdown_progression")):
                                    continue
                                if any(abs(start - old) <= 30 for old in emitted):
                                    continue
                                consensus = set(window.get("team_numbers_seen", []))
                                votes = Counter()
                                for evidence in recent:
                                    if not window["first_seen_seconds"] <= evidence["timestamp_seconds"] <= window["last_seen_seconds"]:
                                        continue
                                    if (evidence.get("match_number_candidate") != window["match_number"]
                                            or evidence.get("match_phase") != window["match_phase"]):
                                        continue
                                    red = tuple(sorted(evidence.get("red_team_numbers") or []))
                                    blue = tuple(sorted(evidence.get("blue_team_numbers") or []))
                                    if len(red) == len(blue) == 2 and len(set(red + blue)) == 4 and set(red + blue) == consensus:
                                        votes[(red, blue)] += 1
                                if not votes:
                                    continue
                                (red, blue), support = votes.most_common(1)[0]
                                if support < 3 or support * 2 <= sum(votes.values()):
                                    continue
                                record = {**window, "video_id": video_id,
                                    "youtube_url": f"https://www.youtube.com/watch?v={video_id}&t={max(0, int(start))}s", "red_team_numbers": list(red),
                                    "blue_team_numbers": list(blue), "alliance_support": support,
                                    "source_url": a.url, "detection_method": "live",
                                    "processing_mode": "simulation" if a.simulate_live else "live",
                                    "ocr_version": row.get("ocr_version"),
                                    "batch_validated": False, "overridable": True,
                                    "video_origin_verified": False, "publication_eligible": False,
                                    "detected_at_video_seconds": row["timestamp_seconds"]}
                                evidence_dir = run / "timestamp_evidence"
                                evidence_dir.mkdir(exist_ok=True)
                                evidence_path = evidence_dir / f"{row['frame_index']:08d}_{window['match_phase']}_{window['match_number']}.jpg"
                                shutil.copy2(row["frame_path"], evidence_path)
                                record["timestamp_evidence"] = {
                                    "frame_path": str(evidence_path),
                                    "video_seconds": row["timestamp_seconds"],
                                    "decoder_pts_seconds": row["decoder_pts_seconds"],
                                    "observed_clock": row.get("match_clock"),
                                    "captured_at_utc": row.get("captured_at_utc"),
                                    "detected_at_utc": datetime.now(timezone.utc).isoformat(),
                                    "frame_url": f"https://www.youtube.com/watch?v={video_id}&t={max(0, int(row['timestamp_seconds']))}s",
                                }
                                if a.auto_publish or a.preview_publish:
                                    record.update(season_year=a.season, event_code=a.event, youtube_video_id=video_id,
                                                  verification_status="pending_first" if window["match_phase"] == "finals" else "ocr_validated", eligible_for_verification=True,
                                                  window_classification="played", publication_eligible=True)
                                matches.write(json.dumps(record) + "\n")
                                matches.flush()
                                if a.auto_publish or a.preview_publish:
                                    publish_jobs.put(record.copy())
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
                            "scoreboard": counts["live"], "ocr_timeouts": counts["ocr_timeouts"], "queue_depth": jobs.qsize(),
                            "detected_matches": len(emitted), "average_processing_seconds": total_time / counts["processed"],
                            "max_processing_seconds": max_time}
                        tmp = run / "stats.tmp"
                        tmp.write_text(json.dumps(stats, indent=2), encoding="utf-8")
                        tmp.replace(run / "stats.json")
                        atomic_json(run / "checkpoint.json", {"timestamp_seconds": row["timestamp_seconds"], "video_id": video_id, "season": a.season, "event": a.event})
                except Exception as exc:
                    if isinstance(exc, RuntimeError) and str(exc) == "Tesseract process timeout":
                        counts["ocr_timeouts"] += 1
                        with (run / "ocr_errors.jsonl").open("a", encoding="utf-8") as audit:
                            audit.write(json.dumps({"frame_index": item["frame_index"],
                                "timestamp_seconds": item["timestamp_seconds"],
                                "error": str(exc)}) + "\n")
                        print(f'OCR TIMEOUT {item["timestamp_seconds"]}: skipping frame', flush=True)
                        if not a.keep_frames:
                            Path(item["frame_path"]).unlink(missing_ok=True)
                        stats_path = run / "stats.json"
                        stats = json.loads(stats_path.read_text()) if stats_path.exists() else {}
                        stats["ocr_timeouts"] = counts["ocr_timeouts"]
                        tmp = run / "stats.tmp"
                        tmp.write_text(json.dumps(stats, indent=2), encoding="utf-8")
                        tmp.replace(stats_path)
                    else:
                        errors.append(str(exc))
                finally:
                    jobs.task_done()

    source = decoder = thread = None
    with tempfile.TemporaryDirectory(prefix="ftc-live-segment-") as temp:
        try:
            with (run / "yt-dlp.log").open("w") as dl, (run / "ffmpeg.log").open("w") as log, (run / "frames.jsonl").open("w") as manifest:
                if a.simulate_live or archived:
                    resolved = subprocess.run(
                        base + ["-g", "--", a.url],
                        stdout=subprocess.PIPE, stderr=dl, text=True, check=True, timeout=90)
                    urls = resolved.stdout.strip().splitlines()
                    if len(urls) != 1 or not urls[0].startswith(("https://", "http://")):
                        raise RuntimeError("Expected one direct video URL")
                    seek = archive_start if archived else a.start
                    input_args = ([] if archived else ["-re"]) + ["-ss", str(seek), "-i", urls[0]]
                    print(f"Starting {'archive recovery' if archived else 'simulation'} at video second {seek}", flush=True)
                else:
                    if a.offset is not None:
                        origin_file = run / "offset_origin.json"
                        print(f"Seeking directly to live fragment at {a.offset}s", flush=True)
                        source = subprocess.Popen([sys.executable, str(Path(__file__).with_name("live_offset_probe.py")),
                            a.url, "--offset", str(a.offset), "--continuous", "--output", "-",
                            "--origin-file", str(origin_file)], stdout=subprocess.PIPE, stderr=dl)
                    else:
                        source = subprocess.Popen(base + ["--live-from-start"] +
                            ["-o", "-", "--", a.url], stdout=subprocess.PIPE, stderr=dl)
                    input_args = ["-i", "pipe:0"]
                decoder = subprocess.Popen(
                    ["ffmpeg", "-hide_banner", "-nostdin"] + input_args +
                    ["-vf", (f"select=gte(t\\,{a.start})," if a.start and not a.simulate_live and not archived else "") + f"fps=1/{a.interval},showinfo", "-q:v", "2"] +
                    (["-t", str(a.duration)] if a.duration else []) +
                    ["-fps_mode", "passthrough", "-atomic_writing", "1", str(run / "frame_%08d.jpg")],
                    stdin=source.stdout if source else subprocess.DEVNULL,
                    stderr=subprocess.PIPE, text=True)
                if source:
                    source.stdout.close()
                if not a.no_ocr:
                    thread = threading.Thread(target=worker, daemon=True)
                    thread.start()
                pending = []
                origin = None
                first_pts = None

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

                # Drain stderr independently so a blocked network read cannot block the watchdog.
                lines = queue.Queue()
                def read_decoder():
                    try:
                        for entry in decoder.stderr:
                            lines.put(entry)
                    finally:
                        lines.put(None)
                threading.Thread(target=read_decoder, daemon=True).start()
                last_frame = time.monotonic()
                seen_frame = False
                while True:
                    try:
                        line = lines.get(timeout=1)
                    except queue.Empty:
                        line = ""
                    if line is None:
                        break
                    if not a.simulate_live and time.monotonic() - last_frame > (60 if seen_frame else 90):
                        raise CaptureInterrupted(f"STREAM_STALLED: no new decoder frames; inspect {run}")
                    if not line:
                        continue
                    log.write(line)
                    log.flush()
                    m = re.search(r"\bn:\s*(\d+).*?\bpts_time:\s*([-+\d.eE]+)", line)
                    if m:
                        last_frame = time.monotonic()
                        seen_frame = True
                        index = int(m.group(1))
                        pts = float(m.group(2))
                        if a.offset is not None and not archived and origin is None:
                            origin = json.loads(origin_file.read_text())["offset_seconds"]
                            first_pts = pts
                            print(f"Fragment origin: {origin}s; first decoder PTS: {pts}s", flush=True)
                        pending.append({"frame_index": index,
                            "frame_path": str(run / f"frame_{index+1:08d}.jpg"),
                            "decoder_pts_seconds": pts,
                            "captured_at_utc": datetime.now(timezone.utc).isoformat(),
                            "timestamp_seconds": archive_start + pts if archived else (origin + pts - first_pts) if a.offset is not None else (a.start if a.simulate_live else 0) + pts,
                            "video_origin_verified": False})
                    deliver()
                    # OCR backpressure is not a network stall.
                    if m:
                        last_frame = time.monotonic()
                code = decoder.wait()
                deliver(final=True)
                if code:
                    raise CaptureInterrupted(f"FFmpeg exited {code}; inspect {run}")
                if source and not a.duration and source.wait(timeout=15) != 0:
                    raise CaptureInterrupted(f"yt-dlp failed; inspect {run}")
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            raise CaptureInterrupted(f"Source did not exit; inspect {run}") from exc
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
            if publication_thread:
                publish_jobs.put(sentinel)
                publication_thread.join()
    if errors:
        raise RuntimeError(f"OCR failed: {errors}")
    if archived:
        if not seen_frame:
            raise CaptureInterrupted("Archive recovery produced no frames")
        atomic_json(run / "archive_complete.json", {"video_id": video_id})
    print(f"Capture ended: {run}. Verify timestamp origin before using links.")


class CaptureInterrupted(RuntimeError):
    pass


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
    tmp.replace(path)


def main():
    # Simulation and explicitly bounded captures retain their original behavior.
    if any(arg.split("=")[0] in ("--simulate-live", "--duration", "--no-ocr", "--no-recovery") for arg in sys.argv[1:]):
        capture()
        return
    from live_recovery import supervise
    supervise()


if __name__ == "__main__":
    try:
        main()
    except CaptureInterrupted as exc:
        print(str(exc), file=sys.stderr, flush=True)
        sys.exit(75)
    except KeyboardInterrupt:
        sys.exit(130)
