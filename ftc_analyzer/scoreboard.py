"""Color-based FTC scoreboard OCR and conservative temporal validation."""
from __future__ import annotations

from collections import Counter
from itertools import combinations
import re
from typing import Iterable

import cv2
import numpy as np
import pytesseract
from pytesseract import Output

import logging

OCR_VERSION = "7"
def safe_ocr(fn, image, errors, operation, **kwargs):
    """Recover from native OCR failures without losing other observations."""
    try:
        return fn(image, timeout=15, **kwargs)
    except pytesseract.TesseractNotFoundError:
        raise
    except (pytesseract.TesseractError, RuntimeError) as exc:
        if not isinstance(exc, pytesseract.TesseractError) and "timeout" not in str(exc).lower():
            raise
        detail = {"operation": operation, "return_code": getattr(exc, "status", None),
                  "error": str(exc), "config": kwargs.get("config")}
        logging.getLogger(__name__).warning("OCR failure: %s", detail)
        if errors is not None:
            errors.append(detail)
        return {"text": [], "conf": []} if kwargs.get("output_type") == Output.DICT else ""

SLOTS = ("red1", "red2", "blue1", "blue2")


def _panel_candidates(frame: np.ndarray, alliance: str) -> list[tuple[int, int, int, int]]:
    height, width = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    if alliance == "red":
        mask = cv2.bitwise_or(
            cv2.inRange(hsv, (0, 105, 50), (12, 255, 255)),
            cv2.inRange(hsv, (165, 105, 50), (179, 255, 255)),
        )
    else:
        mask = cv2.inRange(hsv, (85, 90, 40), (135, 255, 255))
    # Exclude most of the field, where robots and jerseys introduce false colors.
    mask[int(height * .35):int(height * .65)] = 0
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, round(width * .013)), 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    panels = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if (w >= width * .17 and .065 * height <= h <= .35 * height
                and w / h >= 1.6
                and (y + h <= height * .36 or y >= height * .64)):
            panels.append((x, y, w, h))
    return sorted(panels, key=lambda box: box[2] * box[3], reverse=True)


def detect_alliance_panels(frame: np.ndarray) -> dict[str, tuple[int, int, int, int]]:
    """Locate aligned red and blue alliance panels at either vertical edge."""
    if frame is None or frame.size == 0:
        return {}
    red = _panel_candidates(frame, "red")
    blue = _panel_candidates(frame, "blue")
    height, width = frame.shape[:2]
    pairs = []
    for r in red:
        for b in blue:
            if abs((r[1] + r[3] / 2) - (b[1] + b[3] / 2)) > .07 * height:
                continue
            if abs(r[3] - b[3]) > .08 * height:
                continue
            overlap = max(0, min(r[0] + r[2], b[0] + b[2]) - max(r[0], b[0]))
            if overlap > .1 * min(r[2], b[2]):
                continue
            if r[2] + b[2] < width * .60:
                continue
            pairs.append((r[2] * r[3] + b[2] * b[3], r, b))
    if not pairs:
        return {}
    _, red_panel, blue_panel = max(pairs, key=lambda pair: pair[0])
    return {"red": red_panel, "blue": blue_panel}


def _read_digits(crop: np.ndarray, roster: set[int] | None, errors=None, slot="unknown") -> tuple[int | None, float, str]:
    if crop.size == 0:
        return None, 0., ""
    enlarged = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    gray = cv2.cvtColor(enlarged, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(enlarged, cv2.COLOR_BGR2HSV)
    light = cv2.inRange(hsv, (0, 0, 145), (179, 110, 255))
    yellow = cv2.inRange(hsv, (20, 100, 150), (40, 255, 255))
    variants = (gray, cv2.bitwise_not(cv2.bitwise_or(light, yellow)))
    attempts = []
    debug = []
    for variant_index, img in enumerate(variants):
        padded = cv2.copyMakeBorder(
            img, 15, 15, 15, 15, cv2.BORDER_CONSTANT, value=255
        )
        for psm in (7, 8):
            data = safe_ocr(pytesseract.image_to_data, padded, errors, f"{slot}:variant{variant_index}:psm{psm}",
                config=f"--oem 3 --psm {psm} -c tessedit_char_whitelist=0123456789",
                output_type=Output.DICT,
            )
            tokens = [str(t).strip() for t in data.get("text", []) if str(t).strip()]
            raw = "".join(tokens)
            debug.append(f"v{variant_index}:psm{psm}:{raw}")
            if not re.fullmatch(r"[1-9][0-9]{2,4}", raw):
                continue
            number = int(raw)
            if roster is not None and number not in roster:
                continue
            confidence = max(
                (float(c) for c in data.get("conf", []) if float(c) >= 0),
                default=0.,
            )
            attempts.append((number, confidence))
    if not attempts:
        return None, 0., " ".join(debug)
    counts = Counter(num for num, _ in attempts)
    # Confidence can legitimately be zero; agreement across variants wins.
    best = max(counts, key=lambda n: (counts[n], max(c for v, c in attempts if v == n)))
    conf = max(c for n, c in attempts if n == best)
    return best, round(conf, 1), " ".join(debug)


def live_boxes(frame):
    """Discover white clock and paired white or yellow team cells."""
    if frame is None:
        return {}
    h, w = frame.shape[:2]
    mask = cv2.inRange(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV), (0, 0, 180), (179, 65, 255))
    mask[int(h*.36):int(h*.64)] = 0
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(
        cv2.MORPH_RECT, (max(2, round(w*.006)), max(2, round(h*.015)))))
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c) > w*h*.001]
    clocks = [(x,y,a,b) for x,y,a,b in boxes if abs(x+a/2-w/2)<w*.045
              and .07*w<a<.16*w and .10*h<b<.23*h and (y+b<h*.36 or y>h*.64)]
    # Team cells may be yellow when a card is issued. Keep clock detection white-only.
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    yellow = cv2.inRange(hsv, (20, 100, 150), (40, 255, 255))
    yellow[int(h*.36):int(h*.64)] = 0
    team_mask = cv2.morphologyEx(cv2.bitwise_or(mask, yellow), cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (max(2, round(w*.006)), max(2, round(h*.015)))))
    team_contours, _ = cv2.findContours(team_mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    team_boxes = [cv2.boundingRect(c) for c in team_contours if cv2.contourArea(c) > w*h*.001]
    # Score panels provide a boundary independent of the white field timer.
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    red_mask = ((hsv[:,:,0]<12)|(hsv[:,:,0]>165)) & (hsv[:,:,1]>105) & (hsv[:,:,2]>60)
    blue_mask = (hsv[:,:,0]>85)&(hsv[:,:,0]<135)&(hsv[:,:,1]>90)&(hsv[:,:,2]>60)
    anchors = []
    for color, lo, hi in ((red_mask,.34,.445),(blue_mask,.555,.66)):
        strip = color[:,int(w*lo):int(w*hi)]
        active = (strip.mean(axis=1)>.55).astype(np.uint8)
        active[int(h*.36):int(h*.64)] = 0
        runs = np.flatnonzero(np.diff(np.r_[0,active,0]))
        anchors.append([(int(t),int(e)) for t,e in zip(runs[::2],runs[1::2])
                        if .10*h<e-t<.24*h])
    for top,bottom in anchors[0]:
        for bt,be in anchors[1]:
            if abs(top-bt)>.015*h or abs(bottom-be)>.015*h:
                continue
            t = round((top+bt)/2)
            e = round((bottom+be)/2)
            # Recompute contours inside the color-defined band, not the camera.
            clipped = mask.copy()
            clipped[:t] = 0
            clipped[e:] = 0
            cs,_ = cv2.findContours(clipped,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
            for c in cs:
                X,Y,W,H = cv2.boundingRect(c)
                if abs(X+W/2-w/2)<w*.045 and .07*w<W<.16*w and H>.08*h:
                    clocks.insert(0,(X,t,W,e-t))
                    break
    for x,y,a,b in clocks:
        out = {"clock": (x,y,a,b)}
        for side in ("red", "blue"):
            candidates = [(u,v,p,q) for u,v,p,q in team_boxes if .065*w<p<.19*w
                          and .045*h<q<.14*h and y-.02*h<v<y+b
                          and v+q<y+b+.06*h and (u+p<x if side=="red" else u>x+a)]
            pairs = []
            for first, second in combinations(sorted(candidates,key=lambda z:z[1]),2):
                u,v,p,q = first
                U,V,P,Q = second
                if (abs(u-U)<.025*w and abs(p-P)<.04*w and abs(q-Q)<.045*h
                    and -.008*h<V-v-q<.025*h and abs(V+q-y-b)<.035*h):
                    pairs.append((abs(v-y)+abs(V+Q-y-b),first,second))
            if not pairs:
                break
            _, first, second = min(pairs)
            out[side+"1"] = first
            out[side+"2"] = (second[0],second[1],second[2],min(first[3],second[3]))
        if len(out)==5:
            return out
    # Recover cells whose white contours merge into the camera footage.
    for x,y,a,b in clocks:
        bounded = team_mask.copy()
        bounded[:y] = 0
        bounded[y+b:] = 0
        contours, _ = cv2.findContours(bounded, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        cells = [cv2.boundingRect(c) for c in contours if cv2.contourArea(c)>w*h*.001]
        for side in ("red", "blue"):
            candidates = [(u,v,p,q) for u,v,p,q in cells
                          if .065*w<p<.19*w and .045*h<q<.14*h
                          and (u+p<x if side=="red" else u>x+a)]
            for first, second in combinations(sorted(candidates,key=lambda z:z[1]),2):
                u,v,p,q = first
                U,V,P,Q = second
                if not (abs(u-U)<.025*w and abs(p-P)<.04*w
                        and abs(q-Q)<.025*h and -.008*h<V-v-q<.025*h
                        and abs(V+Q-y-b)<.025*h):
                    continue
                other = "blue" if side=="red" else "red"
                inferred = [(round(2*(x+a/2)-u-p),v,p,q),
                            (round(2*(x+a/2)-U-P),V,P,Q)]
                out = {"clock":(x,y,a,b),side+"1":first,side+"2":second,
                       other+"1":inferred[0],other+"2":inferred[1]}
                valid = True
                hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
                for slot in SLOTS:
                    X,Y,W,H = out[slot]
                    if X<0 or Y<0 or X+W>w or Y+H>h:
                        valid = False
                        break
                    crop = hsv[Y:Y+H,X:X+W]
                    white = (crop[:,:,1]<65)&(crop[:,:,2]>=180)
                    digits = digit_crop(frame,slot,out[slot])
                    gray = cv2.cvtColor(digits,cv2.COLOR_BGR2GRAY)
                    yellow_cell = (crop[:,:,0]>=20)&(crop[:,:,0]<=40)&(crop[:,:,1]>=100)&(crop[:,:,2]>=150)
                    if (white | yellow_cell).mean()<.60 or not .025<(gray<100).mean()<.40:
                        valid = False
                        break
                if valid:
                    # Verify alliance-colored score panels between cells and clock.
                    red = out["red1"]
                    blue = out["blue1"]
                    left = hsv[y:y+b,red[0]+red[2]:x]
                    right = hsv[y:y+b,x+a:blue[0]]
                    if left.size and right.size:
                        r = ((left[:,:,0]<12)|(left[:,:,0]>165))&(left[:,:,1]>100)
                        bl = (right[:,:,0]>85)&(right[:,:,0]<135)&(right[:,:,1]>90)
                        if r.mean()>.35 and bl.mean()>.35:
                            return out
    # Recover full clock height from the adjacent colored score panels.
    # White contours can be split by the timer digits or gamepad icon.
    full_clocks = []
    for x,y,a,b in clocks:
        strips = (red_mask[:,max(0,x-a):x], blue_mask[:,x+a:min(w,x+2*a)])
        if any(strip.shape[1] == 0 for strip in strips):
            continue
        active = (strips[0].mean(axis=1)>.45) & (strips[1].mean(axis=1)>.45)
        active[int(h*.36):int(h*.64)] = False
        # Bridge small interruptions caused by white score digits.
        active = cv2.morphologyEx(active.astype(np.uint8).reshape(-1,1),
            cv2.MORPH_CLOSE, np.ones((max(3,round(h*.018)),1),np.uint8)).ravel()
        edges = np.flatnonzero(np.diff(np.r_[0,active,0]))
        for t,e in zip(edges[::2],edges[1::2]):
            if (.10*h <= e-t <= .24*h and .70*a <= e-t <= 1.25*a
                    and max(0,min(e,y+b)-max(t,y)) >= .75*b):
                full_clocks.append((x,int(t),a,int(e-t)))
    # Prefer panel-confirmed geometry; retain plausible original clocks.
    fallback_clocks = list(dict.fromkeys(full_clocks + [
        (x,y,a,b) for x,y,a,b in clocks if .75*a <= b <= 1.25*a]))
    # Clock-relative fallback for fragmented team-cell contours.
    for x,y,a,b in fallback_clocks:
        cx=x+a/2
        # Standard overlay: team cells sit outside the adjacent score panels.
        cw=round(a*.88)
        ch=round(b*.43)
        top=y+b-2*ch
        out={"clock":(x,y,a,b)}
        for side,sign in (("red",-1),("blue",1)):
            left=round(cx+sign*a*2.03-cw/2)
            for i in range(2):
                out[side+str(i+1)]=(left,top+i*ch,cw,ch)
        valid=True
        for slot in SLOTS:
            X,Y,W,H=out[slot]
            if X<0 or Y<0 or X+W>w or Y+H>h:
                valid=False
                break
            crop=hsv[Y:Y+H,X:X+W]
            white=(crop[:,:,1]<65)&(crop[:,:,2]>=180)
            yellow_cell=(crop[:,:,0]>=20)&(crop[:,:,0]<=40)&(crop[:,:,1]>=100)&(crop[:,:,2]>=150)
            gray=cv2.cvtColor(digit_crop(frame,slot,out[slot]),cv2.COLOR_BGR2GRAY)
            if (white|yellow_cell).mean()<.55 or not .025<(gray<100).mean()<.45:
                valid=False
                break
        if valid:
            red=out["red1"]
            blue=out["blue1"]
            left=red_mask[y:y+b,red[0]+red[2]:x]
            right=blue_mask[y:y+b,x+a:blue[0]]
            if left.size and right.size and left.mean()>.45 and right.mean()>.45:
                out["detection_method"]="clock_relative"
                return out
    # Independent color-panel fallback: no white clock contour required.
    active = (red_mask[:,round(w*.35):round(w*.44)].mean(axis=1)>.45) & (
        blue_mask[:,round(w*.56):round(w*.65)].mean(axis=1)>.45)
    active[int(h*.36):int(h*.64)] = False
    active = cv2.morphologyEx(active.astype(np.uint8).reshape(-1,1),
        cv2.MORPH_CLOSE, np.ones((max(3,round(h*.025)),1),np.uint8)).ravel()
    edges = np.flatnonzero(np.diff(np.r_[0,active,0]))
    for t,e in zip(edges[::2],edges[1::2]):
        b = int(e-t)
        if not .10*h <= b <= .24*h:
            continue
        # Find the inner edges of both score panels using column coverage.
        red_cols = np.flatnonzero(red_mask[t:e,:w//2].mean(axis=0)>.65)
        blue_cols = np.flatnonzero(blue_mask[t:e,w//2:].mean(axis=0)>.65)+w//2
        if not len(red_cols) or not len(blue_cols):
            continue
        x = int(red_cols[-1]+1)
        a = int(blue_cols[0]-x)
        y = int(t)
        if not (.07*w<a<.16*w and .70*a<=b<=1.25*a
                and abs(x+a/2-w/2)<.025*w):
            continue
        clock = hsv[y:y+b,x:x+a]
        if ((clock[:,:,1]<65)&(clock[:,:,2]>=180)).mean()<.45:
            continue
        cw,ch = round(a*.88),round(b*.43)
        out = {"clock":(x,y,a,b)}
        for side,sign in (("red",-1),("blue",1)):
            left = round(x+a/2+sign*a*2.03-cw/2)
            for i in range(2):
                out[side+str(i+1)] = (left,y+b-2*ch+i*ch,cw,ch)
        valid = True
        for slot in SLOTS:
            X,Y,W,H = out[slot]
            if X<0 or Y<0 or X+W>w or Y+H>h:
                valid=False
                break
            crop=hsv[Y:Y+H,X:X+W]
            white=(crop[:,:,1]<65)&(crop[:,:,2]>=180)
            yellow_cell=(crop[:,:,0]>=20)&(crop[:,:,0]<=40)&(crop[:,:,1]>=100)&(crop[:,:,2]>=150)
            gray=cv2.cvtColor(digit_crop(frame,slot,out[slot]),cv2.COLOR_BGR2GRAY)
            if (white|yellow_cell).mean()<.60 or not .025<(gray<100).mean()<.45:
                valid=False
                break
        if valid:
            left=red_mask[y:y+b,out["red1"][0]+cw:x]
            right=blue_mask[y:y+b,x+a:out["blue1"][0]]
            if left.size and right.size and left.mean()>.45 and right.mean()>.45:
                out["detection_method"]="score_panel_relative"
                return out
    return {}


def digit_crop(frame, slot, box):
    x,y,w,h = box
    # Red logo is on the left; blue logo is on the right.
    left, right = (.28,.97) if slot.startswith("red") else (.03,.72)
    pad = max(1, round(h*.06))
    return frame[y+pad:y+h-pad,x+int(w*left):x+int(w*right)]


def isolate_digits(frame, slot, box):
    """Find a regularly spaced, aligned digit run inside the full team cell."""
    x,y,w,h = box
    cell = frame[y:y+h,x:x+w]
    if cell.size == 0:
        return None
    gray = cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY)
    mask = (gray < 100).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    candidates = []
    for i,(a,b,c,d,area) in enumerate(stats[1:],1):
        if (.25*h <= d <= .65*h and .06*h <= c <= .40*h
                and .12*h <= b and b+d <= .90*h
                and .15 <= area/(c*d) <= .90):
            candidates.append((int(a),int(b),int(c),int(d),i))
    candidates.sort()
    runs = []
    for length in (3,4,5):
        for run in combinations(candidates,length):
            heights = [p[3] for p in run]
            tops = [p[1] for p in run]
            bottoms = [p[1]+p[3] for p in run]
            gaps = [q[0]-p[0]-p[2] for p,q in zip(run,run[1:])]
            if (max(heights)-min(heights) > .09*h or
                    max(tops)-min(tops) > .09*h or
                    max(bottoms)-min(bottoms) > .09*h or
                    any(g < 0 or g > .19*h for g in gaps)):
                continue
            edge = w-run[-1][0]-run[-1][2] if slot.startswith("red") else run[0][0]
            if not .015*w <= edge <= .24*w:
                continue
            runs.append((length,-max(gaps),-abs(edge-.10*w),run))
    if not runs:
        return None
    run = max(runs)[-1]
    # Keep only selected glyphs, excluding even dark monochrome logos.
    selected = np.isin(labels,[p[4] for p in run])
    a,b = run[0][0],min(p[1] for p in run)
    e,f = run[-1][0]+run[-1][2],max(p[1]+p[3] for p in run)
    glyphs = np.where(selected[b:f,a:e],0,255).astype(np.uint8)
    return cv2.copyMakeBorder(glyphs,4,4,4,4,cv2.BORDER_CONSTANT,value=255)


def read_team_slots(frame, known_team_numbers=None, errors=None):
    slots = dict.fromkeys(SLOTS)
    boxes = live_boxes(frame)
    if not boxes:
        return slots, "skipped: non-live scoreboard", 0.
    roster = set(known_team_numbers) if known_team_numbers is not None else None
    raw, confidences = [], []
    for slot in SLOTS:
        crop = digit_crop(frame, slot, boxes[slot])
        enlarged = cv2.resize(crop, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        data = safe_ocr(pytesseract.image_to_data, enlarged, errors, f"{slot}:primary", config="--psm 7 -c tessedit_char_whitelist=0123456789", output_type=Output.DICT)
        token = "".join(t.strip() for t in data["text"] if t.strip())
        confidence = max((float(c) for c in data["conf"] if float(c)>=0), default=0.)
        value = int(token) if re.fullmatch(r"[1-9][0-9]{2,4}", token) else None
        if value is None or (roster is not None and value not in roster):
            value, confidence, extra = _read_digits(crop, roster, errors, slot)
            token += " " + extra
        isolated = isolate_digits(frame, slot, boxes[slot])
        if isolated is not None:
            enlarged_digits = cv2.resize(isolated,None,fx=4,fy=4,interpolation=cv2.INTER_CUBIC)
            votes = []
            for psm in (7,8):
                result = safe_ocr(pytesseract.image_to_data, enlarged_digits, errors,
                    f"{slot}:isolated:psm{psm}", config=f"--psm {psm} -c tessedit_char_whitelist=0123456789",
                    output_type=Output.DICT)
                digits = "".join(str(t).strip() for t in result.get("text",[]) if str(t).strip())
                token += f" isolated{psm}:{digits}"
                if re.fullmatch(r"[1-9][0-9]{2,4}",digits) and (roster is None or int(digits) in roster):
                    votes.append((int(digits),max((float(c) for c in result.get("conf",[]) if float(c)>=0),default=0.)))
            if len(votes)==2 and votes[0][0]==votes[1][0]:
                value, confidence = votes[0][0],max(v[1] for v in votes)
        slots[slot] = value
        raw.append(f"{slot}: {token}")
        if value is not None:
            confidences.append(confidence)
    return slots, " | ".join(raw), round(sum(confidences)/len(confidences),1) if confidences else 0.


def _schedule_slots(schedule: list[dict] | None) -> dict[int, dict[str, int]]:
    """Index unique official matches with all four station assignments."""
    matches: dict[int, list[dict[str, int]]] = {}
    for item in schedule or []:
        try:
            number = int(item.get("matchNumber", item.get("match")))
        except (TypeError, ValueError):
            continue
        slots: dict[str, int] = {}
        for team in item.get("teams") or []:
            station = re.sub(r"[^a-z0-9]", "", str(team.get("station", "")).lower())
            raw_number = team.get("teamNumber", team.get("team"))
            if station not in SLOTS:
                continue
            try:
                slots[station] = int(raw_number)
            except (ValueError, TypeError):
                pass
        if len(slots) == 4 and len(set(slots.values())) == 4:
            matches.setdefault(number, []).append(slots)
    # Repeated match numbers from multiple divisions must not be conflated.
    return {number: options[0] for number, options in matches.items()
            if len(options) == 1 or all(option == options[0] for option in options)}


def stabilize_team_numbers(rows: list[dict], schedule: list[dict] | None = None, *, enable_voting=True) -> list[dict]:
    """Vote within consecutive match windows, with optional schedule verification.

    A unique official schedule entry is used only when independent OCR evidence
    agrees. Raw OCR values remain available in team_slots_raw.
    """
    expected = _schedule_slots(schedule)
    groups: list[list[dict]] = []
    active: list[dict] = []
    active_number = None
    blanks = 0
    for row in rows:
        number = row.get("match_number_candidate")
        if number is None:
            if active and blanks < 2:
                active.append(row)
                blanks += 1
            else:
                if active:
                    groups.append(active)
                active = []
                active_number = None
            continue
        if active and number != active_number:
            groups.append(active)
            active = []
        active.append(row)
        active_number = number
        blanks = 0
    if active:
        groups.append(active)

    for group in groups:
        matches = [r for r in group if r.get("match_number_candidate") is not None]
        if not matches:
            continue
        number = matches[0]["match_number_candidate"]
        voted: dict[str, int] = {}
        for slot in SLOTS:
            votes = Counter(row.get("team_slots_filtered", row.get("team_slots_raw", {})).get(slot)
                            for row in matches if row.get("team_slots_raw", {}).get(slot) is not None)
            if not votes:
                continue
            best, count = votes.most_common(1)[0]
            if sum(1 for n in votes if votes[n] == count) > 1:
                continue  # Never break a tie arbitrarily.
            if len(votes) == 1 or count >= 2:
                voted[slot] = best

        official = expected.get(number)
        agreements = sum(voted.get(slot) == team for slot, team in (official or {}).items())
        disagreements = sum(slot in voted and voted[slot] != team
                            for slot, team in (official or {}).items())
        consistent = agreements >= 1 and (
            disagreements == 0 or (agreements >= 2 and disagreements <= 1)
        )
        if official and consistent:
            resolved = official.copy()
            source = "first_schedule_verified"
        else:
            resolved = voted
            source = "temporal_ocr" if voted else "unresolved"
        for row in matches:
            individual = {k:v for k,v in row.get("team_slots_filtered", row.get("team_slots_raw", {})).items() if v is not None}
            if not enable_voting:
                official_agreements = sum(individual.get(k)==v for k,v in (official or {}).items())
                conflicts = sum(k in individual and individual[k]!=v for k,v in (official or {}).items())
                resolved = official.copy() if official and official_agreements >= 2 and not conflicts else individual
                source = "first_schedule_verified" if official and resolved == official and official_agreements >= 2 and not conflicts else "single_frame_ocr"
            resolved = {k: v for k, v in resolved.items() if v is not None}
            row["team_slots_voted"] = {slot: (voted if enable_voting else individual).get(slot) for slot in SLOTS}
            row["team_slots"] = {slot: resolved.get(slot) for slot in SLOTS}
            row["red_team_numbers"] = [resolved[slot] for slot in ("red1", "red2") if slot in resolved]
            row["blue_team_numbers"] = [resolved[slot] for slot in ("blue1", "blue2") if slot in resolved]
            row["team_number_candidates"] = sorted({v for v in resolved.values() if v is not None})
            row["team_number_source"] = source
            row["teams_complete"] = len(resolved) == 4 and len(set(resolved.values())) == 4
    return rows
