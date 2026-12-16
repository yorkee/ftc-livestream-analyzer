"""Publish verified queue windows; retain unresolved verification rows for review."""
from collections import Counter
import json
import os
from .match_verification import fetch_official_matches, verify_windows, verify_with_first
from .publication import Publisher, ACCEPTED


REVIEW_STATUSES = {"review", "suspected_invalid"}


def publication_summary(report, result):
    """A partial publication is successful for validated rows, not for the whole report."""
    counts = Counter(r["verification_status"] for r in report)
    unresolved = sum(counts[s] for s in REVIEW_STATUSES)
    return {
        "published": True,
        "publication_status": "partially_published" if unresolved else "published",
        "verification_counts": dict(counts),
        "verification_review_count": unresolved,
        "insert_count": result.get("insert_count", 0),
        "skip_count": result.get("skip_count", 0),
        "update_count": result.get("update_count", 0),
    }


def auto_publish(job, windows, folder, notify, username="", token="", publisher=None):
    def save(name, value):
        path = folder / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=2), encoding="utf-8")
        tmp.replace(path)

    username = username or os.getenv("FIRST_API_USERNAME")
    token = token or os.getenv("FIRST_API_TOKEN")
    if not username or not token:
        raise ValueError("FIRST credentials missing")
    season, event = int(job["season_year"]), job["event_code"].upper()
    notify(96, "Validating against FIRST")
    has_finals = any(w.get("match_phase") == "finals" for w in windows)
    has_qual = any(w.get("match_phase") == "qualification" for w in windows)
    official = [] if has_finals and not has_qual else fetch_official_matches(season, event, username, token)
    if has_finals:
        report = verify_with_first(windows, official, season, event, job["youtube_video_id"], username, token)
    else:
        report = verify_windows(windows, official, season, event, job["youtube_video_id"])
    save("verification_report.json", report)
    # As with manual publication, verification-review rows never reach the RPC.
    # Keep the complete report so unresolved windows can be reviewed and retried.
    eligible = [r for r in report if r["verification_status"] in ACCEPTED]
    if not eligible:
        unresolved = sum(r["verification_status"] in REVIEW_STATUSES for r in report)
        raise ValueError(f"No eligible verified match windows ({unresolved} require review); see verification_report.json")
    publisher = publisher or Publisher()
    notify(97, "Publication dry run")
    preview = publisher.publish(eligible, dry_run=True, processing_job_id=job["id"])
    save("publication_preview.json", preview)

    def check(result):
        values = [result.get("insert_count"), result.get("skip_count"), result.get("review_count"), result.get("update_count", 0)]
        if any(type(v) is not int or v < 0 for v in values):
            raise ValueError("Invalid publication counts")
        if values[2] or sum(values) != len(eligible):
            raise ValueError("Publication requires review or has incomplete counts")
        return values

    inserts, skips, _, updates = check(preview)
    if inserts or updates:
        notify(99, "Publishing verified matches")
        result = publisher.publish(eligible, dry_run=False, processing_job_id=job["id"])
        save("publication_result.json", result)
        inserts, skips, _, updates = check(result)
    else:
        result = {**preview, "status": "already_published"}
        save("publication_result.json", result)
    return publication_summary(report, result)
