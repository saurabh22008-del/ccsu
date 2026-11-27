from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

# Keep Playwright browsers with this project. The desktop sandbox gives each
# process a temporary LOCALAPPDATA path, which is not shared with the installer.
os.environ.setdefault(
    "PLAYWRIGHT_BROWSERS_PATH",
    str(Path(__file__).resolve().parent / ".playwright-browsers"),
)

import pandas as pd
import streamlit as st
from streamlit_autorefresh import st_autorefresh

from ccsu_fetcher.config import (
    DEFAULT_OUTPUT_DIR,
    DATABASE_FILENAME,
    PORTAL_URL,
    OBSERVED_MARKSHEET_OPTIONS,
)
from ccsu_fetcher.database import QueueDatabase
from ccsu_fetcher.importer import InputRecord, load_excel_data
from ccsu_fetcher.reports import (
    batch_directory,
    write_validation_error_report,
)
from ccsu_fetcher.worker import BatchWorker


st.set_page_config(page_title="CCSU Bulk Result Fetcher", page_icon="🎓", layout="wide")
st_autorefresh(interval=1500, key="ccsu_queue_refresh")
st.title("CCSU Bulk Result Fetcher")
st.caption("Load one workbook, start the queue once, and solve portal CAPTCHAs when prompted.")


def setup_logger(output_root: Path) -> None:
    output_root.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("ccsu_fetcher")
    logger.setLevel(logging.INFO)
    log_path = output_root / "ccsu_fetcher.log"
    for old_handler in list(logger.handlers):
        if getattr(old_handler, "baseFilename", None) != str(log_path.resolve()):
            logger.removeHandler(old_handler)
            old_handler.close()
    if not any(getattr(handler, "baseFilename", None) == str(log_path.resolve()) for handler in logger.handlers):
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)


with st.sidebar:
    st.header("Setup")
    output_path_text = st.text_input("Output folder", value=str(DEFAULT_OUTPUT_DIR))
    st.caption("Result files, queue state, reports, and the final ZIP are stored locally here.")
    template_path = Path(__file__).parent / "templates" / "ccsu_input_template.xlsx"
    if template_path.exists():
        st.download_button(
            "Download Excel input template",
            data=template_path.read_bytes(),
            file_name="ccsu_input_template.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            use_container_width=True,
        )
    st.markdown("**Portal dropdown options**")
    for label in OBSERVED_MARKSHEET_OPTIONS:
        st.write(f"• {label}")
    st.link_button("Open CCSU result portal", PORTAL_URL, use_container_width=True)

try:
    output_root = Path(output_path_text).expanduser().resolve()
    setup_logger(output_root)
    db_path = output_root / DATABASE_FILENAME
    db = st.session_state.get("ccsu_db")
    if db is None or db.path != db_path:
        db = QueueDatabase(db_path)
        st.session_state["ccsu_db"] = db
except Exception as exc:
    st.error(f"Cannot use the output folder: {exc}")
    st.stop()

uploaded_file = st.file_uploader(
    "Upload Excel workbook (.xlsx)",
    type=["xlsx"],
    help="The first worksheet must contain Enrollment_Number and Marksheet_Type columns.",
)

preview_records: list[InputRecord] | None = None
preview_error: str | None = None
source_digest: str | None = None
if uploaded_file is not None:
    file_bytes = uploaded_file.getvalue()
    source_digest = hashlib.sha256(file_bytes).hexdigest()
    cached_digest = st.session_state.get("preview_digest")
    if cached_digest != source_digest:
        st.session_state["preview_digest"] = source_digest
        st.session_state["preview_records"] = None
        st.session_state["preview_error"] = None
        try:
            st.session_state["preview_records"] = load_excel_data(file_bytes)
        except Exception as exc:
            st.session_state["preview_error"] = str(exc)
    preview_records = st.session_state.get("preview_records")
    preview_error = st.session_state.get("preview_error")

if preview_error:
    st.error(f"Workbook validation failed: {preview_error}")
elif preview_records:
    invalid_count = sum(bool(record.validation_error) for record in preview_records)
    valid_count = len(preview_records) - invalid_count
    st.success(f"Workbook checked: {len(preview_records):,} records; {valid_count:,} eligible; {invalid_count:,} invalid or duplicate.")
    if invalid_count:
        st.warning("Invalid rows are recorded in Validation_Errors.xlsx and will be skipped. Review the supported marksheet categories in the sidebar.")

worker: BatchWorker | None = st.session_state.get("ccsu_worker")
worker_alive = bool(worker and worker.is_alive)
if worker:
    for event in worker.drain_events():
        st.session_state["ccsu_last_event"] = event
        if event["type"] == "captcha":
            st.session_state["ccsu_captcha_event"] = event
        elif event["type"] in {
            "complete", "error", "portal_blocked", "network_pause", "record_retry", "stopped"
        }:
            st.session_state.pop("ccsu_captcha_event", None)
        if event.get("message"):
            logging.getLogger("ccsu_fetcher").info("%s: %s", event["type"], event["message"])

latest_batch = db.latest_batch()
active_batch_id = st.session_state.get("ccsu_batch_id")
if not active_batch_id and latest_batch:
    active_batch_id = latest_batch["id"]

with st.container(border=True):
    st.subheader("Batch control")
    fresh_run = st.checkbox(
        "Create a fresh batch if this workbook was processed before",
        value=False,
        help="Uncheck to resume an unfinished batch from the same workbook.",
    )
    button_label = "START / RESUME BATCH"
    if st.button(button_label, type="primary", disabled=worker_alive, use_container_width=True):
        try:
            if preview_error:
                st.error("Fix the workbook validation issue before starting.")
            elif preview_records and source_digest:
                batch_id = db.create_batch(
                    preview_records,
                    uploaded_file.name if uploaded_file else "workbook.xlsx",
                    source_digest,
                    output_root,
                    reuse_incomplete=not fresh_run,
                )
                batch = db.get_batch(batch_id)
                batch_dir = batch_directory(Path(batch["output_dir"]), batch_id)
                batch_dir.mkdir(parents=True, exist_ok=True)
                write_validation_error_report(preview_records, batch_dir)
                active_batch_id = batch_id
            elif latest_batch:
                active_batch_id = latest_batch["id"]
            else:
                st.error("Upload a valid Excel workbook first.")
                active_batch_id = None

            if active_batch_id:
                st.session_state["ccsu_batch_id"] = active_batch_id
                worker = BatchWorker(db, active_batch_id)
                st.session_state["ccsu_worker"] = worker
                worker.start()
        except Exception as exc:
            st.error(f"Could not start the batch: {exc}")

if worker_alive:
    if st.button("Stop after the current browser action", use_container_width=True):
        worker.stop()
        st.info("Stopping. The active record will remain resumable.")

if active_batch_id:
    batch = db.get_batch(active_batch_id)
    if batch:
        records = db.get_records(active_batch_id)
        counts = db.status_counts(active_batch_id)
        total = len(records)
        succeeded = counts.get("SUCCESS", 0)
        failed = counts.get("FAILED", 0)
        processing = counts.get("PROCESSING", 0)
        waiting = counts.get("WAITING_FOR_CAPTCHA", 0)
        pending = counts.get("PENDING", 0) + counts.get("RETRY_REQUIRED", 0)
        finished = succeeded + failed

        st.subheader(f"Current batch · {batch['source_name']}")
        st.progress(min(1.0, finished / total) if total else 0.0, text=f"{finished:,} / {total:,} records finished")
        columns = st.columns(6)
        columns[0].metric("Total", f"{total:,}")
        columns[1].metric("Succeeded", f"{succeeded:,}")
        columns[2].metric("Failed", f"{failed:,}")
        columns[3].metric("Pending", f"{pending:,}")
        columns[4].metric("Processing", f"{processing:,}")
        columns[5].metric("CAPTCHA", "Waiting" if waiting else "Not waiting")

        last_event = st.session_state.get("ccsu_last_event")
        if last_event and last_event.get("message"):
            event_type = last_event["type"]
            if event_type in {"error", "portal_blocked", "network_pause", "record_retry"}:
                st.warning(last_event["message"])
            elif event_type == "complete":
                st.success(last_event["message"])
            else:
                st.info(last_event["message"])

        captcha_event = st.session_state.get("ccsu_captcha_event")
        if captcha_event and worker and worker.is_alive:
            with st.container(border=True):
                st.subheader("Manual CAPTCHA verification")
                st.write(f"Enrollment: **{captcha_event.get('enrollment_number', '')}** · Attempt {captcha_event.get('attempt', 1)}")
                st.image(captcha_event["image"], caption="Type the characters shown by the CCSU portal.", width=220)
                with st.form(f"captcha_form_{captcha_event.get('record_id')}_{captcha_event.get('attempt')}"):
                    answer = st.text_input("CAPTCHA text", max_chars=30)
                    submitted = st.form_submit_button("Submit CAPTCHA and continue")
                if submitted:
                    if answer.strip():
                        worker.submit_captcha(answer)
                        st.session_state.pop("ccsu_captcha_event", None)
                        st.rerun()
                    else:
                        st.error("Enter the CAPTCHA text to continue.")
        elif waiting and not worker_alive:
            st.warning("The previous app session stopped while a CAPTCHA was open. Click Start / Resume to reload the queue and show a fresh CAPTCHA.")

        visible_rows = []
        for record in records:
            visible_rows.append(
                {
                    "Excel Row": record["excel_row"],
                    "Enrollment Number": record["enrollment_number"],
                    "Marksheet Type": record["marksheet_type"],
                    "Status": record["status"],
                    "Attempts": record["attempt_count"],
                    "Error": record["error_message"] or "",
                }
            )
        st.dataframe(pd.DataFrame(visible_rows), use_container_width=True, hide_index=True, height=320)

        batch_dir = batch_directory(Path(batch["output_dir"]), active_batch_id)
        validation_path = batch_dir / "Validation_Errors.xlsx"
        if validation_path.is_file():
            st.download_button(
                "Download validation error report",
                data=validation_path.read_bytes(),
                file_name="Validation_Errors.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

        zip_path = Path(batch["zip_path"]) if batch.get("zip_path") else None
        if zip_path and zip_path.is_file():
            st.download_button(
                "Download Final ZIP",
                data=zip_path.read_bytes(),
                file_name="CCSU_ALL_RESULTS.zip",
                mime="application/zip",
                type="primary",
                use_container_width=True,
            )

st.caption("The portal currently displays a CAPTCHA on the search form. The app never solves it automatically.")
#hello