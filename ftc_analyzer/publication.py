"""Manual/queue publication client for the existing transactional RPC."""
import os
import re
import requests

ACCEPTED = {"verified", "ocr_validated"}

def prepare_report(report):
    if not isinstance(report, list) or any(not isinstance(r, dict) for r in report):
        raise ValueError("Expected verification report JSON array")
    rows = [r for r in report if r.get("verification_status") in ACCEPTED]
    if not rows:
        raise ValueError("No eligible verified or OCR-validated windows")
    identities = {(r.get("season_year"), r.get("event_code"), r.get("youtube_video_id")) for r in rows}
    if len(identities) != 1:
        raise ValueError("Report must contain one season, event and recording")
    season, event, video = identities.pop()
    if type(season) is not int or not isinstance(event, str) or not re.fullmatch(r"[A-Z0-9]+", event) or not isinstance(video, str) or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        raise ValueError("Invalid publication identity")
    for r in rows:
        if r.get("match_phase") == "finals":
            if (r.get("verification_status") != "verified"
                    or r.get("validation_method") != "first_finals"
                    or not isinstance(r.get("target_event_code"), str)
                    or not re.fullmatch(r"[A-Z0-9]+", r["target_event_code"])
                    or type(r.get("official_match_number")) is not int
                    or r["official_match_number"] <= 0
                    or type(r.get("first_series")) is not int
                    or r["first_series"] <= 0
                    or r.get("match_number") not in (r["official_match_number"], r["first_series"])
                    or sorted(r.get("official_teams") or []) != sorted(r.get("team_numbers_seen") or [])):
                raise ValueError("Finals require exact official match, series and teams")
        elif any(k in r for k in ("target_event_code", "official_match_number", "first_series")):
            raise ValueError("Only verified finals may specify a target event or official series")
        expected = "verified" if r.get("match_phase") == "finals" else "ocr_validated" if r.get("detection_method") == "live" else "verified" if r.get("match_phase") == "qualification" else "ocr_validated" if r.get("match_phase") == "playoff" else None
        if r.get("detection_method") == "live" and (r.get("processing_mode") != "live" or r.get("start_estimate_samples", 0) < 3 or r.get("publication_eligible") is not True):
            raise ValueError("Ineligible live detection")
        if r["verification_status"] != expected or r.get("eligible_for_verification") is not True or r.get("window_classification") != "played" or r.get("needs_review") is not False or r.get("countdown_progression") is not True:
            raise ValueError("Inconsistent verification evidence")
    return {"p_season_year": season, "p_event_code": event, "p_youtube_video_id": video, "p_windows": rows}


def validate_publication_counts(result, expected, *, allow_review=False):
    """Check the RPC response accounts for every submitted occurrence."""
    if not isinstance(result, dict):
        raise ValueError("Invalid publication response")
    counts = {action: result.get(f"{action}_count", 0 if action == "update" else None)
              for action in ("insert", "skip", "update", "review")}
    if any(type(n) is not int or n < 0 for n in counts.values()) or sum(counts.values()) != expected:
        raise ValueError("Publication returned invalid or incomplete counts")
    if not allow_review and counts["review"]:
        raise ValueError("Publication subset still requires database review; run a new preview")
    return counts


def _review_identity(row):
    """Use the same event/phase/official identity for all occurrences of a match."""
    if row.get("match_phase") == "finals":
        return (row.get("target_event_code"), "playoff",
                str(row.get("official_match_number")), str(row.get("first_series")))
    return (row.get("event_code"), row.get("match_phase"),
            str(row.get("match_number")), "0")


def select_publication_subset(eligible, preview):
    """Exclude failed identities, then require a new dry run before writing.

    RPC indexes are 1-based positions in eligible (not positions in the full
    verification report). Reject inconsistent response indexes or action counts;
    never allow a rejected roster to publish through a different occurrence of
    the same match. The database itself still checks the entire submitted subset.
    """
    counts = validate_publication_counts(preview, len(eligible), allow_review=True)
    if not counts["review"]:
        return list(eligible), []
    results = preview.get("results")
    if not isinstance(results, list) or len(results) != len(eligible):
        raise ValueError("Database review response is missing indexed rows")
    from collections import Counter
    indexed = {}
    for row in results:
        if not isinstance(row, dict):
            raise ValueError("Invalid publication review row")
        index, action = row.get("index"), row.get("action")
        if type(index) is not int or not 1 <= index <= len(eligible) or index in indexed or action not in counts:
            raise ValueError("Invalid or ambiguous database review indexes")
        indexed[index] = row
    if Counter(r["action"] for r in indexed.values()) != Counter({a: n for a, n in counts.items() if n}):
        raise ValueError("Database review actions disagree with counts")
    blocked = {_review_identity(eligible[i-1]) for i, r in indexed.items() if r["action"] == "review"}
    selected, deferred = [], []
    for i, window in enumerate(eligible, 1):
        if _review_identity(window) in blocked:
            detail = dict(indexed[i])
            detail["deferred_reason"] = (detail.get("reason") if detail["action"] == "review"
                                         else "another_occurrence_of_match_requires_review")
            deferred.append(detail)
        else:
            selected.append(window)
    return selected, deferred


def publication_error(response):
    """Explain recording registration failures without changing database state."""
    try:
        detail = str(response.json().get("message", ""))[:500]
    except (ValueError, AttributeError):
        detail = ""
    if detail == "Unverified event video":
        detail += (" — the recording must be registered for this season/event, "
                   "verified, and classified as competition. Unknown recordings "
                   "require classification; practice recordings require manual review.")
    return f"Publication API HTTP {response.status_code}: {detail}"

class Publisher:
    def __init__(self, url=None, key=None):
        url = url or os.getenv("SUPABASE_URL")
        key = key or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
        if not url or not key:
            raise ValueError("Configure SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
        self.url = url.rstrip("/") + "/rest/v1/rpc/publish_ftc_match_windows"
        self.headers = {"apikey": key, "Authorization": "Bearer " + key}

    def publish(self, report, *, dry_run=True, processing_job_id=None):
        payload = prepare_report(report)
        if type(dry_run) is not bool:
            raise ValueError("dry_run must be boolean")
        payload.update(p_dry_run=dry_run, p_processing_job_id=processing_job_id)
        response = requests.post(self.url, json=payload, headers=self.headers, timeout=90)
        if not response.ok:
            raise RuntimeError(publication_error(response))
        result = response.json()
        if not isinstance(result, dict) or result.get("dry_run") is not dry_run or not isinstance(result.get("results"), list):
            raise RuntimeError("Unexpected publication response; run preview before retrying")
        return result
