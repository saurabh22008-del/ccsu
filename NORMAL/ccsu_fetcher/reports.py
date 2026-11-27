from __future__ import annotations

from pathlib import Path
import re
import zipfile

import pandas as pd

from .config import FINAL_ZIP_FILENAME, SUMMARY_FILENAME, VALIDATION_ERRORS_FILENAME
from .database import ACTIVE_STATUSES, QueueDatabase
from .importer import InputRecord


def batch_directory(output_root: Path, batch_id: str) -> Path:
    return Path(output_root) / f"batch_{batch_id[:8]}"


def write_validation_error_report(records: list[InputRecord], output_dir: Path) -> Path | None:
    invalid = [record for record in records if record.validation_error]
    if not invalid:
        return None
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / VALIDATION_ERRORS_FILENAME
    frame = pd.DataFrame(
        [
            {
                "Excel Row": record.row_number,
                "Enrollment Number": record.enrollment_number,
                "Marksheet Type": record.marksheet_type,
                "Error": record.validation_error,
            }
            for record in invalid
        ]
    )
    frame.to_excel(path, index=False, engine="openpyxl")
    return path


def _summary_rows(db: QueueDatabase, batch_id: str, output_root: Path) -> list[dict[str, str]]:
    rows = []
    for record in db.get_records(batch_id):
        folder = output_root / record["result_dir"] if record.get("result_dir") else None
        pdf_path = folder / "Result.pdf" if folder else None
        image_path = folder / "Result.png" if folder else None
        rows.append(
            {
                "Enrollment Number": record["enrollment_number"],
                "Course": record["marksheet_type"],
                "Status": record["status"],
                "PDF": str(pdf_path.relative_to(output_root)) if pdf_path and pdf_path.is_file() else "",
                "Image": str(image_path.relative_to(output_root)) if image_path and image_path.is_file() else "",
                "Error": record.get("error_message") or "",
            }
        )
    return rows


def generate_summary_report(db: QueueDatabase, batch_id: str) -> Path:
    batch = db.get_batch(batch_id)
    if not batch:
        raise ValueError("Batch not found.")
    output_root = Path(batch["output_dir"])
    destination = batch_directory(output_root, batch_id)
    destination.mkdir(parents=True, exist_ok=True)
    path = destination / SUMMARY_FILENAME
    pd.DataFrame(
        _summary_rows(db, batch_id, output_root),
        columns=["Enrollment Number", "Course", "Status", "PDF", "Image", "Error"],
    ).to_excel(path, index=False, engine="openpyxl")
    return path


def create_final_zip(db: QueueDatabase, batch_id: str) -> Path:
    batch = db.get_batch(batch_id)
    if not batch:
        raise ValueError("Batch not found.")
    counts = db.status_counts(batch_id)
    if any(counts.get(status, 0) for status in ACTIVE_STATUSES):
        raise RuntimeError("The batch still has pending or retryable records.")

    output_root = Path(batch["output_dir"])
    batch_dir = batch_directory(output_root, batch_id)
    batch_dir.mkdir(parents=True, exist_ok=True)
    summary_path = generate_summary_report(db, batch_id)
    zip_path = output_root / FINAL_ZIP_FILENAME
    temporary_path = zip_path.with_suffix(".zip.part")

    with zipfile.ZipFile(temporary_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for record in db.get_records(batch_id):
            if record["status"] != "SUCCESS" or not record.get("result_dir"):
                continue
            folder = output_root / record["result_dir"]
            if folder.exists():
                for file_path in folder.rglob("*"):
                    if file_path.is_file():
                        archive.write(file_path, file_path.relative_to(output_root))
        archive.write(summary_path, summary_path.relative_to(output_root))
        validation_errors = batch_dir / VALIDATION_ERRORS_FILENAME
        if validation_errors.is_file():
            archive.write(validation_errors, validation_errors.relative_to(output_root))

    temporary_path.replace(zip_path)
    db.set_zip_path(batch_id, zip_path)
    return zip_path


def safe_folder_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip()).strip("._-")
    return cleaned[:80] or "student"

