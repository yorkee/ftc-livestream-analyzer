"""Fail-closed publication for completed queue OCR."""
from collections import Counter
import json
import os
from .match_verification import fetch_official_matches, verify_windows, verify_with_first
from .publication import Publisher, ACCEPTED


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
    counts = Counter(r["verification_status"] for r in report)
    # Match the manual publication workflow: only validated rows reach the RPC.
    # Excluded, duplicate and unresolved rows remain in the saved report.
    if counts["review"]:
        raise ValueError(f"{counts['review']} eligible windows require verification review; see verification_report.json")
    eligible = [r for r in report if r["verification_status"] in ACCEPTED]
    if not eligible:
        raise ValueError("No eligible verified match windows")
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
        result = {"status": "already_published", "insert_count": 0, "skip_count": skips}
        save("publication_result.json", result)
    return {"published": True, "verification_counts": dict(counts),
            "insert_count": inserts, "skip_count": skips, "update_count": updates}
