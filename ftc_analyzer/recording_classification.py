"""Read-only recording classification using independently fetched FIRST results."""
from ftc_analyzer.match_verification import fetch_official_matches, verify_windows, integer

MIN_OFFICIAL_MATCHES = 3

def assess_recording(windows, season, event_code, video, username, token,
                     recording_type="unknown", *, registered_verified=False):
    """Never persist classification; callers must authorize publication separately."""
    if recording_type not in {"unknown", "practice", "competition"}:
        raise ValueError("Unsupported recording type")
    if not username or not token:
        raise ValueError("FIRST credentials required for independent verification")
    # Imported reports are untrusted: recompute verification, not their labels.
    candidates = [
        w for w in windows
        if w.get("season_year") == int(season)
        and w.get("event_code") == event_code.upper()
        and w.get("youtube_video_id") == video
        and w.get("match_phase") == "qualification"
        and w.get("countdown_progression") is True
        and not w.get("manual_correction")
    ]
    official = fetch_official_matches(season, event_code, username, token)
    verified = verify_windows(candidates, official, season, event_code, video)
    numbers = sorted({integer(w["match_number"]) for w in verified
                      if w["verification_status"] == "verified"})
    sufficient = len(numbers) >= MIN_OFFICIAL_MATCHES
    if recording_type == "practice":
        decision = "classification_conflict" if sufficient else "manual_review"
    elif recording_type == "competition" and registered_verified:
        decision = "already_confirmed"
    elif sufficient:
        decision = "eligible_for_promotion"
    else:
        decision = "manual_review"
    return {"decision": decision, "verified_match_numbers": numbers,
            "verified_match_count": len(numbers), "threshold": MIN_OFFICIAL_MATCHES,
            "recording_type": recording_type, "registered_verified": registered_verified}
