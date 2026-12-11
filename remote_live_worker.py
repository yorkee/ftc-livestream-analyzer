"""Manually launched Linux worker. Remote collection and publication."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.parse import urlencode

def now():
    return datetime.now(timezone.utc).isoformat()

class API:
    def __init__(self, url, key):
        self.url = url.rstrip("/") + "/rest/v1/"
        self.key = key

    def call(self, table, method="GET", filters=None, body=None, upsert=False):
        url = self.url + "ftc_live_stream_" + table
        if filters:
            url += "?" + urlencode(filters)
        headers = {"apikey": self.key, "Authorization": "Bearer " + self.key,
                   "Content-Type": "application/json",
                   "Prefer": "return=representation" + (",resolution=merge-duplicates" if upsert else "")}
        req = Request(url, data=None if body is None else json.dumps(body).encode(),
                      headers=headers, method=method)
        with urlopen(req, timeout=10) as response:
            return json.loads(response.read() or b"null")

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project-ref", required=True)
    p.add_argument("--delay", type=int, default=0, help="Startup delay in seconds for remote captures")
    p.add_argument("--output", type=Path, default=Path("data/remote_live"))
    args = p.parse_args()
    if args.delay < 0:
        p.error("--delay must be nonnegative")
    from dotenv import load_dotenv
    load_dotenv()
    url = os.environ["SUPABASE_URL"]
    if url.rstrip("/") != "https://" + args.project_ref + ".supabase.co":
        p.error("SUPABASE_URL does not match explicitly selected project")
    api = API(url, os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    worker_id = str(uuid.uuid4())
    print("Remote collection worker:", args.project_ref, flush=True)
    proc = None
    session = None
    version = -1
    root = None
    seen = {}
    state = "idle"
    error = None
    quit_requested = False

    def shutdown(*_):
        nonlocal quit_requested
        quit_requested = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    def sync():
        if root is None or session is None:
            return
        for path in root.rglob("detected_matches.jsonl"):
            audits = {}
            audit = path.with_name("publication.jsonl")
            if audit.exists():
                for line in audit.read_text().splitlines():
                    try:
                        entry = json.loads(line)
                        audit_key = hashlib.sha256(json.dumps(entry["record"], sort_keys=True).encode()).hexdigest()
                        audits[audit_key] = entry
                    except (ValueError, KeyError, TypeError):
                        continue
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if not line.endswith("\n"):
                        continue
                    record = json.loads(line)
                    key = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
                    entry = audits.get(key)
                    status = entry["status"] if entry else "pending"
                    result = {k: v for k, v in entry.items() if k != "record"} if entry else None
                    # The isolated schema represents successful dry runs as review.
                    if status == "preview":
                        status = "review"
                    fingerprint = json.dumps(result, sort_keys=True)
                    if seen.get(key) == fingerprint:
                        continue
                    api.call("results", "POST", body={"session_id": session, "record_key": key,
                        "detection": record, "publication_status": status, "publication_result": result,
                        "updated_at": now()}, upsert=True)
                    seen[key] = fingerprint

    def stop(outcome):
        nonlocal proc, session, root
        if proc is not None:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGINT)
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            proc = None
        sync()
        if session:
            api.call("sessions", "PATCH", {"id": "eq." + session},
                     {"ended_at": now(), "outcome": outcome})
        session = root = None

    try:
        while not quit_requested:
            try:
                command = api.call("control", filters={"id": "eq.1"})[0]
                incoming = command["command_version"]
                if incoming != version:
                    stop("switched" if command["desired_state"] == "running" else "stopped")
                    error = None
                    state = "idle"
                    if command["desired_state"] == "running":
                        if command["publication_mode"] not in ("disabled", "preview", "automatic"):
                            state, error = "failed", "Unknown publication mode"
                        else:
                            existing = api.call("sessions", filters={"command_version": "eq." + str(incoming)})
                            if existing:
                                state, error = "failed", "Command already claimed; issue a new Start command"
                            else:
                                row = api.call("sessions", "POST", body={k: command[k] for k in
                                    ("command_version", "season", "event_code", "youtube_url", "offset_seconds", "publication_mode")})[0]
                                session = row["id"]
                                root = (args.output / session).resolve()
                                root.mkdir(parents=True, exist_ok=True)
                                seen.clear()
                                cmd = [sys.executable, str(Path(__file__).with_name("live_capture.py")),
                                       command["youtube_url"], "--output", str(root), "--delay", str(args.delay),
                                       "--season", str(command["season"]), "--event", command["event_code"]]
                                if command["offset_seconds"]:
                                    cmd += ["--offset", str(command["offset_seconds"])]
                                if command["publication_mode"] == "automatic":
                                    cmd.append("--auto-publish")
                                elif command["publication_mode"] == "preview":
                                    cmd.append("--preview-publish")
                                proc = subprocess.Popen(cmd, start_new_session=True)
                                state = "starting"
                    version = incoming
                sync()
                stats, seconds = {}, None
                # Handle process exit before reading optional telemetry.
                if proc is not None and proc.poll() is not None:
                    code = proc.returncode
                    stop("ended" if code == 0 else "failed")
                    state = "ended" if code == 0 else "failed"
                    error = None if code == 0 else f"Capture exited {code}; check whether broadcast is active"
                if root and proc is not None:
                    for latest in sorted(root.rglob("checkpoint.json"),
                                         key=lambda x: x.stat().st_mtime, reverse=True):
                        try:
                            checkpoint = json.loads(latest.read_text())
                            # Supervisor checkpoints wrap the capture checkpoint.
                            checkpoint = checkpoint.get("last_checkpoint", checkpoint)
                            if not isinstance(checkpoint, dict):
                                continue
                            position = checkpoint.get("timestamp_seconds")
                            if not isinstance(position, (int, float)) or position < 0:
                                continue
                            seconds = position
                            stats_file = latest.with_name("stats.json")
                            if stats_file.exists():
                                stats = json.loads(stats_file.read_text())
                            state = "running"
                            break
                        except (OSError, ValueError, TypeError, AttributeError):
                            continue
                api.call("status", "PATCH", {"id": "eq.1"}, {"worker_id": worker_id,
                    "session_id": session, "acknowledged_version": max(0, version),
                    "actual_state": state, "heartbeat_at": now(), "stats": stats,
                    "video_seconds": seconds, "error_message": error})
            except Exception as exc:
                print("Remote worker error:", type(exc).__name__, str(exc), flush=True)
                traceback.print_exc()
            time.sleep(5)
    finally:
        stop("stopped")
        api.call("status", "PATCH", {"id": "eq.1"}, {"actual_state": "offline", "heartbeat_at": now()})

if __name__ == "__main__":
    main()
