from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from typing import Any
import uuid

from .importer import InputRecord

ACTIVE_STATUSES = {"PENDING", "PROCESSING", "WAITING_FOR_CAPTCHA", "RETRY_REQUIRED"}
TERMINAL_STATUSES = {"SUCCESS", "FAILED"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class QueueDatabase:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialise()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        return connection

    def _initialise(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    id TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    source_digest TEXT NOT NULL,
                    output_dir TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    zip_path TEXT
                );
                CREATE TABLE IF NOT EXISTS records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL,
                    excel_row INTEGER NOT NULL,
                    enrollment_number TEXT NOT NULL,
                    marksheet_type TEXT NOT NULL,
                    option_value TEXT,
                    status TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    result_dir TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(batch_id, position)
                );
                CREATE INDEX IF NOT EXISTS idx_records_batch_status_position
                    ON records(batch_id, status, position);
                CREATE INDEX IF NOT EXISTS idx_batches_created_at
                    ON batches(created_at DESC);
                """
            )

    def create_batch(
        self,
        records: list[InputRecord],
        source_name: str,
        source_digest: str,
        output_dir: Path,
        reuse_incomplete: bool = True,
    ) -> str:
        with self._connect() as connection:
            if reuse_incomplete:
                existing = connection.execute(
                    "SELECT id FROM batches WHERE source_digest = ? ORDER BY created_at DESC LIMIT 1",
                    (source_digest,),
                ).fetchone()
                if existing:
                    states = connection.execute(
                        "SELECT status, COUNT(*) AS total FROM records WHERE batch_id = ? GROUP BY status",
                        (existing["id"],),
                    ).fetchall()
                    if any(row["status"] in ACTIVE_STATUSES for row in states):
                        return str(existing["id"])

            batch_id = str(uuid.uuid4())
            created = utc_now()
            connection.execute(
                "INSERT INTO batches(id, source_name, source_digest, output_dir, created_at) VALUES (?, ?, ?, ?, ?)",
                (batch_id, source_name, source_digest, str(Path(output_dir).resolve()), created),
            )
            for position, record in enumerate(records, start=1):
                status = "FAILED" if record.validation_error else "PENDING"
                connection.execute(
                    """INSERT INTO records(
                        batch_id, position, excel_row, enrollment_number, marksheet_type,
                        option_value, status, error_message, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        batch_id,
                        position,
                        record.row_number,
                        record.enrollment_number,
                        record.marksheet_type,
                        record.option_value,
                        status,
                        record.validation_error,
                        created,
                        created,
                    ),
                )
            return batch_id

    def latest_batch(self) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM batches ORDER BY created_at DESC LIMIT 1").fetchone()
            return dict(row) if row else None

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone()
            return dict(row) if row else None

    def get_records(self, batch_id: str) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM records WHERE batch_id = ? ORDER BY position", (batch_id,)
            ).fetchall()
            return [dict(row) for row in rows]

    def status_counts(self, batch_id: str) -> dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT status, COUNT(*) AS total FROM records WHERE batch_id = ? GROUP BY status",
                (batch_id,),
            ).fetchall()
        return {str(row["status"]): int(row["total"]) for row in rows}

    def reset_interrupted(self, batch_id: str) -> None:
        now = utc_now()
        with self._connect() as connection:
            connection.execute(
                """UPDATE records SET status = 'RETRY_REQUIRED',
                       error_message = COALESCE(error_message, 'Application stopped while this record was active; resume to retry.'),
                       updated_at = ?
                   WHERE batch_id = ? AND status IN ('PROCESSING', 'WAITING_FOR_CAPTCHA')""",
                (now, batch_id),
            )

    def next_record(self, batch_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT * FROM records
                   WHERE batch_id = ? AND status IN ('PENDING', 'RETRY_REQUIRED')
                   ORDER BY position LIMIT 1""",
                (batch_id,),
            ).fetchone()
            return dict(row) if row else None

    def update_record(
        self,
        record_id: int,
        status: str,
        *,
        error_message: str | None = None,
        result_dir: str | None = None,
        increment_attempt: bool = False,
    ) -> None:
        fields = ["status = ?", "updated_at = ?"]
        values: list[Any] = [status, utc_now()]
        fields.append("error_message = ?")
        values.append(error_message)
        if result_dir is not None:
            fields.append("result_dir = ?")
            values.append(result_dir)
        if increment_attempt:
            fields.append("attempt_count = attempt_count + 1")
        values.append(record_id)
        with self._connect() as connection:
            connection.execute(f"UPDATE records SET {', '.join(fields)} WHERE id = ?", values)

    def set_zip_path(self, batch_id: str, path: Path) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE batches SET zip_path = ? WHERE id = ?", (str(path.resolve()), batch_id)
            )

