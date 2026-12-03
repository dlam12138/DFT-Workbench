"""Private, durable approval and submission ledger.

The ledger lives in ``Config.home`` and is deliberately separate from
``security.output_root``. SQLite is used for one atomic property: an approval
can be consumed exactly once even when two processes race or a submission is
retried. The ledger stores only run metadata and never script bytes, hosts, key
paths, or result file contents.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from ..core.errors import ErrorCode, WorkbenchError
from .config import ID_PATTERN, StrictModel
from .plans import RUN_ID_PATTERN, PlanResources

LEDGER_FILENAME = "compute_jobs.sqlite3"
_SHA_RE = r"^[0-9a-f]{64}$"

_JOB_STATES = {
    "approved",
    "submitting",
    "submitted",
    "queued",
    "running",
    "completed",
    "failed",
    "unknown",
}
_JOB_SELECT = """
    SELECT run_id, profile_id, state, receipt_json, slurm_state, exit_code,
           observed_at, result_json, last_error_code, updated_at
    FROM jobs WHERE run_id=?
"""


class ApprovalRecord(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str = Field(pattern=RUN_ID_PATTERN)
    profile_id: str = Field(pattern=ID_PATTERN)
    input_set_id: str = Field(pattern=ID_PATTERN)
    script_sha256: str = Field(pattern=_SHA_RE)
    plan_sha256: str = Field(pattern=_SHA_RE)
    config_digest: str = Field(pattern=_SHA_RE)
    resources: PlanResources
    approved_at: str = Field(min_length=20, max_length=40)


@dataclass(frozen=True)
class JobRecord:
    run_id: str
    profile_id: str
    state: str
    receipt: dict[str, Any] | None
    slurm_state: str | None
    exit_code: str | None
    observed_at: str | None
    result: dict[str, Any] | None
    last_error_code: str | None
    updated_at: str


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _dump_json(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _load_json(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except (ValueError, RecursionError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _job_from_row(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        run_id=row["run_id"],
        profile_id=row["profile_id"],
        state=row["state"],
        receipt=_load_json(row["receipt_json"]),
        slurm_state=row["slurm_state"],
        exit_code=row["exit_code"],
        observed_at=row["observed_at"],
        result=_load_json(row["result_json"]),
        last_error_code=row["last_error_code"],
        updated_at=row["updated_at"],
    )


class ComputeLedger:
    def __init__(self, home: Path, *, read_only: bool = False) -> None:
        self.home = home
        self.path = home / LEDGER_FILENAME
        self.read_only = read_only
        if read_only:
            # A read-only ledger never creates the home directory, initializes
            # or migrates the database, changes its journal mode, or chmods it.
            return
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create the home directory.") from None
        try:
            connection = self._connect()
            try:
                # New ledgers use SQLite's default rollback journal. Existing
                # WAL ledgers stay readable in read-only mode without being
                # rewritten or migrated.
                connection.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS approvals (
                        run_id TEXT PRIMARY KEY,
                        record_json TEXT NOT NULL,
                        consumed_at TEXT
                    );
                    CREATE TABLE IF NOT EXISTS jobs (
                        run_id TEXT PRIMARY KEY,
                        profile_id TEXT NOT NULL,
                        state TEXT NOT NULL,
                        receipt_json TEXT,
                        slurm_state TEXT,
                        exit_code TEXT,
                        observed_at TEXT,
                        result_json TEXT,
                        last_error_code TEXT,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
            finally:
                connection.close()
        except sqlite3.Error:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not initialize the compute ledger.") from None
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        if self.read_only:
            return self._connect_read_only()
        connection = sqlite3.connect(str(self.path), timeout=10.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def _connect_read_only(self) -> sqlite3.Connection:
        """Open every read with SQLite's normal read-only locking protocol.

        ``mode=ro`` never performs business writes, schema initialization, or
        journal-mode changes. SQLite may still create or use its own lock and
        coordination files; that is part of normal, change-aware access and is
        deliberately not bypassed with ``immutable``.
        """
        uri = self.path.resolve().as_uri() + "?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True, timeout=10.0, isolation_level=None)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA busy_timeout=10000")
            return connection
        except sqlite3.Error:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The local compute ledger is unreadable.") from None

    def get_approval(self, run_id: str) -> tuple[ApprovalRecord, bool] | None:
        if self.read_only and not self.path.is_file():
            return None
        try:
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT record_json, consumed_at FROM approvals WHERE run_id=?", (run_id,)
                ).fetchone()
            finally:
                connection.close()
        except sqlite3.Error:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The local compute ledger is unreadable.") from None
        if row is None:
            return None
        try:
            record = ApprovalRecord.model_validate_json(row["record_json"])
        except ValidationError:
            raise WorkbenchError(
                ErrorCode.COMPUTE_APPROVAL_REQUIRED, "The stored compute approval is invalid."
            ) from None
        return record, row["consumed_at"] is not None

    def get_job(self, run_id: str) -> JobRecord | None:
        if self.read_only and not self.path.is_file():
            return None
        try:
            connection = self._connect()
            try:
                row = connection.execute(_JOB_SELECT, (run_id,)).fetchone()
            finally:
                connection.close()
        except sqlite3.Error:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The local compute ledger is unreadable.") from None
        return None if row is None else _job_from_row(row)

    def record_approval(self, record: ApprovalRecord) -> bool:
        """Insert/replace an unconsumed approval; False means it is already used."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            approval = connection.execute(
                "SELECT consumed_at FROM approvals WHERE run_id=?", (record.run_id,)
            ).fetchone()
            if approval is not None and approval["consumed_at"] is not None:
                connection.execute("ROLLBACK")
                return False
            job = connection.execute("SELECT state FROM jobs WHERE run_id=?", (record.run_id,)).fetchone()
            if job is not None and job["state"] != "approved":
                connection.execute("ROLLBACK")
                return False
            record_json = _dump_json(record.model_dump(mode="json"))
            cursor = connection.execute(
                """
                INSERT INTO approvals (run_id, record_json) VALUES (?, ?)
                ON CONFLICT(run_id) DO UPDATE SET record_json=excluded.record_json
                WHERE approvals.consumed_at IS NULL
                """,
                (record.run_id, record_json),
            )
            if cursor.rowcount != 1:
                connection.execute("ROLLBACK")
                return False
            cursor = connection.execute(
                """
                INSERT INTO jobs (run_id, profile_id, state, updated_at) VALUES (?, ?, 'approved', ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    profile_id=excluded.profile_id,
                    state='approved',
                    updated_at=excluded.updated_at
                WHERE jobs.state='approved'
                """,
                (record.run_id, record.profile_id, record.approved_at),
            )
            if cursor.rowcount != 1:
                connection.execute("ROLLBACK")
                return False
            connection.execute("COMMIT")
            return True
        except sqlite3.Error:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not update the compute ledger.") from None
        finally:
            connection.close()

    def claim_submission(self, run_id: str, expected: ApprovalRecord) -> ApprovalRecord | None:
        """Consume only the exact approval the caller validated outside this transaction."""
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            approval = connection.execute(
                "SELECT record_json, consumed_at FROM approvals WHERE run_id=?", (run_id,)
            ).fetchone()
            if approval is None or approval["consumed_at"] is not None:
                connection.execute("ROLLBACK")
                return None
            job = connection.execute("SELECT state FROM jobs WHERE run_id=?", (run_id,)).fetchone()
            if job is not None and job["state"] != "approved":
                connection.execute("ROLLBACK")
                return None
            try:
                record = ApprovalRecord.model_validate_json(approval["record_json"])
            except ValidationError:
                connection.execute("ROLLBACK")
                return None
            if record != expected:
                connection.execute("ROLLBACK")
                raise WorkbenchError(
                    ErrorCode.COMPUTE_PLAN_CHANGED,
                    "The approved compute plan changed before submission; nothing was sent.",
                )
            now = utc_now()
            cursor = connection.execute(
                "UPDATE approvals SET consumed_at=? WHERE run_id=? AND consumed_at IS NULL", (now, run_id)
            )
            if cursor.rowcount != 1:
                connection.execute("ROLLBACK")
                return None
            connection.execute(
                """
                INSERT INTO jobs (
                    run_id, profile_id, state, receipt_json, slurm_state, exit_code,
                    observed_at, result_json, last_error_code, updated_at
                ) VALUES (?, ?, 'submitting', NULL, NULL, NULL, NULL, NULL, NULL, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    profile_id=excluded.profile_id,
                    state='submitting',
                    receipt_json=NULL,
                    slurm_state=NULL,
                    exit_code=NULL,
                    observed_at=NULL,
                    result_json=NULL,
                    last_error_code=NULL,
                    updated_at=excluded.updated_at
                """,
                (run_id, record.profile_id, now),
            )
            connection.execute("COMMIT")
            return record
        except sqlite3.Error:
            try:
                connection.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not update the compute ledger.") from None
        finally:
            connection.close()

    def mark_submitted(self, run_id: str, receipt: dict[str, Any], observed_at: str) -> JobRecord:
        return self._update_job(
            """
            UPDATE jobs SET state='submitted', receipt_json=?, slurm_state=NULL, exit_code=NULL,
                            observed_at=?, last_error_code=NULL, updated_at=?
            WHERE run_id=? AND state NOT IN ('completed', 'failed')
            """,
            (_dump_json(receipt), observed_at, observed_at, run_id),
            run_id,
        )

    def mark_unknown(self, run_id: str, code: str | None, observed_at: str) -> JobRecord:
        return self._update_job(
            """
            UPDATE jobs SET state='unknown', last_error_code=?, observed_at=?, updated_at=?
            WHERE run_id=? AND state NOT IN ('completed', 'failed')
            """,
            (None if code is None else str(code), observed_at, observed_at, run_id),
            run_id,
        )

    def update_status(
        self,
        run_id: str,
        state: str,
        slurm_state: str | None,
        exit_code: str | None,
        observed_at: str,
    ) -> JobRecord:
        if state not in _JOB_STATES:
            raise WorkbenchError(ErrorCode.INTERNAL_ERROR, "The scheduler state is invalid.")
        return self._update_job(
            """
            UPDATE jobs SET state=?, slurm_state=?, exit_code=?, observed_at=?,
                            last_error_code=NULL, updated_at=?
            WHERE run_id=? AND state NOT IN ('completed', 'failed')
            """,
            (state, slurm_state, exit_code, observed_at, observed_at, run_id),
            run_id,
        )

    def record_result(self, run_id: str, result: dict[str, Any], updated_at: str) -> JobRecord:
        return self._update_job(
            "UPDATE jobs SET result_json=?, updated_at=? WHERE run_id=?",
            (_dump_json(result), updated_at, run_id),
            run_id,
        )

    def _update_job(self, statement: str, parameters: tuple[Any, ...], run_id: str) -> JobRecord:
        """Apply one conditional update and return the committed row.

        ``BEGIN IMMEDIATE`` serializes with other ledger writers, so a terminal
        state that is already being committed is observed by the ``WHERE``
        clause rather than overwritten. Reading inside the same transaction
        makes the returned record match the database at commit time.
        """
        try:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(statement, parameters)
                row = connection.execute(_JOB_SELECT, (run_id,)).fetchone()
                if row is None:
                    connection.execute("ROLLBACK")
                    raise WorkbenchError(
                        ErrorCode.INTERNAL_ERROR, "The compute job record is missing."
                    )
                connection.execute("COMMIT")
            finally:
                connection.close()
        except sqlite3.Error:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not update the compute ledger.") from None
        return _job_from_row(row)
