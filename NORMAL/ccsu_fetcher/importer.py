from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import re
from typing import Any

from openpyxl import load_workbook

from .config import OBSERVED_MARKSHEET_OPTIONS


@dataclass(frozen=True)
class InputRecord:
    row_number: int
    enrollment_number: str
    marksheet_type: str
    option_value: str | None
    validation_error: str | None


def _normalise_label(value: str) -> str:
    return " ".join(value.strip().casefold().split())


def _build_option_lookup() -> dict[str, tuple[str, str]]:
    lookup: dict[str, tuple[str, str]] = {}
    for label, value in OBSERVED_MARKSHEET_OPTIONS.items():
        lookup[_normalise_label(label)] = (label, value)
    aliases = {
        "b.sc (ag) hons": "B.Sc. (AG) Hons",
        "bsc (ag) hons": "B.Sc. (AG) Hons",
        "nonnep": "NON-NEP",
        "pvt": "PRIVATE",
        "pvtback": "PRIVATE BACK",
        "bed": "B.Ed.",
        "b.ed": "B.Ed.",
    }
    for alias, label in aliases.items():
        lookup[_normalise_label(alias)] = (label, OBSERVED_MARKSHEET_OPTIONS[label])
    return lookup


MARKSHEET_LOOKUP = _build_option_lookup()


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def load_excel_data(file_bytes: bytes) -> list[InputRecord]:
    """Read the first worksheet while preserving text enrollment values.

    The workbook must have Enrollment_Number and Marksheet_Type columns in its
    first row. Text cells retain leading zeroes; numeric cells are converted
    without a trailing .0 (Excel cannot recover zeroes already lost in a
    numeric cell).
    """
    workbook = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
    try:
        worksheet = workbook.active
        rows = worksheet.iter_rows(values_only=True)
        try:
            raw_headers = next(rows)
        except StopIteration as exc:
            raise ValueError("The workbook is empty.") from exc

        headers = [_normalise_label(_cell_text(value)).replace(" ", "_") for value in raw_headers]
        enrollment_col = next((i for i, h in enumerate(headers) if h == "enrollment_number"), None)
        type_col = next((i for i, h in enumerate(headers) if h == "marksheet_type"), None)
        missing = []
        if enrollment_col is None:
            missing.append("Enrollment_Number")
        if type_col is None:
            missing.append("Marksheet_Type")
        if missing:
            raise ValueError("Missing required column(s): " + ", ".join(missing))

        raw_records: list[tuple[int, str, str, str | None, str | None]] = []
        seen: dict[str, int] = {}
        for excel_row, row in enumerate(rows, start=2):
            enrollment = _cell_text(row[enrollment_col] if enrollment_col < len(row) else None)
            entered_type = _cell_text(row[type_col] if type_col < len(row) else None)
            if not enrollment and not entered_type:
                continue

            issues: list[str] = []
            if not enrollment:
                issues.append("Enrollment_Number is required.")
            elif len(enrollment) > 80 or re.search(r"[\x00-\x1f\x7f]", enrollment):
                issues.append("Enrollment_Number must be at most 80 printable characters.")

            option = MARKSHEET_LOOKUP.get(_normalise_label(entered_type)) if entered_type else None
            canonical_type: str | None = None
            option_value: str | None = None
            if not entered_type:
                issues.append("Marksheet_Type is required.")
            elif option is None:
                supported = ", ".join(OBSERVED_MARKSHEET_OPTIONS)
                issues.append(f"Unsupported Marksheet_Type '{entered_type}'. Use one of: {supported}.")
            else:
                canonical_type, option_value = option

            enrollment_key = enrollment.casefold()
            if enrollment and enrollment_key in seen:
                issues.append(f"Duplicate Enrollment_Number; first seen on Excel row {seen[enrollment_key]}.")
            elif enrollment:
                seen[enrollment_key] = excel_row

            raw_records.append((excel_row, enrollment, canonical_type or entered_type, option_value, " ".join(issues) or None))

        if not raw_records:
            raise ValueError("No student records were found below the header row.")
        return [InputRecord(*record) for record in raw_records]
    finally:
        workbook.close()

