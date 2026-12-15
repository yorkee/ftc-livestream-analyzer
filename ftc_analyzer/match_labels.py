"""Explicit finals labels shared by batch, saved OCR replay and live capture."""
import re

FINALS = re.compile(r"\bfinals?\s+(?:match\s+)?(\d{1,3})\b", re.I)


def finals_number(text):
    matches = {int(m[1]) for m in FINALS.finditer(re.sub(r"[|:;,_]", " ", text or ""))}
    if len(matches) == 1 and 0 not in matches:
        return matches.pop()
    return None
