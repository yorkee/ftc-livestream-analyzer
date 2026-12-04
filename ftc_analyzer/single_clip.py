"""Single-match clip helpers; OCR is evidence, never official match data."""
import re
import json
import cv2
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from ftc_analyzer.video_ocr import download_video, extract_frames, run_ocr, format_timestamp


def parse_clip_url(url):
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Enter a YouTube URL")
    query = parse_qs(parsed.query)
    host = parsed.hostname
    parts = parsed.path.strip("/").split("/")
    if host in ("youtu.be", "www.youtu.be") and len(parts) == 1:
        video = parts[0]
    elif host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        video = query.get("v", [""])[0] if parsed.path == "/watch" else (
            parts[1] if len(parts) == 2 and parts[0] in ("shorts", "live", "embed") else "")
    else:
        video = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        raise ValueError("Invalid YouTube video ID")
    raw = query.get("t", query.get("start", ["0"]))[0]
    if raw.isdigit():
        seconds = int(raw)
    else:
        match = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", raw)
        if not match or not any(match.groups()):
            raise ValueError("Invalid YouTube timestamp")
        h, m, s = (int(x or 0) for x in match.groups())
        seconds = h * 3600 + m * 60 + s
    return video, seconds


def canonical_url(video, seconds=0):
    return f"https://www.youtube.com/watch?v={video}&t={seconds}s"


def process_clip(video, data_dir, interval=5, max_height=720):
    # Separate cache from livestream processing so cleanup cannot remove its files.
    root = Path(data_dir) / "single_clips" / video
    frame_dir = root / f"frames_{interval}s_{max_height}p"
    manifest = frame_dir / "complete.json"
    frames = []
    try:
        cached = json.loads(manifest.read_text())
        files = sorted(frame_dir.glob("frame_*.jpg"))
        if cached == {"video": video, "interval": interval, "max_height": max_height,
                      "count": len(files)} and files:
            for index, path in enumerate(files):
                if path.name != f"frame_{index:08d}.jpg":
                    raise ValueError("Incomplete frame sequence")
                image = cv2.imread(str(path))
                if image is None:
                    raise ValueError("Unreadable cached frame")
                height, width = image.shape[:2]
                frames.append({"frame_index": index, "timestamp_seconds": index * interval,
                               "timestamp": format_timestamp(index * interval),
                               "frame_path": str(path), "width": width, "height": height})
    except (OSError, ValueError, TypeError):
        frames = []
    if not frames:
        manifest.unlink(missing_ok=True)
        downloads = root / "videos"
        downloads.mkdir(parents=True, exist_ok=True)
        path = download_video(canonical_url(video), video, downloads, max_height, 0, None)
        frames = extract_frames(path, frame_dir, interval)
        if not frames:
            raise RuntimeError("No frames captured")
        files = sorted(frame_dir.glob("frame_*.jpg"))
        if len(files) != len(frames):
            raise RuntimeError("Some captured frames are unreadable")
        temporary = manifest.with_suffix(".tmp")
        temporary.write_text(json.dumps({"video": video, "interval": interval,
                                         "max_height": max_height, "count": len(frames)}))
        temporary.replace(manifest)
        Path(path).unlink(missing_ok=True)
    return run_ocr(frames, enable_schedule=False)


def observed_teams(rows):
    result = {}
    for slot in ("red1", "red2", "blue1", "blue2"):
        counts = Counter(row.get("team_slots", {}).get(slot) for row in rows
                         if row.get("team_slots", {}).get(slot) is not None)
        result[slot] = counts.most_common(1)[0][0] if counts else None
    return result
