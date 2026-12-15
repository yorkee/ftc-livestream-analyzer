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
