import streamlit as st
from ftc_analyzer.single_clip_publication import fetch_completed_matches, official_payload, publish_clip
from ftc_analyzer.single_clip import parse_clip_url, canonical_url, process_clip, observed_teams


def render_single_clip(data_dir, max_height, username, token):
    st.subheader("Single Match Clip")
    st.caption("OCR is optional. Select the official FIRST match even when no scoreboard is visible.")
    if st.session_state.pop("clip_reset", False):
        for key in ("clip_url", "clip_evidence", "clip_preview_result"):
            st.session_state.pop(key, None)
    if "clip_published" in st.session_state:
        st.success(f"Previous publication: {st.session_state.pop('clip_published')}")
    url = st.text_input("YouTube clip URL", key="clip_url")
    if not url:
        return
    try:
        video, initial_start = parse_clip_url(url)
    except ValueError as exc:
        st.warning(str(exc))
        return
    mode = st.radio("Match entry mode", ["Select official match", "Manually enter match"], horizontal=True, key="clip_mode")
    teams = {}
    if mode == "Select official match":
        interval = st.selectbox("Clip frame interval", [2, 5, 10], index=1, key="clip_interval")
        identity = (video, interval, max_height)
        if st.button("Download, capture and run OCR", key="clip_ocr"):
            st.session_state.pop("clip_evidence", None)
            try:
                with st.spinner("Processing individual clip..."):
                    rows = process_clip(video, data_dir, interval, max_height)
                st.session_state.clip_evidence = (identity, observed_teams(rows))
            except Exception as exc:
                st.warning(f"OCR unavailable: {exc}. Continue with manual selection.")
        evidence = st.session_state.get("clip_evidence")
        teams = evidence[1] if evidence and evidence[0] == identity else {}
        if teams and any(teams.values()):
            st.write("Observed OCR teams", teams)
        else:
            st.info("No OCR evidence available. Select the official match manually.")
    season = st.number_input("FIRST season", min_value=2019, max_value=2035, value=2026, key="clip_season")
    event = st.text_input("Official event code", key="clip_event").strip().upper()
    level = st.selectbox("Match type", ["qual", "playoff"], key="clip_level")
    context = (season, event, level)
    manual = mode == "Manually enter match"
    if manual:
        number = st.number_input("Match number", min_value=1, step=1, key=f"clip_manual_number_{video}")
        series = st.text_input("Series (optional)", key=f"clip_manual_series_{video}") if level == "playoff" else ""
        st.caption("Optional team numbers help distinguish matches. Official teams and scores are retrieved from FIRST.")
        cols = st.columns(4)
        entered = {slot: col.text_input(slot.title(), key=f"clip_manual_{video}_{slot}").strip()
                   for slot, col in zip(("red1", "red2", "blue1", "blue2"), cols)}
        if any(value and (not value.isdigit() or int(value) <= 0) for value in entered.values()) or (series and not series.isdigit()):
            st.warning("Enter positive team numbers and a numeric series.")
            return
    else:
        number, series, entered = None, "", {}
    if st.button("Find official match" if manual else "Load official matches", disabled=not (event and username and token), key="clip_load"):
        st.session_state.pop("clip_schedule", None)
        try:
            matches = fetch_completed_matches(int(season), event, level, username, token)
            st.session_state.clip_schedule = (context, matches)
        except Exception as exc:
            st.error(str(exc))
    loaded = st.session_state.get("clip_schedule")
    if not loaded or loaded[0] != context:
        return
    matches = loaded[1]
    if not matches:
        st.warning("No official matches returned.")
        return
    def official_slots(match):
        return {str(t.get("station", "")).lower(): t.get("teamNumber") for t in match.get("teams", [])}
    def score(match):
        slots = official_slots(match)
        return sum(v is not None and slots.get(k) == v for k, v in teams.items())
    if manual:
        matches = [m for m in matches if str(m.get("matchNumber")) == str(number)
                   and (not series or str(m.get("series") or 0) == str(int(series)))
                   and all(not value or str(official_slots(m).get(slot)) == str(int(value))
                           for slot, value in entered.items())]
        if not matches:
            st.warning("No completed official match matches these details. Check the match number, series and teams.")
            return
        if len(matches) != 1:
            st.warning("Multiple official matches match these details. Enter the series or additional team numbers.")
            return
        match = matches[0]
        st.success(f"Official match found: {match.get('description', '')} #{match.get('matchNumber')}")
    else:
        order = sorted(range(len(matches)), key=lambda i: -score(matches[i]))
        selected = st.selectbox("Official match", order, index=None,
            format_func=lambda i: f"{matches[i].get('description', '')} #{matches[i].get('matchNumber')} | series {matches[i].get('series', '')} | OCR agreement {score(matches[i])}/4",
            key=f"clip_match_{video}_{season}_{event}_{level}")
        if selected is None:
            return
        match = matches[selected]
    slots = official_slots(match)
    st.write("Official FIRST teams", slots)
    if any(v is not None and slots.get(k) != v for k, v in teams.items()):
        st.warning("OCR differs from the selected official match. Review the video before publishing.")
    start = st.number_input("Video start (seconds)", min_value=0, value=initial_start, key=f"clip_start_{video}_{initial_start}")
    st.video(canonical_url(video), start_time=int(start))
    try:
        official = official_payload(match)
    except (ValueError, KeyError, TypeError) as exc:
        st.error(f"Invalid official result: {exc}")
        return
    st.write(f"Official score: Red {official['score_red']} – Blue {official['score_blue']}")
    signature = (context, video, int(start), official)
    if st.button("Preview publication", key="clip_preview"):
        st.session_state.pop("clip_preview_result", None)
        try:
            result = publish_clip(season, event, level, video, start, match)
            st.session_state.clip_preview_result = (signature, result)
        except Exception as exc:
            st.error(str(exc))
    preview = st.session_state.get("clip_preview_result")
    if not preview or preview[0] != signature:
        return
    st.write(preview[1])
    if preview[1].get("action") != "insert":
        st.info("No new recording to publish.")
        return
    def reset_clip():
        for key in ("clip_url", "clip_evidence", "clip_preview_result"):
            st.session_state.pop(key, None)
    left, right = st.columns(2)
    publish = left.button("Publish", key="clip_publish")
    another = right.button("Publish & Add Another", key="clip_publish_another")
    if publish or another:
        try:
            fresh = fetch_completed_matches(int(season), event, level, username, token)
            candidates = [m for m in fresh if official_payload(m) == official]
            if len(candidates) != 1:
                raise ValueError("Official match changed or is ambiguous; reload matches.")
            result = publish_clip(season, event, level, video, start, candidates[0], dry_run=False)
            st.session_state.pop("clip_preview_result", None)
            st.success(f"Publication result: {result}")
            if another:
                st.session_state.clip_published = result
                st.session_state.clip_reset = True
                st.rerun()
        except Exception as exc:
            st.error(str(exc))
