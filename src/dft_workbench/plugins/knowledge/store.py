"""Local data layout, single-writer lock, SQLite schema and generation publishing.

Published generations are immutable files. A rebuild writes a new generation and
only then atomically replaces ``active.json``; a database that a Windows reader
may still have open is never renamed or overwritten.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from ...core.security import is_within, resolve_output_path

SCHEMA_VERSION = "1.2"
MANIFEST_SCHEMA_VERSION = "1.0"
POINTER_SCHEMA_VERSION = "1.0"
CURRENT_STATE_SCHEMA_VERSION = "1.0"
LOCK_NAME = "writer.lock"

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE documents (
    document_id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    collection_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    language TEXT NOT NULL,
    access TEXT NOT NULL,
    redistribution TEXT NOT NULL,
    topics TEXT NOT NULL,
    parameters TEXT NOT NULL,
    base_url TEXT NOT NULL DEFAULT ''
);

CREATE TABLE revisions (
    revision_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(document_id),
    source_id TEXT NOT NULL,
    collection_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    raw_relative TEXT NOT NULL DEFAULT '',
    normalized_relative TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL,
    text_sha256 TEXT NOT NULL DEFAULT '',
    byte_size INTEGER NOT NULL,
    fetched_at TEXT NOT NULL,
    parser_name TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    pipeline_fingerprint TEXT NOT NULL DEFAULT '',
    chunker_version TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    language TEXT NOT NULL,
    doc_status TEXT NOT NULL,
    tombstone_reason TEXT NOT NULL DEFAULT '',
    is_current INTEGER NOT NULL DEFAULT 1,
    version_status TEXT NOT NULL,
    versions TEXT NOT NULL,
    version_evidence TEXT NOT NULL DEFAULT '',
    topics TEXT NOT NULL,
    source_type TEXT NOT NULL,
    http_status INTEGER,
    reviewed_at TEXT NOT NULL DEFAULT '',
    extraction_summary TEXT NOT NULL DEFAULT '{}',
    warnings TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE chunks (
    rowid INTEGER PRIMARY KEY,
    chunk_id TEXT NOT NULL UNIQUE,
    revision_id TEXT NOT NULL REFERENCES revisions(revision_id),
    document_id TEXT NOT NULL,
    collection_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    heading TEXT NOT NULL DEFAULT '',
    section_path TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    search_text TEXT NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    page INTEGER,
    char_count INTEGER NOT NULL,
    body_sha256 TEXT NOT NULL,
    extraction TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE chunk_parameters (
    chunk_id TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY (chunk_id, name)
);

CREATE VIRTUAL TABLE chunks_fts USING fts5(
    search_text,
    content='',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE INDEX idx_revisions_document ON revisions(document_id);
CREATE INDEX idx_chunks_revision ON chunks(revision_id);
CREATE INDEX idx_chunks_document ON chunks(document_id);
CREATE INDEX idx_chunk_parameters_name ON chunk_parameters(name);
"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True)
class GenerationInfo:
    generation_id: str
    path: Path
    published_at: str = ""
    index_revision: int = 0
    counts: dict | None = None


class DataRoot:
    """Paths under ``security.output_root/knowledge`` and the active pointer."""

    def __init__(self, output_root: Path) -> None:
        self.output_root = output_root
        self.root = output_root / "knowledge"
        self.raw_dir = self.root / "raw"
        self.normalized_dir = self.root / "normalized"
        self.generations_dir = self.root / "generations"
        self.jobs_dir = self.root / "jobs"
        self.reports_dir = self.root / "reports"
        self.staging_dir = self.root / "staging"
        self.locks_dir = self.root / "state"
        self.active_path = self.root / "active.json"
        self.tombstones_path = self.root / "state" / "tombstones.json"
        self.current_state_path = self.root / "state" / "current.json"

    def ensure(self) -> None:
        for directory in (
            self.root,
            self.raw_dir,
            self.normalized_dir,
            self.generations_dir,
            self.jobs_dir,
            self.reports_dir,
            self.staging_dir,
            self.locks_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.output_root).as_posix()
        except ValueError:
            raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Knowledge data path escapes the output root.") from None

    def data_path(self, *parts: str) -> str:
        """Output-root-relative path inside the knowledge data directory."""
        return "/".join((self.root.name, *parts))

    def resolve(self, relative: str, *, must_exist: bool = False) -> Path:
        if not relative:
            raise WorkbenchError(ErrorCode.PATH_INVALID, "A knowledge data path is required.")
        candidate = (self.output_root / relative).resolve()
        if not is_within(self.output_root, candidate):
            raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Knowledge data path escapes the output root.")
        if must_exist and not candidate.exists():
            raise WorkbenchError(ErrorCode.KNOWLEDGE_REVISION_UNAVAILABLE, "Knowledge data file is missing.")
        return candidate

    def write_new_file(self, relative: str, payload: bytes) -> Path:
        path = resolve_output_path(self.output_root, relative)
        with path.open("xb") as handle:
            handle.write(payload)
        return path

    def path_for_write(self, relative: str, *, overwrite: bool = True) -> Path:
        """Every knowledge write goes through the output-root guard."""
        return resolve_output_path(self.output_root, relative, overwrite=overwrite)

    def read_active(self) -> dict | None:
        if not self.active_path.is_file():
            return None
        try:
            payload = json.loads(self.active_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The active knowledge index pointer is unreadable."
            ) from None
        if not isinstance(payload, dict) or payload.get("schema_version") != POINTER_SCHEMA_VERSION:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The active knowledge pointer is invalid.")
        return payload

    def publish(self, payload: dict) -> None:
        temporary = self.active_path.with_name("active.json.tmp")
        self.active_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.active_path)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "Could not publish the index pointer.") from None

    def generation_path(self, generation_id: str) -> Path:
        if not generation_id or "/" in generation_id or "\\" in generation_id or ".." in generation_id:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "Invalid generation identifier.")
        return self.generations_dir / generation_id

    def list_generations(self) -> list[GenerationInfo]:
        items: list[GenerationInfo] = []
        if not self.generations_dir.is_dir():
            return items
        for directory in sorted(self.generations_dir.iterdir(), key=lambda item: item.name, reverse=True):
            database = directory / "knowledge.sqlite"
            if not database.is_file():
                continue
            info = {"published_at": "", "index_revision": 0, "counts": {}}
            manifest = directory / "build.json"
            if manifest.is_file():
                try:
                    loaded = json.loads(manifest.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        info.update(
                            {
                                "published_at": str(loaded.get("created_at", "")),
                                "index_revision": int(loaded.get("index_revision", 0) or 0),
                                "counts": loaded.get("counts", {}),
                            }
                        )
                except (OSError, ValueError, TypeError):
                    pass
            items.append(
                GenerationInfo(
                    generation_id=directory.name,
                    path=database,
                    published_at=str(info["published_at"]),
                    index_revision=int(info["index_revision"]),
                    counts=dict(info["counts"] or {}),
                )
            )
        return items

    @contextmanager
    def writer_lock(self) -> Iterator[Path]:
        """Exclusive maintenance lock, re-entrant only in the owning thread.

        A second **thread** of the same process is not treated as re-entrant: it
        must fail with ``KNOWLEDGE_INDEX_BUSY`` like any other writer. The lock is
        never stolen by age; a long-running maintenance job keeps it until it
        exits. Recovery is the explicit ``force_unlock`` call below.
        """
        owner = getattr(self, "_lock_owner", None)
        if owner == threading.get_ident() and getattr(self, "_lock_depth", 0):
            self._lock_depth += 1
            try:
                yield self.locks_dir / LOCK_NAME
            finally:
                self._lock_depth -= 1
            return
        self.ensure()
        path = self.locks_dir / LOCK_NAME
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_BUSY,
                "Another local maintenance writer holds the knowledge index lock.",
            ) from None
        except OSError:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_BUSY, "The knowledge index lock could not be created."
            ) from None
        try:
            os.write(
                descriptor,
                json.dumps(
                    {"pid": os.getpid(), "thread": threading.get_ident(), "created_at": utc_now()}
                ).encode("utf-8"),
            )
        except OSError:
            os.close(descriptor)
            path.unlink(missing_ok=True)
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_BUSY, "The knowledge index lock could not be written."
            ) from None
        else:
            os.close(descriptor)
        self._lock_owner = threading.get_ident()
        self._lock_depth = 1
        try:
            yield path
        finally:
            self._lock_depth = 0
            self._lock_owner = None
            path.unlink(missing_ok=True)

    def lock_info(self) -> dict | None:
        path = self.locks_dir / LOCK_NAME
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            age = datetime.now(UTC).timestamp() - path.stat().st_mtime
        except (OSError, json.JSONDecodeError):
            return {"readable": False}
        return {"readable": True, "age_seconds": int(age), **payload}

    def force_unlock(self, *, reason: str, older_than_seconds: int = 3600) -> dict:
        """Explicit local recovery for a lock left by a crashed maintenance run.

        This never runs automatically. It refuses young locks so an active job
        cannot be displaced by a routine call, and requires a written reason.
        """
        if not reason.strip():
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "An unlock reason is required.")
        if older_than_seconds < 60:
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID, "The unlock age threshold must be at least 60 seconds."
            )
        info = self.lock_info()
        if info is None:
            return {"released": False, "reason": "no lock present"}
        if not info.get("readable"):
            raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_BUSY, "The lock file is unreadable.")
        if int(info.get("age_seconds", 0)) < older_than_seconds:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_BUSY,
                "Refusing to break a lock younger than the configured threshold.",
            )
        path = self.locks_dir / LOCK_NAME
        path.unlink(missing_ok=True)
        return {"released": True, "reason": reason.strip()[:200], "previous": info}

    def read_tombstones(self) -> dict[str, str]:
        try:
            payload = json.loads(self.tombstones_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The tombstone state file is unreadable."
            ) from None
        if not isinstance(payload, dict) or any(
            not isinstance(document_id, str) or not document_id or not isinstance(reason, str)
            for document_id, reason in payload.items()
        ):
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The tombstone state file is invalid.")
        return dict(payload)

    def write_tombstones(self, tombstones: dict[str, str]) -> None:
        self._write_state_json(self.tombstones_path, tombstones, "Could not publish tombstone state.")

    def read_current_state(self) -> dict[str, dict[str, str]] | None:
        """Return the last successfully observed revision per document.

        A missing file identifies a pre-current-state corpus and lets rebuilds
        retain the legacy fetched_at ordering. A present but invalid file must
        fail closed instead of silently reverting to that legacy ordering.
        """
        try:
            payload = json.loads(self.current_state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The current revision state file is unreadable.") from None
        documents = payload.get("documents") if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != CURRENT_STATE_SCHEMA_VERSION
            or not isinstance(documents, dict)
        ):
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The current revision state file is invalid.")
        state: dict[str, dict[str, str]] = {}
        for document_id, record in documents.items():
            if (
                not isinstance(document_id, str)
                or not document_id
                or not isinstance(record, dict)
                or not isinstance(record.get("revision_id"), str)
                or not record["revision_id"]
                or not isinstance(record.get("observed_at"), str)
                or not record["observed_at"]
            ):
                raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The current revision state file is invalid.")
            state[document_id] = {
                "revision_id": record["revision_id"],
                "observed_at": record["observed_at"],
            }
        return state

    def write_current_state(self, state: dict[str, dict[str, str]]) -> None:
        self._write_state_json(
            self.current_state_path,
            {"schema_version": CURRENT_STATE_SCHEMA_VERSION, "documents": state},
            "Could not publish current revision state.",
        )

    def ensure_current_state(self) -> dict[str, dict[str, str]]:
        """Create a safe baseline from the active index before first new ingest.

        Rebuilds of legacy stores remain read-only and keep their historical
        fetched_at selection. The first ingest instead snapshots the active
        selection before it can create a new normalized manifest, preventing a
        later state-write failure from promoting an uncommitted revision.
        """
        state = self.read_current_state()
        if state is not None:
            return state
        baseline: dict[str, dict[str, str]] = {}
        active = self.read_active()
        if active:
            relative = str(active.get("db_relative_path", ""))
            path = self.resolve(relative, must_exist=True) if relative else None
            if path is None or not path.is_file():
                raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "The active knowledge index is missing.")
            connection = open_read_only(path)
            try:
                rows = connection.execute(
                    "SELECT document_id, revision_id, fetched_at FROM revisions WHERE is_current = 1"
                ).fetchall()
                for row in rows:
                    baseline[str(row[0])] = {
                        "revision_id": str(row[1]),
                        "observed_at": str(row[2]) or str(active.get("published_at", "")) or utc_now(),
                    }
                # Preserve legacy fetched_at ordering for any document whose
                # old index did not mark a current row explicitly.
                rows = connection.execute(
                    "SELECT document_id, revision_id, fetched_at FROM ("
                    "  SELECT document_id, revision_id, fetched_at, ROW_NUMBER() OVER ("
                    "    PARTITION BY document_id ORDER BY fetched_at DESC, revision_id DESC) AS position"
                    "  FROM revisions) WHERE position = 1"
                ).fetchall()
                for row in rows:
                    baseline.setdefault(
                        str(row[0]),
                        {
                            "revision_id": str(row[1]),
                            "observed_at": str(row[2]) or str(active.get("published_at", "")) or utc_now(),
                        },
                    )
            except sqlite3.DatabaseError:
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The active index cannot seed current revision state."
                ) from None
            finally:
                connection.close()
        self.write_current_state(baseline)
        return baseline

    def record_current_revision(self, document_id: str, revision_id: str) -> None:
        if not document_id or not revision_id:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "A current document revision is incomplete.")
        state = self.ensure_current_state()
        state[document_id] = {"revision_id": revision_id, "observed_at": utc_now()}
        self.write_current_state(state)

    def _write_state_json(self, path: Path, payload: dict, message: str) -> None:
        self.ensure()
        relative = path.relative_to(self.output_root).as_posix()
        guarded_path = self.path_for_write(relative)
        temporary = self.path_for_write(relative + ".tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, guarded_path)
        except OSError:
            temporary.unlink(missing_ok=True)
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, message) from None


def create_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA_SQL)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = FULL")


def set_meta(connection: sqlite3.Connection, values: dict[str, str | int]) -> None:
    connection.executemany(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        [(key, str(value)) for key, value in values.items()],
    )


def read_meta(connection: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = connection.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.DatabaseError:
        return {}
    return {str(key): str(value) for key, value in rows}


def open_read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "No knowledge index is available.")
    uri = f"file:{path.as_posix()}?mode=ro"
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=5.0)
    except sqlite3.Error:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "The knowledge index could not be opened.") from None
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    try:
        connection.execute("SELECT 1 FROM meta LIMIT 1")
    except sqlite3.DatabaseError:
        connection.close()
        raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The knowledge index is damaged.") from None
    return connection


def verify_generation(path: Path) -> dict:
    """Reopen a freshly built generation and check integrity and counts.

    A read-write connection is required because FTS5's ``integrity-check`` is an
    insert into the index; the file is not published to readers yet.
    """
    if not path.is_file():
        raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "The rebuilt knowledge index is missing.")
    try:
        connection = sqlite3.connect(path, timeout=5.0)
    except sqlite3.Error:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The rebuilt knowledge index could not be opened.") from None
    connection.row_factory = sqlite3.Row
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        meta = read_meta(connection)
        revisions = connection.execute("SELECT COUNT(*) FROM revisions").fetchone()[0]
        chunks = connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        documents = connection.execute("SELECT COUNT(DISTINCT document_id) FROM chunks").fetchone()[0]
        fts_rows = connection.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        try:
            connection.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('integrity-check')")
            fts_integrity = "ok"
        except sqlite3.DatabaseError:
            fts_integrity = "failed"
    except sqlite3.DatabaseError:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The rebuilt knowledge index is unreadable.") from None
    finally:
        connection.close()
    if integrity != "ok" or fts_integrity != "ok":
        raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The rebuilt knowledge index failed its integrity check.")
    if fts_rows != chunks:
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The full-text index does not cover every stored passage."
        )
    return {
        "integrity": integrity,
        "fts_integrity": fts_integrity,
        "revisions": revisions,
        "chunks": chunks,
        "documents": documents,
        "meta": meta,
    }
