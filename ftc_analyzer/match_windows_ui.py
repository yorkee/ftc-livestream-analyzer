import json
import hashlib
from collections import Counter
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

import pandas as pd
import streamlit as st


def render_match_windows(windows, youtube_url, key):
    st.subheader("Candidate match windows")
    if not windows:
        st.warning("No match numbers were recognized yet.")
        return
    rows = []
    for item in windows:
        start = item.get("start_offset_seconds")
        if start is None:
            start = int(item["first_seen_seconds"])
        base = clean_video_url(youtube_url) if youtube_url else ""
        sep = "&" if "?" in base else "?"
        rows.append({**item, "youtube_link": f"{base}{sep}t={max(0, int(start))}s" if base else item.get("youtube_link")})
    df = pd.DataFrame(rows)
    selection = st.dataframe(df, use_container_width=True, height=320,
        key=key + "_windows", on_select="rerun", selection_mode="single-row",
        column_config={"youtube_link": st.column_config.LinkColumn("YouTube link")})
    if selection.selection.rows:
        link = rows[selection.selection.rows[0]]["youtube_link"]
        if link:
            st.caption("Copy selected match link using the copy icon:")
            st.code(link, language=None)
    st.download_button("Download candidate match windows (CSV)", df.to_csv(index=False),
        file_name="candidate_match_windows.csv", mime="text/csv", key=key + "_csv")
    st.download_button("Download candidate match windows (JSON)", json.dumps(rows, indent=2),
        file_name="windows.json", mime="application/json", key=key + "_json")
    st.caption("Scoreboard-observation windows, not verified match start/end times. The scoreboard may show an upcoming match before play begins.")


def render_saved_windows():
    import json
    import hashlib
    st.caption("Open saved candidate windows without downloading video or running OCR.")
    uploaded = st.file_uploader("Upload windows.json", type=["json"], key="windows_import_file")
    youtube_url = st.text_input("Original YouTube URL (optional for older files)", key="windows_import_url")
    if uploaded is None:
        return
    try:
        raw = uploaded.getvalue()
        windows = json.loads(raw)
        if not isinstance(windows, list) or any(not isinstance(row, dict) for row in windows):
            raise ValueError("Expected a JSON array of candidate match objects.")
        for row in windows:
            start = row.get("start_offset_seconds")
            if start is None:
                start = row.get("first_seen_seconds")
            int(start)
        if not youtube_url and any(not row.get("youtube_link") for row in windows):
            st.info("Enter the original YouTube URL to generate links for older exports.")
        render_match_windows(windows, youtube_url.strip(), "import_" + hashlib.sha256(raw).hexdigest()[:20])
    except (ValueError, TypeError, OverflowError, KeyError) as exc:
        st.error(f"Invalid windows.json: {exc}")


def clean_video_url(url):
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if k not in {"t", "start"}])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def load_rows(upload, required):
    rows = json.loads(upload.getvalue())
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not required.issubset(row) for row in rows
    ):
        raise ValueError("Expected a JSON array with fields: " + ", ".join(sorted(required)))
    return rows


def window_stats(windows):
    counts = Counter(row.get("match_number") for row in windows)
    return {
        "Candidate windows": len(windows),
        "With estimated start": sum(row.get("estimated_start_seconds") is not None for row in windows),
        "Without estimated start": sum(row.get("estimated_start_seconds") is None for row in windows),
        "Repeated-number windows": sum(n - 1 for n in counts.values()),
    }


def render_rebuild_windows():
    from ftc_analyzer.video_ocr import build_observed_match_windows

    st.caption("Rebuild from saved OCR observations. No video, Tesseract, FIRST API or database calls.")
    source = st.file_uploader("Upload OCR results.json", type=["json"], key="rebuild_ocr")
    baseline = st.file_uploader("Original windows.json (optional comparison)", type=["json"], key="rebuild_baseline")
    if source is None:
        return
    try:
        rows = load_rows(source, {"timestamp_seconds", "match_number_candidate"})
        if not rows:
            raise ValueError("OCR results are empty.")
        times = [row["timestamp_seconds"] for row in rows]
        if any(isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t < float("inf") for t in times):
            raise ValueError("Invalid timestamp_seconds.")
        if any(b <= a for a, b in zip(times, times[1:])):
            raise ValueError("OCR timestamps must be strictly increasing.")
        gaps = Counter(round(b - a) for a, b in zip(times, times[1:]) if b - a >= 1)
        inferred = gaps.most_common(1)[0][0] if gaps else 10
        old = load_rows(baseline, {"match_number", "first_seen_seconds"}) if baseline else None
        urls = {clean_video_url(row["youtube_link"]) for row in (old or []) if row.get("youtube_link")}
        default_url = next(iter(urls)) if len(urls) == 1 else ""
        identity = hashlib.sha256(source.getvalue() + (baseline.getvalue() if baseline else b"")).hexdigest()[:20]
        interval = st.number_input("Frame interval (seconds)", min_value=1, value=inferred, step=1, key="rebuild_interval_" + identity)
        url = st.text_input("Original YouTube URL", value=default_url, key="rebuild_url_" + identity).strip()
        if len(urls) > 1:
            st.warning("Baseline contains multiple video URLs; verify that it belongs to this recording.")
        st.caption(f"{len(rows):,} OCR frames. Detected OCR versions: " + ", ".join(sorted({str(row.get("ocr_version", "legacy")) for row in rows})))
        st.caption("Uses the existing segmentation algorithm. Repeated match numbers may be valid playoff matches or replays.")
        if not url:
            st.info("Enter a YouTube URL to include timestamp links in exports.")
        windows = build_observed_match_windows(rows, int(interval))
        stats = window_stats(windows)
        for col, (label, value) in zip(st.columns(4), stats.items()):
            col.metric(label, value, delta=value - window_stats(old)[label] if old is not None else None, delta_color="off")
        if old is not None:
            st.dataframe(pd.DataFrame({"Original": window_stats(old), "Rebuilt": stats}), use_container_width=True)
            def signature(row):
                return (row.get("match_number"), row.get("first_seen_seconds"), row.get("last_seen_seconds"), row.get("estimated_start_seconds"), tuple(sorted(row.get("team_numbers_seen") or [])))
            old_counts = Counter(map(signature, old))
            new_counts = Counter(map(signature, windows))
            with st.expander("Changed windows (exact observation comparison)"):
                for label, changes in [("Original only", old_counts - new_counts), ("Rebuilt only", new_counts - old_counts)]:
                    st.write(label)
                    st.dataframe(pd.DataFrame([dict(match_number=s[0], first_seen_seconds=s[1], last_seen_seconds=s[2], estimated_start_seconds=s[3], team_numbers_seen=list(s[4])) for s in changes.elements()]), use_container_width=True)
        counts = Counter(row["match_number"] for row in windows)
        review = [row for row in windows if counts[row["match_number"]] > 1 or row.get("estimated_start_seconds") is None or len(row.get("team_numbers_seen") or []) != 4]
        with st.expander(f"Review candidates ({len(review)})"):
            st.caption("Repeated number, missing start estimate or team count other than four. These are review flags, not confirmed duplicates or rejected matches.")
            st.dataframe(pd.DataFrame(review), use_container_width=True)
        render_match_windows(windows, url, "rebuild_" + identity)
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        st.error(f"Invalid input: {exc}")


def review_windows(windows, season, event, url, key, report=None):
    from copy import deepcopy
    from ftc_analyzer.match_verification import video_id
    identity = hashlib.sha256(json.dumps(windows, sort_keys=True).encode() + repr((season,event,url)).encode()).hexdigest()[:20]
    prefix = key + "_review_" + identity
    state = prefix + "_rows"
    if state not in st.session_state:
        st.session_state[state] = deepcopy(windows)
    rows = st.session_state[state]
    with st.expander("Manual Review & Correction" if report is None else "Correct verification results", expanded=report is not None):
        st.caption("Confirm playback yourself before marking a recording played. Original OCR evidence is preserved.")
        from ftc_analyzer.first_assisted import suggest_corrections, apply_correction
        official = st.session_state.get(key + "_official")
        if official and official[0] == (int(season), event, url):
            suggestions = suggest_corrections(rows, official[1], season, event, video_id(url))
            if report is not None:
                suggestions = [item for item in suggestions if report[item["row"]].get("verification_status") not in ("verified", "ocr_validated", "duplicate")]
            if suggestions:
                st.write("FIRST-assisted identity corrections")
                st.dataframe(pd.DataFrame([{**item, "row": item["row"] + 1} for item in suggestions]), use_container_width=True)
                st.caption("Review candidates retain their original gameplay eligibility. Confirm playback manually to recover excluded windows.")
                high = [item for item in suggestions if item["confidence"] == "high"]
                if st.button("Apply all high-confidence corrections", disabled=not high, key=prefix + "_bulk_" + str(report is not None)):
                    for item in high:
                        rows[item["row"]] = apply_correction(rows[item["row"]], item)
                    st.rerun()
                choice = st.selectbox("Suggested correction", range(len(suggestions)), format_func=lambda i: f"Row {suggestions[i]['row']+1}: Q{suggestions[i]['match_number']}", key=prefix + "_suggest_" + str(report is not None))
                if st.button("Apply selected identity correction", key=prefix + "_apply_suggest_" + str(report is not None)):
                    item = suggestions[choice]
                    rows[item["row"]] = apply_correction(rows[item["row"]], item)
                    st.rerun()
        table_revision = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()[:12]
        st.caption("Check the Edit box beside one recording to open its correction form below.")
        table = pd.DataFrame([
            {"phase": r.get("match_phase"), "match": r.get("match_number"),
             "first_seen": r.get("first_seen"), "start_seconds": r.get("estimated_start_seconds"),
             "teams": ", ".join(map(str, r.get("team_numbers_seen") or [])),
             "classification": r.get("window_classification"),
             "corrected": bool(r.get("manual_correction")), "youtube_link": r.get("youtube_link")}
            for r in rows
        ])
        if report is not None:
            table["status"] = [r.get("verification_status") for r in report]
            table["reason"] = [r.get("verification_reason") for r in report]
            table["target_event"] = [r.get("target_event_code") or r.get("event_code") for r in report]
            table["official_teams"] = [", ".join(map(str, r.get("official_teams") or [])) for r in report]
            table = table[["phase", "match", "target_event", "status", "reason", "teams", "official_teams", "start_seconds", "classification", "corrected", "first_seen", "youtube_link"]]
            # Preserve original row indexes for editing but hide ignored duplicate rows.
            table = table[table["status"] != "duplicate"]
            table_revision += "_" + hashlib.sha256(json.dumps(
                [r.get("verification_status") for r in report]).encode()).hexdigest()[:8]
        table.insert(0, "Edit", False)
        edited_table = st.data_editor(table, use_container_width=True, height=480,
            key=prefix+("_verified" if report is not None else "")+"_table_"+table_revision, hide_index=True,
            disabled=[c for c in table.columns if c != "Edit"],
            column_config={"Edit": st.column_config.CheckboxColumn("Edit", default=False),
                           "youtube_link": st.column_config.LinkColumn("YouTube")})
        adding = st.checkbox("Add a new match recording", key=prefix+("_verified" if report is not None else "")+"_add_"+table_revision)
        selected_rows = edited_table.index[edited_table["Edit"] == True].tolist()
        if not adding and len(selected_rows) != 1:
            if len(selected_rows) > 1:
                st.warning("Check only one Edit box at a time.")
            st.download_button("Save corrected windows.json", json.dumps(rows, indent=2), file_name="corrected_windows.json", mime="application/json", key=prefix+("_verified" if report is not None else "")+"_save")
            return rows
        selected = -1 if adding else int(selected_rows[0])
        st.subheader("Add recording" if adding else f"Edit recording {selected+1}")
        row = rows[selected] if selected >= 0 else {}
        revision = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:12]
        form = prefix + ("_verified" if report is not None else "") + str(selected) + revision
        with st.form(form):
            number = st.number_input("Match number", min_value=1, value=max(1,int(row.get("match_number") or 1)))
            phases = ["qualification", "playoff", "finals"]
            match_phase = st.selectbox("Phase", phases, index=phases.index(row["match_phase"]) if row.get("match_phase") in phases else 0)
            teams = st.text_input("Four team numbers (comma separated)", value=", ".join(map(str,row.get("team_numbers_seen") or [])))
            start = st.number_input("Start timestamp (seconds)", min_value=0, value=int(row.get("estimated_start_seconds") or row.get("first_seen_seconds") or 0))
            classes = ["played", "waiting", "practice_candidate", "ocr_error_candidate", "needs_review"]
            classification = st.selectbox("Classification", classes, index=classes.index(row["window_classification"]) if row.get("window_classification") in classes else 0)
            reason = st.text_input("Correction reason")
            confirmed = st.checkbox("I manually checked this recording and confirm the match, teams and start time")
            apply = st.form_submit_button("Apply correction")
        if apply:
            try:
                if not reason.strip():
                    raise ValueError("A correction reason is required")
                edited = deepcopy(row)
                original = deepcopy(row.get("manual_correction", {}).get("original", row)) if selected >= 0 else None
                if classification == "played":
                    if not confirmed:
                        raise ValueError("Confirm playback before marking played")
                    parsed = [int(t.strip()) for t in teams.split(",")]
                    if len(parsed) != 4 or len(set(parsed)) != 4 or min(parsed) <= 0:
                        raise ValueError("Enter four distinct positive team numbers")
                    v = video_id(url)
                    edited.update(match_number=int(number), match_phase=match_phase, team_numbers_seen=sorted(parsed),
                                  estimated_start_seconds=int(start), start_offset_seconds=int(start),
                                  estimated_start=f"{int(start)//3600:02d}:{int(start)//60%60:02d}:{int(start)%60:02d}",
                                  start_offset=f"{int(start)//3600:02d}:{int(start)//60%60:02d}:{int(start)%60:02d}",
                                  youtube_video_id=v, youtube_link=f"https://www.youtube.com/watch?v={v}&t={int(start)}s",
                                  season_year=int(season), event_code=event)
                    if selected == -1:
                        edited.update(first_seen_seconds=int(start), first_seen=edited["estimated_start"])
                elif selected == -1:
                    raise ValueError("New recordings must be confirmed played")
                edited.pop("truncation_correction", None)
                edited.update(window_classification=classification, eligible_for_verification=classification=="played",
                              needs_review=classification=="needs_review",
                              manual_correction={"original":original,"reason":reason.strip(),"confirmed_played":classification=="played" and confirmed})
                if selected == -1:
                    rows.append(edited)
                else:
                    rows[selected] = edited
                st.rerun()
            except (ValueError, TypeError) as exc:
                st.error(str(exc))
        if selected >= 0 and row.get("manual_correction") and st.button("Reset selected correction", key=form+"_reset"):
            original = row["manual_correction"]["original"]
            if original is None:
                rows.pop(selected)
            else:
                rows[selected] = deepcopy(original)
            st.rerun()
        st.download_button("Save corrected windows.json", json.dumps(rows, indent=2), file_name="corrected_windows.json", mime="application/json", key=prefix+("_verified" if report is not None else "")+"_save")
    return rows


def render_publication(report, season, event, url, key, job_id=None, queue_job=None):
    import os
    import requests
    from ftc_analyzer.match_verification import video_id
    from ftc_analyzer.publication import select_publication_subset, validate_publication_counts
    st.subheader("Publish to Supabase")
    eligible = [r for r in report if r.get("verification_status") in ("verified", "ocr_validated")]
    duplicates = sum(r.get("verification_status") == "duplicate" for r in report)
    st.caption(f"{len(eligible)} eligible recordings; {duplicates} duplicates ignored; "
               f"{len(report)-len(eligible)-duplicates} excluded or requiring verification review.")
    endpoint = os.environ.get("SUPABASE_URL", "").rstrip("/")
    secret = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not endpoint or not secret:
        st.info("Configure SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY on the Streamlit server.")
        return
    if not eligible:
        return
    if queue_job and any(r.get("verification_status") not in ("verified", "ocr_validated", "excluded", "duplicate") for r in report):
        st.warning("Unresolved verification rows remain in review; independent validated matches can be published.")
    payload = dict(p_season_year=int(season), p_event_code=event, p_youtube_video_id=video_id(url),
                   p_windows=eligible, p_processing_job_id=job_id)
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    preview_key = key + "_publication_subset_preview_v1"
    result_key = key + "_publication_result"
    def call(dry_run, rows):
        response = requests.post(endpoint + "/rest/v1/rpc/publish_ftc_match_windows",
            headers={"apikey":secret,"Authorization":"Bearer "+secret},
            json={**payload,"p_windows":rows,"p_dry_run":dry_run}, timeout=90)
        if not response.ok:
            raise ValueError(f"Publication API HTTP {response.status_code}: {response.text[:1500]}")
        result = response.json()
        if not isinstance(result, dict) or result.get("dry_run") is not dry_run or not isinstance(result.get("results"), list):
            raise ValueError("Unexpected publication API response")
        return result
    if st.button("Preview publication (dry run)", key=key+"_preview_run"):
        st.session_state.pop(preview_key,None)
        st.session_state.pop(result_key,None)
        try:
            full_preview = call(True, eligible)
            selected, deferred = select_publication_subset(eligible, full_preview)
            preview = call(True, selected) if deferred and selected else full_preview
            st.session_state[preview_key] = (fingerprint, full_preview, selected, deferred, preview)
        except (requests.RequestException, ValueError) as exc:
            st.error(f"Preview failed: {exc}")
    saved = st.session_state.get(preview_key)
    if not saved or saved[0] != fingerprint:
        return
    _, full_preview, selected, deferred, preview = saved
    st.dataframe(pd.DataFrame(full_preview["results"]), use_container_width=True)
    st.download_button("Download full publication preview", json.dumps(full_preview, indent=2),
                       file_name="publication_preview.json", mime="application/json", key=key+"_full_preview_download")
    if deferred:
        st.warning(f"{len(deferred)} recordings are deferred by database checks. "
                   f"{len(selected)} independent recordings have been selected for a fresh dry run.")
        st.dataframe(pd.DataFrame(deferred), use_container_width=True)
        st.download_button("Download deferred recordings", json.dumps(deferred, indent=2),
                           file_name="publication_deferred.json", mime="application/json", key=key+"_deferred_download")
    if not selected:
        st.info("No independent recordings passed database review.")
        return
    if deferred:
        st.subheader("Publication subset — rechecked")
        st.dataframe(pd.DataFrame(preview["results"]), use_container_width=True)
    for col, label, field in zip(st.columns(4), ("To insert","To update","Existing / duplicate","Review"), ("insert_count","update_count","skip_count","review_count")):
        col.metric(label, preview.get(field,0))
    try:
        counts = validate_publication_counts(preview, len(selected))
    except ValueError as exc:
        st.warning(str(exc))
        return
    confirmed = st.checkbox(f"Authorize publication of these {len(selected)} rechecked recordings; deferred rows stay unpublished",
                           key=key+"_confirm_subset_"+fingerprint)
    if st.button("Publish to Supabase", key=key+"_publish_subset_"+fingerprint, disabled=not confirmed or (not queue_job and not (counts["insert"] or counts["update"]))):
        try:
            actual = call(False, selected) if counts["insert"] or counts["update"] else preview
            validate_publication_counts(actual, len(selected))
            if queue_job:
                from .competition_queue import CompetitionQueue
                from .queue_publication import publication_summary
                summary = dict(queue_job.get("result_summary") or {})
                summary.pop("publication_error", None)
                summary.update(publication_summary(report, actual, deferred))
                CompetitionQueue().record_publication(queue_job, summary)
                st.session_state.pop("queue_page_cache", None)
            st.session_state[result_key] = (fingerprint, actual)
        except (requests.RequestException, ValueError, RuntimeError) as exc:
            st.error(f"Publication failed or outcome uncertain: {exc}. Run a new preview before retrying.")
    result = st.session_state.get(result_key)
    if result and result[0] == fingerprint:
        actual = result[1]
        st.write(f"Publication result: {actual.get('insert_count',0)} inserted, {actual.get('skip_count',0)} skipped, {actual.get('review_count',0)} review.")
        st.dataframe(pd.DataFrame(actual["results"]), use_container_width=True)
        st.download_button("Download publication result", json.dumps(actual,indent=2), file_name="publication_result.json", mime="application/json", key=key+"_publication_download")


def render_verification(username, token, context=None, key="verify"):
    from ftc_analyzer.match_verification import fetch_official_matches, verify_with_first, video_id
    st.caption("Read-only validation: official FIRST qualification, playoff and finals verification, including conservative roster-assisted truncation fixes. No OCR or database writes.")
    try:
        if context is not None:
            windows = context["windows"]
            season, event, url = context["season"], context["event"], context["url"]
            st.caption(f"Current OCR results: {len(windows)} windows · {season} · {event or 'Missing event code'}")
            st.write(url or "Missing YouTube URL")
        else:
            upload = st.file_uploader("Upload match windows.json", type=["json"], key=key + "_file")
            if upload is None:
                return
            windows = load_rows(upload, {"match_number", "match_phase", "eligible_for_verification"})
            identity_seed = hashlib.sha256(upload.getvalue()).hexdigest()[:20]
            def unique(field, default):
                values = {row[field] for row in windows if row.get(field) is not None and row.get(field) != ""}
                return next(iter(values)) if len(values) == 1 else default
            urls = {clean_video_url(row["youtube_link"]) for row in windows if row.get("youtube_link")}
            suffix = key + "_" + identity_seed
            season = st.number_input("Verification season", min_value=2023, max_value=2035, value=int(unique("season_year", 2026)), key=suffix + "_season")
            event = st.text_input("Verification FIRST event code", value=str(unique("event_code", "")), key=suffix + "_event")
            url = st.text_input("Expected original YouTube URL", value=next(iter(urls)) if len(urls) == 1 else "", key=suffix + "_url")
        event, url = event.strip().upper(), url.strip()
        if not windows:
            return
        if url:
            base = clean_video_url(url)
            sep = "&" if "?" in base else "?"
            windows = [{**row, "youtube_link": row.get("youtube_link") or f"{base}{sep}t={int(row.get('estimated_start_seconds') or row.get('first_seen_seconds') or 0)}s"} for row in windows]
        source_windows = windows
        windows = review_windows(source_windows, season, event, url, key)
        identity = hashlib.sha256(json.dumps(windows, sort_keys=True).encode() + repr((season,event,url,username,"manual_review_v4")).encode()).hexdigest()
    except (ValueError, TypeError, KeyError) as exc:
        st.error(f"Invalid verification input: {exc}")
        return
    report_key = key + "_report"
    if st.button("Verify against FIRST", disabled=not (event and url and username and token), key=key + "_run"):
        st.session_state.pop(report_key, None)
        try:
            v = video_id(url)
            with st.spinner("Retrieving official FIRST results..."):
                has_qual = any(row.get("match_phase") == "qualification" for row in windows)
                official = [] if not has_qual else fetch_official_matches(season, event, username, token)
                st.session_state[key + "_official"] = ((int(season), event, url), official)
                report = verify_with_first(windows, official, season, event, v, username, token)
            st.session_state[report_key] = (identity, report)
        except Exception as exc:
            st.error(f"Verification failed: {exc}")
    saved = st.session_state.get(report_key)
    if saved and saved[0] == identity:
        report = saved[1]
        counts = Counter(r["verification_status"] for r in report)
        for col, label, count in zip(st.columns(5),
                                     ("Verified", "OCR validated", "Review", "Excluded", "Duplicates ignored"),
                                     (counts["verified"], counts["ocr_validated"], counts["review"] + counts["suspected_invalid"],
                                      counts["excluded"], counts["duplicate"])):
            col.metric(label, count)
        issues = [{"row": i+1, "match": r.get("match_number"), "phase": r.get("match_phase"),
                   "status": r.get("verification_status"), "reason": r.get("verification_reason"),
                   "official teams": r.get("official_teams")} for i,r in enumerate(report)
                  if r.get("verification_status") not in ("verified", "ocr_validated", "duplicate")]
        if issues:
            st.dataframe(pd.DataFrame(issues), use_container_width=True)
        if counts["duplicate"]:
            with st.expander(f"Ignored duplicate windows ({counts['duplicate']})", expanded=False):
                st.caption("Already covered by a verified recording. These rows are not published or counted as review.")
                st.dataframe(pd.DataFrame([{"row": i+1, "phase": r.get("match_phase"),
                                           "match": r.get("match_number"), "kept row": r.get("duplicate_of_row"),
                                           "reason": r.get("verification_reason")}
                                          for i, r in enumerate(report) if r.get("verification_status") == "duplicate"]),
                             use_container_width=True)
        corrected = [{"row": i+1, "phase": r.get("match_phase"), "match": r.get("match_number"),
                      "status": r.get("verification_status"),
                      "original OCR": audit["original_ocr_teams"], "corrected teams": r["team_numbers_seen"],
                      "corrections": ", ".join(f"{v['ocr']} → {v['official']} ({v['votes']}/{audit['frames_seen']} frames)" for v in audit["replacements"])}
                     for i, r in enumerate(report) if r.get("verification_status") in ("verified", "ocr_validated")
                     and (audit := r.get("truncation_correction"))]
        if corrected:
            st.subheader(f"Roster-assisted truncation corrections ({len(corrected)})")
            st.dataframe(pd.DataFrame(corrected), use_container_width=True)
        review_windows(source_windows, season, event, url, key, report=report)
        st.caption("After applying a correction, press Verify against FIRST again to refresh the results.")
        st.download_button("Download verification report", json.dumps(report, indent=2),
                           file_name="verification_report.json", mime="application/json", key=key + "_download")
        st.caption("Verified means official qualification or finals identity and team set agree. Archived OCR-validated playoffs also require an official match and team set. Roster-assisted fixes retain original OCR evidence in the report. Neither independently verifies video provenance or timestamp accuracy.")
        render_publication(report, season, event, url, key, context.get("job_id") if context else None, context.get("queue_job") if context else None)


def render_windows_import(username="", token=""):
    st.header("Match Windows Viewer")
    view, rebuild, verify, publish = st.tabs(["View saved windows", "Rebuild from OCR", "Verify against FIRST", "Publish to Supabase"])
    with view:
        render_saved_windows()
    with rebuild:
        render_rebuild_windows()

    with verify:
        render_verification(username, token)

    with publish:
        from ftc_analyzer.publication_ui import render_publication
        render_publication()
