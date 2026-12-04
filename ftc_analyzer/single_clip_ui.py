import streamlit as st
from ftc_analyzer.first_api import fetch_event_schedule
from ftc_analyzer.single_clip import parse_clip_url, canonical_url, process_clip, observed_teams


def render_single_clip(data_dir, max_height, username, token):
    st.subheader("Single Match Clip")
    st.caption("OCR is optional. Select the official FIRST match even when no scoreboard is visible.")
    url = st.text_input("YouTube clip URL", key="clip_url")
    if not url:
        return
    try:
        video, initial_start = parse_clip_url(url)
    except ValueError as exc:
        st.warning(str(exc))
        return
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
    if st.button("Load official matches", disabled=not (event and username and token), key="clip_load"):
        st.session_state.pop("clip_schedule", None)
        try:
            matches = fetch_event_schedule(int(season), event, level, username, token)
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
    order = sorted(range(len(matches)), key=lambda i: -score(matches[i]))
    selected = st.selectbox("Official match", order, index=None,
        format_func=lambda i: f"{matches[i].get('description', '')} #{matches[i].get('matchNumber')} | series {matches[i].get('series', '')} | OCR agreement {score(matches[i])}/4",
        key=f"clip_match_{season}_{event}_{level}")
    if selected is None:
        return
    match = matches[selected]
    slots = official_slots(match)
    st.write("Official FIRST teams", slots)
    if any(v is not None and slots.get(k) != v for k, v in teams.items()):
        st.warning("OCR differs from the selected official match. Review the video before publishing.")
    start = st.number_input("Video start (seconds)", min_value=0, value=initial_start, key=f"clip_start_{video}_{initial_start}")
    st.video(canonical_url(video), start_time=int(start))
    st.caption("Publication is not enabled yet; official match result validation and transactional publication are pending.")
