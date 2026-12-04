"""Independent publication client for manually selected single-match clips."""
import os
import re
import requests
from requests.auth import HTTPBasicAuth
from ftc_analyzer.first_api import BASE_URL


def fetch_completed_matches(season, event, level, username, token):
    if not re.fullmatch(r"[A-Z0-9]+", event) or level not in ("qual", "playoff"):
        raise ValueError("Invalid FIRST event or tournament level")
    response = requests.get(
        f"{BASE_URL}/{int(season)}/matches/{event}",
        params={"tournamentLevel": level},
        auth=HTTPBasicAuth(username, token), timeout=45)
    response.raise_for_status()
    matches = response.json().get("matches")
    if not isinstance(matches, list):
        raise ValueError("Unexpected FIRST results response")
    return [m for m in matches if m.get("scoreRedFinal") is not None
            and m.get("scoreBlueFinal") is not None and m.get("actualStartTime")]


def official_payload(match):
    slots = {}
    for team in match.get("teams", []):
        station = str(team.get("station", "")).lower()
        if station in ("red1", "red2", "blue1", "blue2"):
            slots[station] = int(team["teamNumber"])
    if set(slots) != {"red1", "red2", "blue1", "blue2"} or len(set(slots.values())) != 4:
        raise ValueError("Official result does not contain four distinct teams")
    return {"match_number": int(match["matchNumber"]),
            "first_series": int(match.get("series") or 0),
            "teams": slots, "score_red": int(match["scoreRedFinal"]),
            "score_blue": int(match["scoreBlueFinal"])}


def publish_clip(season, event, level, video, start, match, *, dry_run=True):
    base = os.environ["SUPABASE_URL"].rstrip("/")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    payload = {"p_season_year": int(season), "p_event_code": event,
               "p_match_phase": "qualification" if level == "qual" else "playoff",
               "p_youtube_video_id": video, "p_start_seconds": int(start),
               "p_official_match": official_payload(match), "p_dry_run": dry_run}
    response = requests.post(base + "/rest/v1/rpc/publish_ftc_single_clip",
        headers={"apikey": key, "Authorization": "Bearer " + key},
        json=payload, timeout=45)
    if not response.ok:
        raise RuntimeError(f"Single clip publication HTTP {response.status_code}: {response.text}")
    return response.json()
