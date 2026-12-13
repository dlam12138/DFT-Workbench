"""Audit the active corpus on an isolated database copy and immutable revision files."""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from ...core.errors import ErrorCode, WorkbenchError
from ...core.security import resolve_within, sha256_file
from .build import PIPELINE_POLICY_VERSION, revision_id_for
from .chunking import make_chunk_id
from .mineru import MINERU_CHUNKER_MODE, MINERU_POLICY_VERSION
from .store import MANIFEST_SCHEMA_VERSION, SCHEMA_VERSION, DataRoot, open_read_only, utc_now, verify_generation
from .text import sha256_text

MAX_EXAMPLES = 100
FILE_ERRORS = (OSError, ValueError, TypeError, RecursionError, OverflowError, WorkbenchError)
REVISION = re.compile(r"rv_[0-9a-f]{24}")
CHUNK = re.compile(r"ck_[0-9a-f]{24}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def _object(pairs: list[tuple]) -> dict:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Duplicate JSON key.")
    return record


def _reject_constant(_: str):
    raise ValueError("Invalid number.")


def _record(raw: bytes | str) -> dict:
    value = json.loads(raw, object_pairs_hook=_object, parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ValueError("Expected an object.")
    return value


def _malformed() -> WorkbenchError:
    return WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The active knowledge generation could not be verified.")


def _file(data: DataRoot, relative: str, limit: int | None = None) -> Path:
    return resolve_within(data.output_root, relative, must_be_file=True, max_file_size_bytes=limit)


def _read(path: Path, limit: int) -> bytes:
    size = path.stat().st_size
    if size > limit:
        raise ValueError("File exceeds the configured size limit.")
    with path.open("rb") as stream:
        value = stream.read(size + 1)
    if len(value) != size:
        raise ValueError("The file size changed during verification.")
    return value


class _Audit:
    def __init__(self, data: DataRoot, limit: int) -> None:
        self.data = data
        self.limit = limit
        self.raw = 0
        self.normalized = 0
        self.legacy = 0
        self.checked = 0
        self.counts = {"raw": 0, "normalized": 0, "chunk_location": 0}
        self.issues: dict[str, list[dict]] = {key: [] for key in self.counts}

    def fail(self, group: str, revision_id: str, reason: str, chunk_id: str | None = None) -> None:
        self.counts[group] += 1
        if len(self.issues[group]) < MAX_EXAMPLES:
            item = {"revision_id": revision_id, "error": reason}
            if isinstance(chunk_id, str) and CHUNK.fullmatch(chunk_id):
                item["chunk_id"] = chunk_id
            self.issues[group].append(item)

    def raw_snapshot(self, row: sqlite3.Row, legacy: bool) -> None:
        rid = row["revision_id"]
        digest = row["content_sha256"]
        key = rid if legacy else digest[:16]
        prefix = self.data.data_path("raw", row["document_id"], key, "content")
        relative = row["raw_relative"]
        if not isinstance(relative, str) or not re.fullmatch(re.escape(prefix) + r"\.[a-z0-9]+", relative):
            self.fail("raw", rid, "invalid raw snapshot path")
            return
        try:
            source = _file(self.data, relative, self.limit)
            actual = sha256_file(source)
            self.raw += 1
            if actual != digest or source.stat().st_size != row["byte_size"]:
                self.fail("raw", rid, "raw hash or size mismatch")
        except FILE_ERRORS:
            self.fail("raw", rid, "raw snapshot missing or unreadable")

    def revision(self, db: sqlite3.Connection, row: sqlite3.Row) -> None:
        rid, doc = row["revision_id"], row["document_id"]
        if not isinstance(rid, str) or not REVISION.fullmatch(rid):
            raise _malformed()
        if not isinstance(doc, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", doc):
            raise _malformed()
        digest, text_hash = row["content_sha256"], row["text_sha256"]
        if not all(isinstance(key, str) and DIGEST.fullmatch(key) for key in (digest, text_hash)):
            raise _malformed()
        # Before policy 3 snapshots were stored under the revision id. They
        # cannot be checked by recomputing today's revision-id formula.
        legacy = str(row["raw_relative"]).startswith(self.data.data_path("raw", doc, rid) + "/")
        self.raw_snapshot(row, legacy)
        prefix = self.data.data_path("normalized", doc, rid)
        if row["normalized_relative"] != prefix:
            self.fail("normalized", rid, "invalid normalized revision path")
            return
        try:
            manifest = _record(_read(_file(self.data, prefix + "/manifest.json"), self.limit))
            text = _read(_file(self.data, prefix + "/document.txt"), self.limit).decode("utf-8")
            chunks = _file(self.data, prefix + "/chunks.jsonl", self.limit)
        except FILE_ERRORS:
            self.fail("normalized", rid, "normalized revision missing or unreadable")
            return
        self.normalized += 1
        if legacy:
            self.legacy += 1
        if sha256_text(text) != text_hash:
            self.fail("normalized", rid, "normalized text hash mismatch")
        try:
            count = self.passages(db, row, chunks, text)
            if not _manifest_matches(row, manifest, len(text), count, legacy):
                self.fail("normalized", rid, "manifest or revision identity mismatch")
        except FILE_ERRORS:
            self.fail("normalized", rid, "invalid manifest or passage file")

    def passages(self, db: sqlite3.Connection, row: sqlite3.Row, chunks: Path, text: str) -> int:
        rid = row["revision_id"]
        rows = db.execute("SELECT * FROM chunks WHERE revision_id = ? ORDER BY ordinal, rowid", (rid,))
        count = 0
        with chunks.open("rb") as handle:
            for ordinal, (stored, line) in enumerate(zip_longest(rows, handle)):
                if stored is None or line is None:
                    self.fail("chunk_location", rid, "passage count mismatch")
                    break
                count += 1
                self.checked += 1
                try:
                    valid = _passage_matches(stored, _record(line), row, ordinal, text)
                except FILE_ERRORS:
                    valid = False
                if not valid:
                    self.fail("chunk_location", rid, "passage identity, text or location mismatch", stored["chunk_id"])
        return count


def _manifest_matches(row: sqlite3.Row, manifest: dict, characters: int, count: int, legacy: bool) -> bool:
    # Index columns containing live catalog overlays (title, topics, URLs,
    # applicability, etc.) must not be compared with historical citations.
    keys = ("document_id", "revision_id", "content_sha256", "raw_relative", "byte_size", "fetched_at")
    if not all(type(manifest.get(key)) is type(row[key]) and manifest.get(key) == row[key] for key in keys):
        return False
    counts, pipeline = manifest.get("counts"), manifest.get("pipeline", {})
    if not isinstance(counts, dict) or not isinstance(pipeline, dict):
        return False
    if not all(isinstance(manifest.get(k), dict) for k in ("parser", "chunker", "tokenizer")):
        return False
    if not (
        manifest.get("schema_version") == MANIFEST_SCHEMA_VERSION
        and manifest.get("document_text_sha256") == row["text_sha256"]
        and type(counts.get("chunks")) is int
        and counts["chunks"] == count > 0
        and type(counts.get("characters")) is int
        and counts["characters"] == characters
        and manifest["parser"].get("name") == row["parser_name"]
        and manifest["parser"].get("version") == row["parser_version"]
        and manifest["chunker"].get("version") == row["chunker_version"]
        and manifest["tokenizer"].get("version") == row["strategy_version"]
        and manifest.get("extraction", {}) == _record(row["extraction_summary"])
        and pipeline.get("fingerprint", "") == row["pipeline_fingerprint"]
    ):
        return False
    if legacy:
        return pipeline.get("policy") == "2.0.0" or (not pipeline and not row["pipeline_fingerprint"])
    mineru = row["parser_name"] == "mineru"
    if mineru:
        settings = pipeline.get("mineru")
        if (
            not isinstance(settings, dict)
            or settings.get("chunker") != MINERU_CHUNKER_MODE
            or settings.get("page_boundaries") is not True
        ):
            return False
    return (
        pipeline.get("policy") == (MINERU_POLICY_VERSION if mineru else PIPELINE_POLICY_VERSION)
        and bool(row["pipeline_fingerprint"])
        and row["revision_id"]
        == revision_id_for(row["document_id"], row["content_sha256"], row["pipeline_fingerprint"], row["text_sha256"])
    )


def _passage_matches(stored: sqlite3.Row, record: dict, revision: sqlite3.Row, ordinal: int, text: str) -> bool:
    for key in ("chunk_id", "ordinal", "heading", "section_path", "char_start", "char_end", "char_count", "page"):
        if key not in record or type(record[key]) is not type(stored[key]) or record[key] != stored[key]:
            return False
    start, end, body = stored["char_start"], stored["char_end"], stored["body"]
    return (
        stored["document_id"] == revision["document_id"]
        and stored["collection_id"] == revision["collection_id"]
        and type(start) is type(end) is int
        and 0 <= start < end <= len(text)
        and stored["ordinal"] == ordinal
        and stored["char_count"] == end - start
        and (stored["page"] is None or (type(stored["page"]) is int and stored["page"] >= 1))
        and record.get("text") == body == text[start:end]
        and record.get("sha256") == stored["body_sha256"] == sha256_text(body)
        and stored["chunk_id"] == make_chunk_id(revision["revision_id"], ordinal, body)
        and record.get("extraction", {}) == _record(stored["extraction"])
    )


def _verify_copy(data: DataRoot, active: dict, limit: int) -> dict:
    generation, revision = active.get("generation_id"), active.get("index_revision")
    if not isinstance(generation, str) or not re.fullmatch(r"gen_[0-9]{8}T[0-9]{6}_[0-9a-f]{6}", generation):
        raise _malformed()
    relative = data.data_path("generations", generation, "knowledge.sqlite")
    if active.get("db_relative_path") != relative or type(revision) is not int or revision < 1:
        raise _malformed()
    published = _file(data, relative)
    staging = resolve_within(data.output_root, data.data_path("staging"), must_be_dir=True)
    audit = _Audit(data, limit)
    # FTS5's integrity-check is an INSERT. Give it a consistent backup, never
    # a writable connection to the published database. Close all handles before
    # deleting the private scratch directory on Windows.
    with TemporaryDirectory(dir=staging, prefix="verify-") as temp:
        scratch = Path(temp) / "snapshot.sqlite"
        with closing(open_read_only(published)) as source, closing(sqlite3.connect(scratch)) as snapshot:
            source.backup(snapshot)
        info = verify_generation(scratch)
        meta = info["meta"]
        counts = {k: info[k] for k in ("documents", "revisions", "chunks")}
        if (
            meta.get("schema_version") != SCHEMA_VERSION
            or meta.get("generation_id") != generation
            or meta.get("index_revision") != str(revision)
            or active.get("counts") != counts
            or meta.get("catalog_fingerprint") != active.get("catalog_fingerprint")
        ):
            raise _malformed()
        with closing(open_read_only(scratch)) as db:
            # COUNT(*) alone cannot detect a lost FTS row replaced by a different rowid.
            if (
                db.execute("PRAGMA foreign_key_check").fetchone()
                or db.execute("SELECT rowid FROM chunks EXCEPT SELECT rowid FROM chunks_fts LIMIT 1").fetchone()
            ):
                raise _malformed()
            for row in db.execute("SELECT * FROM revisions ORDER BY document_id, revision_id"):
                audit.revision(db, row)
    if data.read_active() != active:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_BUSY, "The active knowledge index changed during verification.")
    return {
        "generation_id": generation,
        "index_revision": revision,
        "db_relative_path": relative,
        "integrity": info["integrity"],
        "fts_integrity": info["fts_integrity"],
        "counts": counts,
        "raw_snapshots_checked": audit.raw,
        "normalized_revisions_checked": audit.normalized,
        "legacy_revisions": audit.legacy,
        "chunk_locations_checked": audit.checked,
        "chunk_locations_sampled": audit.checked,
        "failure_counts": audit.counts,
        "failure_limit_per_group": MAX_EXAMPLES,
        **{f"{group}_failures": issues for group, issues in audit.issues.items()},
        "ok": not any(audit.counts.values())
        and audit.checked == counts["chunks"]
        and audit.normalized == audit.raw == counts["revisions"],
        "verified_at": utc_now(),
    }


def verify_archive(data: DataRoot, active: dict, limit: int) -> dict:
    try:
        return _verify_copy(data, active, limit)
    except WorkbenchError as exc:
        if exc.code in {
            ErrorCode.KNOWLEDGE_INDEX_BUSY,
            ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE,
            ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
        }:
            raise
        raise _malformed() from None
    except (OSError, sqlite3.Error, ValueError, IndexError, KeyError, TypeError, RecursionError, OverflowError):
        raise _malformed() from None
