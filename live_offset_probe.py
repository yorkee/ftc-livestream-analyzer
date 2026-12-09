"""Probe YouTube live DASH seeking without OCR or publication.

Uses yt-dlp's live fragment generator, skipping URL descriptors (not media).
Requires a yt-dlp version exposing _live_adaptive_fragments.
"""
import argparse
import inspect
import math
import sys
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from yt_dlp import YoutubeDL
from yt_dlp.extractor.youtube import YoutubeIE


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("url")
    p.add_argument("--offset", required=True, type=float)
    p.add_argument("--output", default="offset-probe.mp4")
    p.add_argument("--continuous", action="store_true")
    p.add_argument("--origin-file", type=Path)
    a = p.parse_args()
    if not math.isfinite(a.offset) or a.offset < 0:
        p.error("offset must be finite and nonnegative")
    original = getattr(YoutubeIE, "_live_adaptive_fragments", None)
    if original is None or "fragment_duration" not in inspect.signature(original).parameters:
        p.error("Unsupported yt-dlp live fragment generator version")
    signature = inspect.signature(original)
    state = {"selected": False}

    def seek(self, *args, **kwargs):
        bound = signature.bind(self, *args, **kwargs)
        duration = float(bound.arguments.get("fragment_duration") or 0)
        if not math.isfinite(duration) or duration <= 0:
            raise RuntimeError("Missing valid target fragment duration")
        target = math.floor(a.offset / duration)
        print(f"Requested offset={a.offset}s; target duration={duration}s; candidate fragment={target}; nominal start={target * duration}s", file=sys.stderr, flush=True)
        for fragment in original(self, *args, **kwargs):
            seq = parse_qs(urlparse(fragment["url"]).query).get("sq", [])
            if len(seq) != 1 or not seq[0].isdigit():
                raise RuntimeError("Missing fragment sequence number")
            number = int(seq[0])
            if number < target:
                continue
            if not state["selected"] and number != target:
                raise RuntimeError(f"Requested fragment {target} unavailable; got {number}")
            if not state["selected"]:
                if a.origin_file:
                    tmp = a.origin_file.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"offset_seconds": number * duration, "fragment": number, "target_duration": duration}))
                    tmp.replace(a.origin_file)
                print(f"Downloading candidate fragment {number}; nominal timestamp={number * duration}s (not verified)", file=sys.stderr, flush=True)
            state["selected"] = True
            yield fragment
            if not a.continuous:
                return

    class StderrLogger:
        def debug(self, message):
            print(message, file=sys.stderr, flush=True)
        info = debug
        warning = debug
        error = debug

    YoutubeIE._live_adaptive_fragments = seek
    try:
        with YoutubeDL({"format": "bv[height<=720][protocol=http_dash_segments_generator]",
                        "live_from_start": True, "noplaylist": True,
                        "outtmpl": a.output, "skip_unavailable_fragments": False,
                        "logger": StderrLogger(), "quiet": True, "noprogress": True,
                        "overwrites": False}) as ydl:
            result = ydl.download([a.url])
        if result or not state["selected"]:
            raise SystemExit("Offset probe failed")
    finally:
        YoutubeIE._live_adaptive_fragments = original


if __name__ == "__main__":
    main()
