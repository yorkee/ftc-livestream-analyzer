"""Restart interrupted live captures without losing their publication audit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def rows(path):
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def recover_publications(run):
    from dotenv import load_dotenv
    from ftc_analyzer.publication import Publisher
    load_dotenv(dotenv_path=".env")
    publisher = Publisher()
    audit = run / "publication.jsonl"
    def key(record):
        return (record.get("match_phase"), record.get("match_number"),
                record.get("estimated_start_seconds"))
    latest = {key(e["record"]): e["status"] for e in rows(audit)}
    with audit.open("a", encoding="utf-8") as out:
        for record in rows(run / "detected_matches.jsonl"):
            if not record.get("publication_eligible") or latest.get(key(record)) in ("published", "review"):
                continue
            try:
                verified_record = record
                if record.get("match_phase") == "finals":
                    from ftc_analyzer.match_verification import verify_live_final
                    verified_record = verify_live_final(record, os.getenv("FIRST_API_USERNAME"), os.getenv("FIRST_API_TOKEN"))
                preview = publisher.publish([verified_record], dry_run=True)
                result = ({"status": "review", "preview": preview} if preview.get("review_count")
                          else {"status": "published", "result": publisher.publish([verified_record], dry_run=False)})
            except Exception as exc:
                result = {"status": "failed", "error": str(exc)}
            out.write(json.dumps({"record": record, **result}) + "\n")
            out.flush()
            print("RECOVERY PUBLICATION", result["status"], record["match_number"], flush=True)


def supervise():
    from live_capture import atomic_json
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("url")
    parser.add_argument("--output", type=Path, default=Path("data/live_probe"))
    parser.add_argument("--offset", type=int)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--auto-publish", action="store_true")
    args, _ = parser.parse_known_args()
    args.output.mkdir(parents=True, exist_ok=True)
    session = Path(tempfile.mkdtemp(prefix="session-", dir=args.output)).resolve()
    env = dict(os.environ, FTC_LIVE_SESSION=str(session))
    original = sys.argv[1:]
    command = original[:]
    offset = args.offset if args.offset is not None else args.start
    attempts = []
    failures = 0
    high_water = None
    # Persist progress separately from individual attempt directories.
    identity = hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest()[:20]
    persistent = args.output / f"resume-{identity}.json"
    if persistent.exists():
        saved = json.loads(persistent.read_text())
        high_water = saved.get("high_water")
        attempts = saved.get("attempts", [])
        if high_water is not None:
            offset = max(offset, int(high_water) - 120)
    def retry_command():
        result = []
        skip = False
        for token in original:
            if skip:
                skip = False
                continue
            if token in ("--offset", "--start", "--delay"):
                skip = True
                continue
            if token.split("=")[0] in ("--offset", "--start", "--delay"):
                continue
            result.append(token)
        if offset > 0:
            result.extend(["--offset", str(offset)])
        return result + ["--delay", "0"]
    if high_water is not None:
        command = retry_command()
    print("Recovery session:", session, flush=True)
    while True:
        active = session / "active.json"
        active.unlink(missing_ok=True)
        code = subprocess.call([sys.executable, str(Path(__file__).with_name("live_capture.py")),
                                *command, "--no-recovery"], env=env)
        run = Path(json.loads(active.read_text())["run"]) if active.exists() else None
        checkpoint = None
        if run:
            attempts.append(str(run))
            cp = run / "checkpoint.json"
            if cp.exists():
                checkpoint = json.loads(cp.read_text())
            if args.auto_publish:
                for previous in attempts:
                    try:
                        recover_publications(Path(previous))
                    except Exception as exc:
                        print("Publication recovery deferred:", exc, flush=True)
        if checkpoint:
            position = checkpoint["timestamp_seconds"]
            if high_water is None or position > high_water:
                high_water = position
                failures = 0
            offset = max(0, int(high_water) - 120)
        atomic_json(persistent, {"high_water": high_water, "attempts": attempts})
        atomic_json(session / "checkpoint.json", {"resume_offset": offset, "last_checkpoint": checkpoint,
                    "attempts": attempts, "exit_code": code})
        if code not in (0, 75):
            return sys.exit(code)
        try:
            status = subprocess.run(["yt-dlp", "--no-playlist", "--skip-download", "--print",
                                     "%(live_status)s", "--", args.url],
                                    capture_output=True, text=True, timeout=60)
            state = status.stdout.strip() if status.returncode == 0 else "unknown"
        except (OSError, subprocess.TimeoutExpired):
            state = "unknown"
        if code == 0 and run and (run / "archive_complete.json").exists():
            print("Archived broadcast recovery complete.", flush=True)
            return
        if state == "not_live":
            print("Not a livestream; checkpoint retained.", flush=True)
            return
        if code == 0 and state not in ("is_live", "was_live", "post_live"):
            print("Capture ended; broadcast status uncertain. Retained checkpoint.", flush=True)
            return
        delay = (10, 30, 60, 120)[min(failures, 3)]
        if failures >= 2:
            print("STREAM_STALLED: repeated interruption without sustained progress; waiting before retry", flush=True)
        failures += 1
        print(f"Capture interrupted; retry in {delay}s from {offset}s (status={state})", flush=True)
        time.sleep(delay)
        command = retry_command()
