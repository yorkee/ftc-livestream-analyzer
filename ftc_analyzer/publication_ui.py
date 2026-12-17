"""Explicit preview and publication of saved verification reports."""
import hashlib
import json
import pandas as pd
import streamlit as st
from .publication import Publisher, prepare_report, select_publication_subset, validate_publication_counts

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
    duplicates = sum(r.get("verification_status") == "duplicate" for r in report)
    st.write(f"Eligible: {len(payload['p_windows'])}; duplicates ignored: {duplicates}; "
             f"excluded/review: {len(report)-len(payload['p_windows'])-duplicates}")
    if st.button("Preview publication"):
        st.session_state.pop("publication_preview", None)
        st.session_state.pop("publication_result", None)
        try:
            publisher = Publisher()
            eligible = payload["p_windows"]
            full_preview = publisher.publish(eligible)
            selected, deferred = select_publication_subset(eligible, full_preview)
            preview = publisher.publish(selected) if deferred and selected else full_preview
            st.session_state["publication_preview"] = (identity, full_preview, selected, deferred, preview)
        except Exception as exc:
            st.error(str(exc))
    preview = st.session_state.get("publication_preview")
    if not preview or preview[0] != identity:
        return
    def show(result):
        st.write({k: v for k, v in result.items() if k != "results"})
        st.dataframe(pd.DataFrame(result["results"]), use_container_width=True)
    if len(preview) != 5:
        st.info("Run a new publication preview.")
        return
    _, full_preview, selected, deferred, checked = preview
    show(full_preview)
    if deferred:
        st.warning(f"{len(deferred)} recordings are deferred; {len(selected)} independent recordings were selected.")
        st.dataframe(pd.DataFrame(deferred), use_container_width=True)
        if selected:
            st.subheader("Publication subset — rechecked")
            show(checked)
    if not selected:
        return
    try:
        counts = validate_publication_counts(checked, len(selected))
    except ValueError as exc:
        st.warning(str(exc))
        return
    confirmed = st.checkbox(f"Authorize publication of {len(selected)} rechecked recordings; deferred rows stay unpublished", key="confirm_subset_" + identity)
    if st.button("Publish to Supabase", disabled=not confirmed or not (counts["insert"] or counts["update"])):
        try:
            result = Publisher().publish(selected, dry_run=False)
            validate_publication_counts(result, len(selected))
            st.session_state["publication_result"] = (identity, result)
        except Exception as exc:
            st.error(str(exc))
    saved = st.session_state.get("publication_result")
    if saved and saved[0] == identity:
        show(saved[1])
        st.download_button("Download publication results", json.dumps(saved[1], indent=2), "publication_results.json", "application/json")
