"""SQLite store for proposed changes awaiting human approval.

The database is a local file (git-ignored). A conditional UPDATE makes claiming an
approval atomic, so a double-click cannot apply the same change twice.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .exceptions import TriageError
from .logging_setup import redact_secrets
from .models import (
    ApprovalStatus,
    ProposedChange,
    TriageOutcome,
    ToolTraceEntry,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    case_number TEXT,
    status TEXT NOT NULL,
    result_json TEXT NOT NULL,
    tool_trace_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    applied_at TEXT,
    salesforce_task_id TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_status_created
    ON approvals(status, created_at DESC);

CREATE TABLE IF NOT EXISTS seen_cases (
    case_id TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class ApprovalStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        if self._path.parent != Path("."):
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._schema_lock = threading.Lock()
        with self._schema_lock:
            self._initialise()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self._path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialise(self) -> None:
        with self._connect() as connection:
            connection.executescript(_SCHEMA)

    def create_pending(self, outcome: TriageOutcome) -> ProposedChange:
        now = _utcnow()
        change = ProposedChange(
            id=str(uuid.uuid4()),
            run_id=outcome.run_id,
            case_id=outcome.case.id,
            case_number=outcome.case.case_number,
            status=ApprovalStatus.pending,
            result=outcome.result,
            tool_trace=outcome.tool_trace,
            created_at=now,
            updated_at=now,
        )
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO approvals (
                    id, run_id, case_id, case_number, status, result_json,
                    tool_trace_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    change.id,
                    change.run_id,
                    change.case_id,
                    change.case_number,
                    change.status.value,
                    change.result.model_dump_json(),
                    json.dumps(
                        [entry.model_dump(mode="json") for entry in change.tool_trace]
                    ),
                    _iso(change.created_at),
                    _iso(change.updated_at),
                ),
            )
        return change

    def get(self, approval_id: str) -> ProposedChange | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM approvals WHERE id = ?", (approval_id,)
            ).fetchone()
        return self._row_to_change(row) if row is not None else None

    def list(
        self, status: ApprovalStatus | str | None = None, *, limit: int = 100
    ) -> list[ProposedChange]:
        safe_limit = max(1, min(int(limit), 200))
        with self._connect() as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM approvals ORDER BY created_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
            else:
                status_value = (
                    status.value if isinstance(status, ApprovalStatus) else str(status)
                )
                rows = connection.execute(
                    "SELECT * FROM approvals WHERE status = ? "
                    "ORDER BY created_at DESC LIMIT ?",
                    (status_value, safe_limit),
                ).fetchall()
        return [self._row_to_change(row) for row in rows]

    def claim_for_apply(self, approval_id: str) -> ProposedChange | None:
        """Atomically move pending -> applying. Returns None if already claimed."""
        now = _iso(_utcnow())
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE approvals SET status = ?, updated_at = ? "
                "WHERE id = ? AND status = ?",
                (
                    ApprovalStatus.applying.value,
                    now,
                    approval_id,
                    ApprovalStatus.pending.value,
                ),
            )
        if cursor.rowcount != 1:
            return None
        return self.get(approval_id)

    def mark_applied(self, approval_id: str, task_id: str) -> ProposedChange | None:
        now = _utcnow()
        with self._connect() as connection:
            connection.execute(
                "UPDATE approvals SET status = ?, applied_at = ?, updated_at = ?, "
                "salesforce_task_id = ?, error = NULL WHERE id = ?",
                (
                    ApprovalStatus.applied.value,
                    _iso(now),
                    _iso(now),
                    task_id,
                    approval_id,
                ),
            )
        return self.get(approval_id)

    def mark_failed(self, approval_id: str, error: str) -> ProposedChange | None:
        now = _utcnow()
        safe_error = redact_secrets(str(error))[:2000]
        with self._connect() as connection:
            connection.execute(
                "UPDATE approvals SET status = ?, updated_at = ?, error = ? "
                "WHERE id = ?",
                (
                    ApprovalStatus.failed.value,
                    _iso(now),
                    safe_error,
                    approval_id,
                ),
            )
        return self.get(approval_id)

    def mark_seen(self, case_id: str) -> bool:
        """Return True exactly once per case id (used by the poller)."""
        try:
            with self._connect() as connection:
                cursor = connection.execute(
                    "INSERT INTO seen_cases (case_id, seen_at) VALUES (?, ?)",
                    (case_id, _iso(_utcnow())),
                )
        except sqlite3.IntegrityError:
            return False
        return cursor.rowcount == 1

    def get_meta(self, key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
        return str(row["value"]) if row is not None else None

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    @staticmethod
    def _row_to_change(row: sqlite3.Row) -> ProposedChange:
        trace_data: Any = json.loads(row["tool_trace_json"])
        created_at = _parse_dt(row["created_at"])
        updated_at = _parse_dt(row["updated_at"])
        if created_at is None or updated_at is None:  # pragma: no cover - schema
            raise TriageError("Approval row has missing timestamps.")
        return ProposedChange(
            id=row["id"],
            run_id=row["run_id"],
            case_id=row["case_id"],
            case_number=row["case_number"],
            status=ApprovalStatus(row["status"]),
            result=json.loads(row["result_json"]),
            tool_trace=[ToolTraceEntry.model_validate(item) for item in trace_data],
            created_at=created_at,
            updated_at=updated_at,
            applied_at=_parse_dt(row["applied_at"]),
            salesforce_task_id=row["salesforce_task_id"],
            error=row["error"],
        )
