import json
from pathlib import Path
import streamlit as st
from .match_windows_ui import render_match_windows, render_verification
from .competition_queue import CompetitionQueue, process_job, process_batch, rebuild_saved_job_windows


def render_competition_queue(data_dir, interval, max_height, username="", token=""):
    st.header("Competition Queue")
    st.caption("Verified recordings queued by the directory. Queue processing automatically validates and publishes eligible recordings. Published recordings include the source event and its championship finals. Partially published means validated matches were published but other windows still require review.")
    auto_publication = st.checkbox("Automatically validate and publish queue jobs", value=True)
    status = st.selectbox("Job status", ["All", "pending", "not_validated", "partially_published", "published", "processing", "failed"])
    page = st.number_input("Queue page", min_value=1, value=1, step=1)
    refresh = st.button("Refresh queue")
    try:
        queue = CompetitionQueue()
        from time import monotonic
        cache_key = (status, page, queue.url)
        cached = st.session_state.get("queue_page_cache")
        if refresh or not cached or cached[0] != cache_key or monotonic() - cached[1] >= 30:
            jobs = queue.list_jobs(None if status == "All" else status, offset=(page - 1) * 200)
            st.session_state["queue_page_cache"] = (cache_key, monotonic(), jobs)
        else:
            jobs = cached[2]
    except Exception as exc:
        st.warning(str(exc))
        return
    if "queue_batch_outcomes" in st.session_state:
        issues = [r for r in st.session_state["queue_batch_outcomes"] if r.get("error")]
        if issues:
            st.subheader("Batch issues")
            st.dataframe(issues, use_container_width=True)
    confirmed = st.checkbox("Confirm sequential processing of all pending recordings")
    if st.button("Process all pending jobs", disabled=not confirmed):
        try:
            pending = []
            offset = 0
            while True:
                chunk = queue.list_jobs("pending", limit=200, offset=offset)
                pending.extend(chunk)
                if len(chunk) < 200:
                    break
                offset += len(chunk)
            bar = st.progress(0, text="Starting batch")
            def batch_progress(job, percent, message):
                bar.progress(percent, text=f"#{job['id']} {job['event_code']}: {message}")
            st.session_state["queue_batch_outcomes"] = process_batch(queue, pending, data_dir, int(interval), int(max_height), batch_progress, auto_publication=auto_publication, username=username, token=token)
            st.session_state.pop("queue_page_cache", None)
            st.rerun()
        except Exception as exc:
            st.error(f"Batch setup failed: {exc}")
    if not jobs:
        st.info("No jobs on this page.")
        return
    fields = ("id", "display_status", "season_year", "event_code", "event_name", "date_start", "date_end", "video_url", "published_recordings",
              "priority", "attempts", "progress_percent", "lease_expires_at", "last_error")
    st.caption("Select one or more competition recordings from the table.")
    # Reset positional selection when the visible job IDs or ordering change.
    table_key = "queue_table_" + "_".join(str(j["id"]) for j in jobs)
    selection = st.dataframe([{k: job.get(k) for k in fields} for job in jobs],
                 use_container_width=True, key=table_key, on_select="rerun",
                 selection_mode="multi-row",
                 column_config={"date_start": "Event start", "date_end": "Event end", "display_status": "Status", "published_recordings": "Published recordings"})
    if not selection.selection.rows:
        return
    selected_rows = [jobs[i] for i in sorted(selection.selection.rows)]
    if len(selected_rows) > 1:
        eligible = [j for j in selected_rows if j["status"] == "pending" and j["attempts"] < 5]
        st.caption(f"{len(selected_rows)} selected; {len(eligible)} eligible for processing.")
        confirm_batch = st.checkbox("Confirm processing selected recordings", key="confirm_selected_batch")
        if st.button(f"Process selected jobs ({len(eligible)})", disabled=not confirm_batch or not eligible):
            bar = st.progress(0, text="Starting selected batch")
            def selected_progress(job, percent, message):
                bar.progress(percent, text=f"#{job['id']} {job['event_code']}: {message}")
            st.session_state["queue_batch_outcomes"] = process_batch(queue, selected_rows, data_dir, int(interval), int(max_height), selected_progress, auto_publication=auto_publication, username=username, token=token)
            st.session_state.pop("queue_page_cache", None)
            st.rerun()
        st.info("Select exactly one recording to inspect saved results or retry it manually.")
        return
    job = selected_rows[0]
    selected = job["id"]
    st.write(f"Selected: #{selected} · {job['event_name']}")
    st.caption(f"Status: {job['display_status'].replace('not_validated', 'Not Validated Yet')} · {job['published_recordings']} published recordings")
    if job.get("last_error"):
        st.error(job["last_error"])
    if job.get("display_status") == "partially_published":
        summary = job.get("result_summary") or {}
        st.warning(f"{summary.get('verification_review_count', 0)} windows need verification review; "
                   f"{summary.get('database_deferred_count', 0)} recordings were deferred by database checks. "
                   "Published matches are not blocked.")
    if job.get("result_summary") and (job.get("last_error") or not job["result_summary"].get("published") or job.get("display_status") == "partially_published"):
        st.json(job["result_summary"])
    def show_results():
        folder = Path(data_dir) / "competition_queue" / str(selected) / str(job["attempts"]) / "ocr"
        base = Path(data_dir) / "competition_queue" / str(selected)
        candidates = [base / str(n) / "ocr" for n in range(int(job["attempts"]), 0, -1)]
        available = [p for p in candidates if (p / "windows.json").is_file() or (p / "results.json").is_file()]
        if available:
            folder = st.selectbox("Saved attempt", available, format_func=lambda p: p.parent.name, key=f"artifact_attempt_{selected}")
        raw = folder / "results.json"
        saved_report = folder / "verification_report.json"
        if saved_report.is_file():
            st.download_button("Download previous verification report", saved_report.read_bytes(), file_name="verification_report.json", key=f"report_{selected}")
        for name in ("publication_preview.json", "publication_deferred.json", "publication_selected_preview.json"):
            artifact = folder / name
            if artifact.is_file():
                st.download_button(f"Download {name}", artifact.read_bytes(), file_name=name,
                                   key=f"{name}_{selected}_{folder.parent.name}")
        if raw.is_file():
            st.download_button("Download saved OCR results", raw.read_bytes(), file_name="results.json", mime="application/json", key=f"raw_{selected}")
        path = folder / "windows.json"
        # Preserve previous reports, windows and manual edits. Rebuild explicitly
        # from the same attempt's cached OCR, with the new window version.
        from .video_ocr import MATCH_WINDOW_VERSION
        rebuilt = folder / f"windows_v{MATCH_WINDOW_VERSION}.json"
        if raw.is_file() and st.button("Rebuild match windows from saved OCR (no download or OCR)", key=f"rebuild_{selected}_{folder.parent.name}"):
            try:
                rows = json.loads(raw.read_text(encoding="utf-8"))
                windows = rebuild_saved_job_windows(job, rows)
                tmp = rebuilt.with_suffix(".tmp")
                tmp.write_text(json.dumps(windows, indent=2), encoding="utf-8")
                tmp.replace(rebuilt)
                st.success(f"Rebuilt {len(windows)} windows; original windows and reports retained.")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                st.warning(f"Rebuild failed: {exc}")
        if rebuilt.is_file():
            if st.checkbox("Use rebuilt match windows", value=True, key=f"use_rebuilt_{selected}_{folder.parent.name}"):
                path = rebuilt
        if not path.is_file():
            st.info("Candidate match results are not available on this computer.")
            return
        try:
            windows = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(windows, list) or not windows or any(not isinstance(w, dict) or w.get("event_code") != job["event_code"] or w.get("season_year") != job["season_year"] or w.get("youtube_video_id") != job["youtube_video_id"] for w in windows):
                raise ValueError("Saved windows do not match queue identity")
            render_match_windows(windows, job["video_url"], f"queue_{selected}_{job['attempts']}")
            st.download_button("Download saved windows", path.read_bytes(), file_name=path.name, mime="application/json", key=f"windows_{selected}")
            if job["status"] == "completed":
                st.subheader("Review / Resume — Verify match windows")
                # Publication can occur inside verification; do not reuse this snapshot on the next rerun.
                st.session_state.pop("queue_page_cache", None)
                render_verification(username, token, {"windows": windows, "season": int(job["season_year"]), "event": job["event_code"], "url": job["video_url"], "job_id": selected, "queue_job": job, "artifact_dir": folder}, key=f"queue_verify_{selected}_{folder.parent.name}")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            st.warning(f"Could not read candidate match windows: {type(exc).__name__}")
    if job["status"] in ("completed", "failed"):
        show_results()
    st.caption("Full recording; raw OCR defaults. Sampling and resolution use the sidebar settings.")
    confirm = st.checkbox("Confirm manual processing of this full recording", key=f"queue_confirm_{selected}")
    if st.button("Process selected job", disabled=not confirm or job["status"] != "pending" or job["attempts"] >= 5):
        bar = st.progress(0, text="Claiming job")
        import pandas as pd
        metrics = st.empty()
        st.subheader("Live OCR results (latest 50 frames)")
        raw_table = st.empty()
        st.subheader("Live candidate match windows (provisional)")
        window_table = st.empty()
        def preview(rows, windows, stats):
            metrics.json(stats)
            raw_table.dataframe(pd.DataFrame(rows[-50:]), use_container_width=True)
            window_table.dataframe(pd.DataFrame(windows), use_container_width=True,
                column_config={"youtube_link": st.column_config.LinkColumn("YouTube link")})
        try:
            process_job(queue, job, data_dir, int(interval), int(max_height),
                        lambda p, message: bar.progress(p, text=message), preview, auto_publication=auto_publication, username=username, token=token)
            st.session_state.pop("queue_page_cache", None)
            st.rerun()
        except Exception as exc:
            st.error(f"Processing stopped: {type(exc).__name__}: {exc}")
    retry = st.checkbox("Confirm manual retry", key=f"queue_retry_{selected}")
    if st.button("Requeue failed job", disabled=not retry or job["status"] != "failed" or job["attempts"] >= 5):
        try:
            queue.retry(job)
            st.session_state.pop("queue_page_cache", None)
            st.rerun()
        except Exception as exc:
            st.error(str(exc))
