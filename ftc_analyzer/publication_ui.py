"""Explicit preview and publication of saved verification reports."""
import hashlib
import json
import pandas as pd
import streamlit as st
from .publication import Publisher, prepare_report

def render_publication():
    st.caption("Publish verified qualification and finals windows, and OCR-validated ordinary playoffs. Existing database match identities and rosters are required.")
    upload = st.file_uploader("Verification report JSON", type=["json"], key="publication_report")
    if upload is None:
        return
    try:
        report = json.loads(upload.getvalue())
        payload = prepare_report(report)
    except (ValueError, TypeError) as exc:
        st.error(str(exc))
        return
    identity = hashlib.sha256(upload.getvalue()).hexdigest()
    st.write({k: v for k, v in payload.items() if k != "p_windows"})
    st.write(f"Eligible: {len(payload['p_windows'])}; excluded/review: {len(report)-len(payload['p_windows'])}")
    if st.button("Preview publication"):
        st.session_state.pop("publication_preview", None)
        st.session_state.pop("publication_result", None)
        try:
            st.session_state["publication_preview"] = (identity, Publisher().publish(report))
        except Exception as exc:
            st.error(str(exc))
    preview = st.session_state.get("publication_preview")
    if not preview or preview[0] != identity:
        return
    def show(result):
        st.write({k: v for k, v in result.items() if k != "results"})
        st.dataframe(pd.DataFrame(result["results"]), use_container_width=True)
    show(preview[1])
    confirmed = st.checkbox("Publish eligible inserts; review rows remain unpublished", key="confirm_" + identity)
    if st.button("Publish to Supabase", disabled=not confirmed or not (preview[1].get("insert_count") or preview[1].get("update_count"))):
        try:
            result = Publisher().publish(report, dry_run=False)
            st.session_state["publication_result"] = (identity, result)
        except Exception as exc:
            st.error(str(exc))
    saved = st.session_state.get("publication_result")
    if saved and saved[0] == identity:
        show(saved[1])
        st.download_button("Download publication results", json.dumps(saved[1], indent=2), "publication_results.json", "application/json")
