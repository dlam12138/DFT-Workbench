"""Ingest, normalization, immutable revisions and generation builds."""

from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.security import sha256_file
from .catalog import Catalog, DocumentEntry
from .chunking import CHUNKER_VERSION, chunk_blocks
from .mineru import (
    MINERU_CHUNKER_MODE,
    MINERU_POLICY_VERSION,
    OCR_RENDER_DPI,
    mineru_policy_fingerprint,
    parse_pdf_mineru,
)
from .parsers import (
    PARSER_VERSION,
    ParsedDocument,
    parse_docx,
    parse_html,
    parse_markdown,
    parse_pdf,
    parse_text,
)
from .store import (
    MANIFEST_SCHEMA_VERSION,
    POINTER_SCHEMA_VERSION,
    SCHEMA_VERSION,
    DataRoot,
    create_schema,
    set_meta,
    utc_now,
    verify_generation,
)
from .text import STRATEGY_VERSION, sha256_bytes, sha256_text, tokenize

HTML_SUFFIXES = {".html", ".htm", ".xhtml"}
MARKDOWN_SUFFIXES = {".md", ".markdown"}
TEXT_SUFFIXES = {".txt", ".text", ".rst", ".log"}
DOCX_SUFFIXES = {".docx"}
PDF_SUFFIXES = {".pdf"}


@dataclass
class IngestResult:
    document_id: str
    status: str
    revision_id: str = ""
    chunks: int = 0
    characters: int = 0
    http_status: int | None = None
    bytes: int = 0
    error_code: str = ""
    error: str = ""
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_id": self.document_id,
            "status": self.status,
            "revision_id": self.revision_id,
            "chunks": self.chunks,
            "characters": self.characters,
            "http_status": self.http_status,
            "bytes": self.bytes,
            "error_code": self.error_code or None,
            "error": self.error or None,
            "warnings": list(self.warnings),
        }


PIPELINE_POLICY_VERSION = "3.0.0"


def _legacy_ocr_identity(options: dict[str, Any]) -> dict[str, Any]:
    """Resolve the legacy RapidOCR identity only for the legacy policy.

    MinerU PDFs never read this value. Every other document must keep the same
    policy fingerprint and manifest it had under the native backend, so the
    identity is fetched from the service provider exactly once and shared.
    """
    identity = options.get("_ocr_identity")
    if isinstance(identity, dict):
        return identity
    provider = options.get("_ocr_identity_provider")
    if callable(provider):
        identity = provider()
        if isinstance(identity, dict):
            options["_ocr_identity"] = identity
            return identity
    return {}


def policy_fingerprint(options: dict[str, Any]) -> str:
    """Identity of the extraction policy (everything that can change the text).

    The final revision id also includes the normalized text hash. This policy
    hash covers every bounded option that changes page range, rendered pixels or
    text length, plus the *verified* OCR engine/model identity. A changed page
    limit, character cap, DPI or model therefore cannot reuse an old revision.
    """
    identity = _legacy_ocr_identity(options)
    payload = {
        "policy": PIPELINE_POLICY_VERSION,
        "parser": PARSER_VERSION,
        "chunker": CHUNKER_VERSION,
        "tokenizer": STRATEGY_VERSION,
        "pdf_max_pages": int(options.get("pdf_max_pages", 400)),
        "ocr_enabled": bool(options.get("ocr_enabled", False)),
        "ocr_engine": str(options.get("ocr_engine", "rapidocr")),
        "ocr_dpi": int(options.get("ocr_dpi", 200)),
        "ocr_min_native_chars": int(options.get("ocr_min_native_chars", 40)),
        "ocr_max_pages": int(options.get("ocr_max_pages", 12)),
        "ocr_max_chars_per_page": int(options.get("ocr_max_chars_per_page", 8000)),
        "ocr_max_render_pixels": int(options.get("ocr_max_render_pixels", 40_000_000)),
        "ocr_identity_status": str(identity.get("status", "disabled")),
        "ocr_identity_sha": str(identity.get("sha", "disabled")),
    }
    return sha256_text(json.dumps(payload, sort_keys=True))[:16]


def pdf_backend(options: dict[str, Any]) -> str:
    value = str(options.get("pdf_backend", "native") or "native").strip().lower()
    if value not in {"native", "mineru"}:
        raise WorkbenchError(
            ErrorCode.CONFIG_INVALID,
            "plugins.knowledge.pdf_backend must be 'native' or 'mineru'.",
        )
    return value


def _is_pdf_input(entry: DocumentEntry, content_type: str) -> bool:
    suffix = Path(entry.local_path or entry.url).suffix.lower()
    media = content_type.split(";", 1)[0].strip().lower()
    return media == "application/pdf" or suffix in PDF_SUFFIXES


def _mineru_identity(options: dict[str, Any]) -> dict[str, Any]:
    identity = options.get("_mineru_identity")
    if isinstance(identity, dict):
        return identity
    provider = options.get("_mineru_identity_provider")
    if callable(provider):
        identity = provider()
        if isinstance(identity, dict):
            options["_mineru_identity"] = identity
            return identity
    return {
        "status": "unavailable",
        "sha": "unavailable",
        "model_status": "disabled",
        "ocr_effective": False,
        "error": "MinerU identity is not configured",
        "actual": {},
        "expected": {},
    }


def revision_id_for(document_id: str, content_sha256: str, policy_id: str, text_sha256: str) -> str:
    return "rv_" + sha256_bytes(
        f"{document_id}\n{content_sha256}\n{policy_id}\n{text_sha256}".encode()
    )[:24]


def _extraction_manifest(parsed: ParsedDocument) -> dict[str, Any]:
    pages = list(parsed.pages or [])
    methods: dict[str, int] = {}
    for page in pages:
        method = str(page.get("method", "none"))
        methods[method] = methods.get(method, 0) + 1
    ocr_pages = [page for page in pages if page.get("method") in {"ocr", "native+ocr"}]
    confidences = [
        float(page["confidence"])
        for page in ocr_pages
        if isinstance(page.get("confidence"), (int, float))
    ]
    try:
        models = json.loads(str(parsed.metadata.get("ocr_models", "[]")))
    except ValueError:
        models = []
    extraction = {
        "backend": str(parsed.metadata.get("pdf_backend", "")),
        "summary": {
            "pages": len(pages),
            "methods": methods,
            "ocr_pages": len(ocr_pages),
            "indexed_pages": sum(1 for page in pages if page.get("method") != "none"),
            "min_confidence": round(min(confidences), 3) if confidences else None,
        },
        "ocr": {
            "engine": str(parsed.metadata.get("ocr_engine", "")),
            "engine_version": str(parsed.metadata.get("ocr_engine_version", "")),
            "models": models,
        },
        "pages": pages,
    }
    mineru_metadata = parsed.metadata.get("mineru")
    if mineru_metadata:
        try:
            extraction["mineru"] = json.loads(str(mineru_metadata))
        except ValueError:
            pass
    return extraction


class Builder:
    """Catalog-driven ingestion plus reproducible generation builds."""

    def __init__(
        self,
        *,
        data: DataRoot,
        catalog: Catalog,
        vocabulary,
        resolver: Callable[[str, str], Path] | None = None,
    ) -> None:
        self.data = data
        self.catalog = catalog
        self.vocabulary = vocabulary
        self._resolver = resolver

    # -- ingest ----------------------------------------------------------
    def ingest(
        self,
        entry: DocumentEntry,
        *,
        options: dict[str, Any],
        default_workspace: str,
        force: bool = False,
    ) -> IngestResult:
        result = IngestResult(document_id=entry.document_id, status="skipped")
        if entry.ingest != "fetch":
            result.status = "link_only"
            return result
        try:
            # If this is a legacy store, seed from its active index before a
            # new normalized manifest can exist. A failed observation-state
            # write must not let a later legacy sort promote this revision.
            self.data.ensure_current_state()
            if entry.local_path:
                payload, http_status, final_url, content_type = self._read_local(entry, options, default_workspace)
            else:
                payload, http_status, final_url, content_type = self._read_http(entry, options)
        except WorkbenchError as exc:
            result.status = "failed"
            result.error_code = exc.code
            result.error = exc.message
            return result

        result.http_status = http_status
        result.bytes = len(payload)
        digest = sha256_bytes(payload)
        backend = pdf_backend(options)
        mineru_pdf = backend == "mineru" and _is_pdf_input(entry, content_type)
        if mineru_pdf:
            policy_id = mineru_policy_fingerprint(options, _mineru_identity(options))
        else:
            policy_id = policy_fingerprint(options)
        render_key = f"{digest[:12]}-{policy_id}"

        try:
            parsed = self._parse(
                entry,
                payload,
                content_type,
                final_url,
                options,
                render_key=render_key,
                content_sha256=digest,
            )
        except WorkbenchError as exc:
            result.status = "failed"
            result.error_code = exc.code
            result.error = exc.message
            return result
        if not parsed.blocks:
            result.status = "failed"
            result.error_code = ErrorCode.KNOWLEDGE_PARSE_FAILED
            result.error = "No readable text was extracted."
            return result

        page_boundaries = str(parsed.metadata.get("pdf_backend", "")) == "mineru"
        document_text, chunks = chunk_blocks(parsed.blocks, page_boundaries=page_boundaries)
        if not chunks:
            result.status = "failed"
            result.error_code = ErrorCode.KNOWLEDGE_PARSE_FAILED
            result.error = "No indexable passages were produced."
            return result

        text_sha256 = sha256_text(document_text)
        revision_id = revision_id_for(entry.document_id, digest, policy_id, text_sha256)
        result.revision_id = revision_id
        manifest_relative = self.data.data_path("normalized", entry.document_id, revision_id, "manifest.json")
        existing = self.data.output_root / manifest_relative
        if existing.is_file():
            # Published normalized revisions are immutable. ``force`` may re-read
            # the source, but it must never rewrite text behind an existing id.
            try:
                manifest = json.loads(existing.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                    "An existing normalized revision manifest is unreadable; refusing to overwrite it.",
                ) from None
            if (
                str(manifest.get("content_sha256", "")) != digest
                or str(manifest.get("document_text_sha256", "")) != text_sha256
            ):
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                    "A revision id collision would change published text; refusing to overwrite the revision.",
                )
            self.data.record_current_revision(entry.document_id, revision_id)
            result.status = "unchanged"
            result.chunks = int(manifest.get("counts", {}).get("chunks", 0) or 0)
            result.characters = int(manifest.get("counts", {}).get("characters", 0) or 0)
            return result

        warnings = list(parsed.warnings)
        mentions = parsed.version_mentions()
        version_status = entry.version_status
        versions = list(entry.versions)
        evidence = entry.version_evidence
        if version_status == "unknown" and mentions and not evidence:
            evidence = (
                "Page text mentions VASP "
                + ", ".join(mentions)
                + " but the page does not state that it applies to a specific version."
            )

        raw_extension = self._raw_extension(content_type, entry.local_path or entry.url)
        raw_relative = self.data.data_path("raw", entry.document_id, digest[:16], f"content{raw_extension}")
        raw_path = self.data.output_root / raw_relative
        if raw_path.is_file():
            if sha256_file(raw_path) != digest:
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                    "A raw snapshot for this content exists with a different hash; refusing to overwrite it.",
                )
        else:
            raw_path = self.data.path_for_write(raw_relative, overwrite=False)
            raw_path.write_bytes(payload)

        normalized_relative = self.data.data_path("normalized", entry.document_id, revision_id)
        normalized_dir = self.data.output_root / normalized_relative
        if normalized_dir.exists() and not (normalized_dir / "manifest.json").is_file():
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                "An incomplete normalized revision directory exists; refusing to mix it with new output.",
            )
        text_path = self.data.path_for_write(normalized_relative + "/document.txt", overwrite=False)
        text_path.write_text(document_text, encoding="utf-8", newline="\n")
        chunks_path = self.data.path_for_write(normalized_relative + "/chunks.jsonl", overwrite=False)
        with chunks_path.open("x", encoding="utf-8", newline="\n") as handle:
            for chunk in chunks:
                handle.write(json.dumps(chunk.as_record(revision_id), ensure_ascii=False) + "\n")

        now = datetime.now(UTC).isoformat()
        extraction = _extraction_manifest(parsed)
        legacy_identity = {} if page_boundaries else _legacy_ocr_identity(options)
        pipeline = {
            "policy": PIPELINE_POLICY_VERSION,
            "fingerprint": policy_id,
            "parser": PARSER_VERSION,
            "chunker": CHUNKER_VERSION,
            "tokenizer": STRATEGY_VERSION,
            "pdf_max_pages": int(options.get("pdf_max_pages", 400)),
            "ocr_enabled": bool(options.get("ocr_enabled", False)),
            "ocr_engine": str(options.get("ocr_engine", "rapidocr")),
            "ocr_dpi": OCR_RENDER_DPI if page_boundaries else int(options.get("ocr_dpi", 200)),
            "ocr_min_native_chars": int(options.get("ocr_min_native_chars", 40)),
            "ocr_max_pages": int(options.get("ocr_max_pages", 12)),
            "ocr_max_chars_per_page": int(options.get("ocr_max_chars_per_page", 8000)),
            "ocr_max_render_pixels": int(options.get("ocr_max_render_pixels", 40_000_000)),
            "ocr_identity_status": str(legacy_identity.get("status", "disabled")),
            "ocr_identity_sha": str(legacy_identity.get("sha", "disabled")),
        }
        if page_boundaries:
            identity = _mineru_identity(options)
            actual = identity.get("actual") if isinstance(identity.get("actual"), dict) else {}
            pipeline["policy"] = MINERU_POLICY_VERSION
            pipeline["mineru"] = {
                "engine": "mineru",
                "engine_version": str(actual.get("engine_version", parsed.parser_version)),
                "python_version": str(actual.get("python_version", "")),
                "dependencies": actual.get("dependencies", {}),
                "config": actual.get("config", {}),
                "identity_status": str(identity.get("status", "unavailable")),
                "identity_sha": str(identity.get("sha", "unavailable")),
                "model_status": str(identity.get("model_status", "disabled")),
                "models": actual.get("models", []),
                "chunker": MINERU_CHUNKER_MODE,
                "page_boundaries": True,
                "tiers": {"native": ["flash", "txt"], "ocr": ["basic", "ocr"]},
                "image_analysis": False,
                "limits": {
                    "pdf_max_pages": int(options.get("pdf_max_pages", 400)),
                    "ocr_min_native_chars": int(options.get("ocr_min_native_chars", 40)),
                    "ocr_max_pages": int(options.get("ocr_max_pages", 12)),
                    "ocr_max_chars_per_page": int(options.get("ocr_max_chars_per_page", 8000)),
                    "ocr_max_render_pixels": int(options.get("ocr_max_render_pixels", 40_000_000)),
                    "ocr_dpi": OCR_RENDER_DPI,
                },
            }
        manifest = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "document_id": entry.document_id,
            "revision_id": revision_id,
            "source_id": entry.source_id,
            "collection_id": entry.collection_id,
            "title": parsed.title or entry.title,
            "catalog_title": entry.title,
            "kind": entry.kind,
            "url": final_url or entry.url,
            "local_path": entry.local_path,
            "language": entry.language,
            "access": entry.access,
            "redistribution": entry.redistribution,
            "content_sha256": digest,
            "byte_size": len(payload),
            "http_status": http_status,
            "fetched_at": now,
            "reviewed_at": entry.reviewed_at,
            "parser": {"name": parsed.parser_name, "version": parsed.parser_version},
            "pipeline": pipeline,
            "chunker": {"name": "structure", "version": CHUNKER_VERSION},
            "tokenizer": {"name": "cjk-seg", "version": STRATEGY_VERSION},
            "counts": {
                "blocks": len(parsed.blocks),
                "chunks": len(chunks),
                "characters": len(document_text),
                "pages": parsed.page_count,
            },
            "extraction": extraction,
            "document_text_sha256": text_sha256,
            "version_status": version_status,
            "versions": versions,
            "version_evidence": evidence,
            "version_mentions": mentions,
            "topics": list(entry.topics),
            "parameters": list(entry.parameters),
            "catalog_version": self.catalog.catalog_version,
            "catalog_fingerprint": self.catalog.fingerprint,
            "warnings": warnings,
            "raw_relative": raw_relative,
        }
        manifest_temporary = self.data.path_for_write(manifest_relative + ".tmp", overwrite=True)
        try:
            with manifest_temporary.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            manifest_path = self.data.path_for_write(manifest_relative, overwrite=False)
            os.replace(manifest_temporary, manifest_path)
        except OSError:
            try:
                manifest_temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The normalized revision could not be published."
            ) from None
        # The baseline was persisted before reading this source. Publish the
        # complete immutable revision first, then commit its current selection.
        # A crash or state-write failure leaves the previous selection intact;
        # the unselected revision is safe to reuse on the next ingest attempt.
        self.data.record_current_revision(entry.document_id, revision_id)
        result.status = "parsed"
        result.chunks = len(chunks)
        result.characters = len(document_text)
        result.warnings = warnings
        return result

    def _read_local(
        self, entry: DocumentEntry, options: dict[str, Any], default_workspace: str
    ) -> tuple[bytes, int | None, str, str]:
        workspace_id = entry.workspace_id or default_workspace
        if not workspace_id:
            raise WorkbenchError(
                ErrorCode.CONFIG_INVALID, "Local knowledge documents need a configured workspace identifier."
            )
        if self._resolver is None:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "No workspace resolver is available for local documents.")
        path = self._resolver(workspace_id, entry.local_path)
        limit = int(options.get("fetch_max_bytes", 32 * 1024 * 1024))
        try:
            size = path.stat().st_size
        except OSError:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "The local knowledge file could not be read.") from None
        if size > limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The local knowledge file exceeds the configured limit.")
        try:
            return path.read_bytes(), None, "", ""
        except OSError:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "The local knowledge file could not be read.") from None

    def _read_http(self, entry: DocumentEntry, options: dict[str, Any]) -> tuple[bytes, int | None, str, str]:
        timeout = int(options.get("fetch_timeout_seconds", 30))
        limit = int(options.get("fetch_max_bytes", 8 * 1024 * 1024))
        request = urllib.request.Request(
            entry.url,
            headers={
                "User-Agent": str(options.get("fetch_user_agent", "DFTWorkbench-knowledge/0.1")),
                "Accept": "text/html,application/xhtml+xml,text/plain,application/pdf;q=0.8,*/*;q=0.5",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                final_url = response.geturl()
                if not final_url.startswith(("https://", "http://")):
                    raise WorkbenchError(ErrorCode.KNOWLEDGE_FETCH_FAILED, "The source redirected to an unsafe URL.")
                content_type = response.headers.get("Content-Type", "")
                payload = response.read(limit + 1)
                status = response.status
        except urllib.error.HTTPError as exc:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_FETCH_FAILED,
                f"The source returned HTTP {exc.code}; the document stays registered but not indexed.",
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_FETCH_FAILED, "The source could not be reached from this machine."
            ) from None
        if len(payload) > limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The downloaded document exceeds the configured limit.")
        return payload, status, final_url, content_type

    def _parse(
        self,
        entry: DocumentEntry,
        payload: bytes,
        content_type: str,
        final_url: str,
        options: dict[str, Any],
        *,
        render_key: str = "",
        content_sha256: str = "",
    ) -> ParsedDocument:
        suffix = Path(entry.local_path or entry.url).suffix.lower()
        media = content_type.split(";", 1)[0].strip().lower()
        if media == "application/pdf" or suffix in PDF_SUFFIXES:
            staged = self._staged_pdf(payload)
            if pdf_backend(options) == "mineru":
                return parse_pdf_mineru(
                    staged,
                    options=options,
                    identity=_mineru_identity(options),
                    fallback_title=entry.title,
                    content_sha256=content_sha256,
                    work_root=self.data.staging_dir / "mineru",
                )
            render_relative = self.data.data_path(
                "reports", "ocr-pages", entry.document_id, render_key or "unversioned"
            )
            render_dir = self.data.output_root / render_relative
            render_dir.mkdir(parents=True, exist_ok=True)
            identity = options.get("_ocr_identity") or {}
            return parse_pdf(
                staged,
                python_executable=str(options.get("pdf_python_executable", "") or ""),
                timeout_seconds=int(options.get("pdf_timeout_seconds", 120)),
                fallback_title=entry.title,
                ocr={
                    "enabled": bool(options.get("ocr_enabled", False)),
                    "python_executable": str(options.get("ocr_python_executable", "") or ""),
                    "site_packages": str(options.get("ocr_site_packages", "") or ""),
                    "engine": str(options.get("ocr_engine", "rapidocr")),
                    "dpi": int(options.get("ocr_dpi", 200)),
                    "min_native_chars": int(options.get("ocr_min_native_chars", 40)),
                    "max_pages": int(options.get("ocr_max_pages", 12)),
                    "max_pdf_pages": int(options.get("pdf_max_pages", 400)),
                    "max_render_pixels": int(options.get("ocr_max_render_pixels", 40_000_000)),
                    "max_chars_per_page": int(options.get("ocr_max_chars_per_page", 8000)),
                    "timeout_seconds": int(options.get("ocr_timeout_seconds", 180)),
                    "identity_status": str(identity.get("status", "disabled")),
                    "expected_identity": identity.get("actual") or {},
                },
                render_dir=render_dir,
            )
        if media == "application/vnd.openxmlformats-officedocument.wordprocessingml.document" or suffix in DOCX_SUFFIXES:
            return parse_docx(payload, fallback_title=entry.title)
        text = payload.decode("utf-8", "replace")
        if media in {"text/html", "application/xhtml+xml"} or suffix in HTML_SUFFIXES:
            return parse_html(text, fallback_title=entry.title)
        if media in {"text/markdown", "text/x-markdown"} or suffix in MARKDOWN_SUFFIXES:
            return parse_markdown(text, fallback_title=entry.title)
        return parse_text(text, fallback_title=entry.title)

    def _staged_pdf(self, payload: bytes) -> Path:
        relative = self.data.data_path("staging", "pdf", sha256_bytes(payload)[:16] + ".pdf")
        target = self.data.path_for_write(relative, overwrite=True)
        if not target.is_file():
            target.write_bytes(payload)
        return target

    def _raw_extension(self, content_type: str, location: str) -> str:
        suffix = Path(location).suffix.lower()
        if suffix in HTML_SUFFIXES | MARKDOWN_SUFFIXES | TEXT_SUFFIXES | DOCX_SUFFIXES | PDF_SUFFIXES:
            return suffix
        media = content_type.split(";", 1)[0].strip().lower()
        if media == "text/html":
            return ".html"
        if media == "application/pdf":
            return ".pdf"
        return ".txt"

    # -- rebuild ---------------------------------------------------------
    def rebuild(
        self,
        *,
        incremental: bool = False,
        trigger: str = "manual",
        tombstones_override: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        manifests, manifest_payloads = self._manifest_index_with_payloads()
        with self.data.writer_lock():
            previous = self.data.read_active()
            previous_generation = str(previous.get("generation_id", "")) if previous else ""
            index_revision = int(previous.get("index_revision", 0)) + 1 if previous else 1
            generation_id = self._new_generation_id()
            staging_relative = self.data.data_path("staging", generation_id)
            staging_dir = self.data.path_for_write(staging_relative + "/.keep", overwrite=True).parent
            database = staging_dir / "knowledge.sqlite"
            connection = sqlite3.connect(database)
            reused: list[str] = []
            try:
                create_schema(connection)
                connection.execute("PRAGMA temp_store = MEMORY")
                set_meta(
                    connection,
                    {
                        "schema_version": SCHEMA_VERSION,
                        "generation_id": generation_id,
                        "index_revision": index_revision,
                        "created_at": utc_now(),
                        "trigger": trigger,
                        "strategy_version": STRATEGY_VERSION,
                        "chunker_version": CHUNKER_VERSION,
                        "catalog_version": self.catalog.catalog_version,
                        "catalog_fingerprint": self.catalog.fingerprint,
                        "previous_generation": previous_generation,
                    },
                )
                if incremental and previous_generation:
                    reused = self._copy_unchanged(
                        connection,
                        previous_generation,
                        manifests,
                        manifest_payloads=manifest_payloads,
                    )
                self._load_normalized(
                    connection,
                    manifests,
                    skip=set(reused),
                    tombstones_override=tombstones_override,
                    manifest_payloads=manifest_payloads,
                )
                self._mark_current(connection)
                connection.commit()
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.execute("PRAGMA journal_mode = DELETE")
            except sqlite3.DatabaseError:
                connection.close()
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                    "The knowledge rebuild failed.",
                    details={"reason_code": "database_error"},
                ) from None
            finally:
                try:
                    connection.close()
                except sqlite3.Error:
                    pass
            final_dir = self.data.generation_path(generation_id)
            final_dir.mkdir(parents=True, exist_ok=True)
            final_database = final_dir / "knowledge.sqlite"
            os.replace(database, final_database)
            try:
                verification = verify_generation(final_database)
            except WorkbenchError:
                # A failed build must not become the active generation, and its
                # partial files are removed so the next attempt starts clean.
                self._discard(final_dir)
                raise
            duration_ms = int((time.perf_counter() - started) * 1000)
            build_manifest = {
                "schema_version": SCHEMA_VERSION,
                "generation_id": generation_id,
                "index_revision": index_revision,
                "created_at": utc_now(),
                "trigger": trigger,
                "incremental": incremental,
                "reused_revisions": len(reused),
                "duration_ms": duration_ms,
                "counts": {
                    "documents": verification["documents"],
                    "revisions": verification["revisions"],
                    "chunks": verification["chunks"],
                },
                "verification": {key: verification[key] for key in ("integrity", "fts_integrity")},
                "catalog_version": self.catalog.catalog_version,
                "catalog_fingerprint": self.catalog.fingerprint,
                "strategy_version": STRATEGY_VERSION,
                "chunker_version": CHUNKER_VERSION,
            }
            (final_dir / "build.json").write_text(
                json.dumps(build_manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8", newline="\n"
            )
            self.data.publish(
                {
                    "schema_version": POINTER_SCHEMA_VERSION,
                    "generation_id": generation_id,
                    "index_revision": index_revision,
                    "published_at": utc_now(),
                    "db_relative_path": self.data.relative(final_database),
                    "counts": build_manifest["counts"],
                    "catalog_fingerprint": self.catalog.fingerprint,
                }
            )
            self._clean_staging(staging_dir)
        return {
            "generation_id": generation_id,
            "index_revision": index_revision,
            "counts": build_manifest["counts"],
            "reused_revisions": len(reused),
            "incremental": incremental,
            "duration_ms": duration_ms,
            "verification": build_manifest["verification"],
            "previous_generation": previous_generation,
        }

    def _clean_staging(self, staging_dir: Path) -> None:
        try:
            for child in staging_dir.iterdir():
                child.unlink(missing_ok=True)
            staging_dir.rmdir()
        except OSError:
            pass

    def _discard(self, directory: Path) -> None:
        try:
            for child in directory.iterdir():
                child.unlink(missing_ok=True)
            directory.rmdir()
        except OSError:
            pass

    def _new_generation_id(self) -> str:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        return f"gen_{stamp}_{uuid.uuid4().hex[:6]}"

    def _manifest_index_with_payloads(self) -> tuple[dict[str, Path], dict[str, dict[str, Any]]]:
        index: dict[str, Path] = {}
        payloads: dict[str, dict[str, Any]] = {}
        for path in sorted(self.data.normalized_dir.glob("*/*/manifest.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            revision_id = payload.get("revision_id")
            if isinstance(revision_id, str) and revision_id:
                index[revision_id] = path
                if isinstance(payload, dict):
                    payloads[revision_id] = payload
        return index, payloads

    def _manifest_index(self) -> dict[str, Path]:
        index, _ = self._manifest_index_with_payloads()
        return index

    def _copy_unchanged(
        self,
        connection: sqlite3.Connection,
        previous_generation: str,
        manifests: dict[str, Path],
        *,
        manifest_payloads: dict[str, dict[str, Any]] | None = None,
    ) -> list[str]:
        previous_path = self.data.generation_path(previous_generation) / "knowledge.sqlite"
        if not previous_path.is_file():
            return []
        try:
            connection.commit()
            connection.execute("ATTACH DATABASE ? AS prev", (str(previous_path),))
            previous_meta = {
                str(row[0]): str(row[1]) for row in connection.execute("SELECT key, value FROM prev.meta").fetchall()
            }
        except sqlite3.DatabaseError:
            try:
                connection.execute("DETACH DATABASE prev")
            except sqlite3.DatabaseError:
                pass
            return []
        compatible = (
            previous_meta.get("strategy_version") == STRATEGY_VERSION
            and previous_meta.get("chunker_version") == CHUNKER_VERSION
            and previous_meta.get("schema_version") == SCHEMA_VERSION
        )
        if not compatible:
            connection.commit()
            connection.execute("DETACH DATABASE prev")
            return []
        if previous_meta.get("catalog_fingerprint") != self.catalog.fingerprint:
            # Reuse is safe only while all catalog-owned metadata is unchanged.
            # Loading normalized files is cheap and applies the current catalog
            # without refetching or reparsing source content.
            connection.commit()
            connection.execute("DETACH DATABASE prev")
            return []
        tombstoned_documents = set(self.data.read_tombstones())
        previous_rows = {
            str(row[1]): (str(row[0]), str(row[2] or ""), int(row[3] or 0))
            for row in connection.execute(
                "SELECT r.document_id, r.revision_id, r.text_sha256, "
                "(SELECT COUNT(*) FROM prev.chunks c WHERE c.revision_id = r.revision_id) "
                "FROM prev.revisions r WHERE r.doc_status = 'active'"
            ).fetchall()
        }
        accepted: list[str] = []
        for revision_id, (document_id, previous_text_sha, previous_chunks) in previous_rows.items():
            if document_id in tombstoned_documents:
                # Withdrawal and restoration must be re-applied from the local
                # tombstone state, never carried over implicitly.
                continue
            manifest_path = manifests.get(revision_id)
            if manifest_path is None:
                continue
            manifest = manifest_payloads.get(revision_id) if manifest_payloads is not None else None
            if manifest is None:
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
            if manifest.get("chunker", {}).get("version") != CHUNKER_VERSION:
                continue
            if manifest.get("tokenizer", {}).get("version") != STRATEGY_VERSION:
                continue
            # A parser or chunker upgrade changes passages without changing the
            # raw bytes, so the normalized text hash must match as well.
            if str(manifest.get("document_text_sha256", "")) != previous_text_sha:
                continue
            if int(manifest.get("counts", {}).get("chunks", 0) or 0) != previous_chunks:
                continue
            accepted.append(revision_id)
        if not accepted:
            connection.commit()
            connection.execute("DETACH DATABASE prev")
            return []
        placeholders = ",".join("?" for _ in accepted)
        connection.execute(
            f"INSERT OR IGNORE INTO documents SELECT * FROM prev.documents WHERE document_id IN "
            f"(SELECT document_id FROM prev.revisions WHERE revision_id IN ({placeholders}))",
            accepted,
        )
        connection.execute(
            f"INSERT OR REPLACE INTO revisions SELECT * FROM prev.revisions WHERE revision_id IN ({placeholders})",
            accepted,
        )
        connection.execute(
            f"INSERT INTO chunks(rowid, chunk_id, revision_id, document_id, collection_id, ordinal, heading, "
            f"section_path, body, search_text, char_start, char_end, page, char_count, body_sha256, extraction) "
            f"SELECT rowid, chunk_id, revision_id, document_id, collection_id, ordinal, heading, section_path, "
            f"body, search_text, char_start, char_end, page, char_count, body_sha256, extraction FROM prev.chunks "
            f"WHERE revision_id IN ({placeholders})",
            accepted,
        )
        connection.execute(
            f"INSERT OR IGNORE INTO chunk_parameters SELECT * FROM prev.chunk_parameters WHERE chunk_id IN "
            f"(SELECT chunk_id FROM prev.chunks WHERE revision_id IN ({placeholders}))",
            accepted,
        )
        connection.execute(
            f"INSERT INTO chunks_fts(rowid, search_text) SELECT c.rowid, c.search_text FROM chunks c "
            f"WHERE c.revision_id IN ({placeholders})",
            accepted,
        )
        connection.commit()
        connection.execute("DETACH DATABASE prev")
        return accepted

    def _load_normalized(
        self,
        connection: sqlite3.Connection,
        manifests: dict[str, Path],
        *,
        skip: set[str],
        tombstones_override: dict[str, str] | None = None,
        manifest_payloads: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        catalog_documents = dict(self.catalog.documents)
        tombstones = self.data.read_tombstones() if tombstones_override is None else dict(tombstones_override)
        segments = self.vocabulary.cjk_segments
        loaded = 0
        for revision_id, manifest_path in sorted(manifests.items()):
            if revision_id in skip:
                continue
            cached_manifest = manifest_payloads.get(revision_id) if manifest_payloads is not None else None
            if cached_manifest is not None:
                manifest = dict(cached_manifest)
            else:
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
            if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
                continue
            document_id = str(manifest.get("document_id", ""))
            if not document_id or not revision_id:
                continue
            entry = catalog_documents.get(document_id)
            if entry is None or entry.ingest != "fetch":
                # The current catalog is authoritative for what remains in the
                # searchable corpus. Historical generations are still guarded
                # by the query-time catalog deny overlay.
                continue
            manifest["source_id"] = entry.source_id
            manifest["collection_id"] = entry.collection_id
            manifest["title"] = entry.title
            manifest["topics"] = list(entry.topics)
            manifest["parameters"] = list(entry.parameters)
            manifest["version_status"] = entry.version_status
            manifest["versions"] = list(entry.versions)
            manifest["version_evidence"] = entry.version_evidence
            manifest["access"] = entry.access
            manifest["redistribution"] = entry.redistribution
            manifest["kind"] = entry.kind
            manifest["reviewed_at"] = entry.reviewed_at
            manifest["url"] = entry.url or manifest.get("url", "")
            manifest["local_path"] = entry.local_path
            manifest["language"] = entry.language
            chunk_records = self._read_chunks(manifest_path.with_name("chunks.jsonl"))
            if not chunk_records:
                continue
            status = "tombstoned" if (document_id in tombstones or entry.withdrawn) else "active"
            tombstone_reason = tombstones.get(document_id, "") or (
                entry.withdrawn_reason if entry.withdrawn else ""
            )
            connection.execute(
                "INSERT OR IGNORE INTO documents(document_id, source_id, collection_id, kind, title, language, "
                "access, redistribution, topics, parameters, base_url) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    document_id,
                    manifest["source_id"],
                    manifest["collection_id"],
                    manifest.get("kind", ""),
                    manifest.get("title", document_id),
                    manifest.get("language", "en"),
                    manifest.get("access", "public"),
                    manifest.get("redistribution", "link_only"),
                    json.dumps(manifest.get("topics", []), ensure_ascii=False),
                    json.dumps(manifest.get("parameters", []), ensure_ascii=False),
                    (entry.url if entry else manifest.get("url", "")) or "",
                ),
            )
            connection.execute(
                "INSERT OR REPLACE INTO revisions(revision_id, document_id, source_id, collection_id, title, url, "
                "local_path, raw_relative, normalized_relative, content_sha256, text_sha256, byte_size, fetched_at, "
                "parser_name, parser_version, pipeline_fingerprint, chunker_version, strategy_version, language, "
                "doc_status, tombstone_reason, version_status, versions, version_evidence, topics, source_type, "
                "http_status, reviewed_at, extraction_summary, warnings) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    revision_id,
                    document_id,
                    manifest["source_id"],
                    manifest["collection_id"],
                    manifest.get("title", ""),
                    manifest.get("url", ""),
                    manifest.get("local_path", ""),
                    manifest.get("raw_relative", ""),
                    self.data.relative(manifest_path.parent),
                    manifest.get("content_sha256", ""),
                    manifest.get("document_text_sha256", ""),
                    int(manifest.get("byte_size", 0) or 0),
                    manifest.get("fetched_at", ""),
                    manifest.get("parser", {}).get("name", ""),
                    manifest.get("parser", {}).get("version", ""),
                    manifest.get("pipeline", {}).get("fingerprint", ""),
                    manifest.get("chunker", {}).get("version", ""),
                    manifest.get("tokenizer", {}).get("version", ""),
                    manifest.get("language", "en"),
                    status,
                    tombstone_reason,
                    manifest.get("version_status", "unknown"),
                    json.dumps(manifest.get("versions", []), ensure_ascii=False),
                    manifest.get("version_evidence", ""),
                    json.dumps(manifest.get("topics", []), ensure_ascii=False),
                    manifest.get("kind", ""),
                    manifest.get("http_status"),
                    manifest.get("reviewed_at", ""),
                    json.dumps(manifest.get("extraction", {}), ensure_ascii=False),
                    json.dumps(manifest.get("warnings", []), ensure_ascii=False),
                ),
            )
            parameters = [str(value) for value in manifest.get("parameters", [])]
            for record in chunk_records:
                search_text = " ".join(
                    tokenize(record["heading"] + "\n" + record["text"], segments)
                )
                extraction = record.get("extraction", {})
                extraction_json = "{}" if extraction == {} else json.dumps(extraction, ensure_ascii=False)
                cursor = connection.execute(
                    "INSERT INTO chunks(chunk_id, revision_id, document_id, collection_id, ordinal, heading, "
                    "section_path, body, search_text, char_start, char_end, page, char_count, body_sha256, extraction) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        record["chunk_id"],
                        revision_id,
                        document_id,
                        manifest["collection_id"],
                        int(record["ordinal"]),
                        record.get("heading", ""),
                        record.get("section_path", ""),
                        record["text"],
                        search_text,
                        int(record["char_start"]),
                        int(record["char_end"]),
                        record.get("page"),
                        int(record.get("char_count", len(record["text"]))),
                        record.get("sha256", ""),
                        extraction_json,
                    ),
                )
                rowid = cursor.lastrowid
                connection.execute("INSERT INTO chunks_fts(rowid, search_text) VALUES(?, ?)", (rowid, search_text))
                if parameters:
                    chunk_id = record["chunk_id"]
                    connection.executemany(
                        "INSERT OR IGNORE INTO chunk_parameters(chunk_id, name) VALUES(?, ?)",
                        [(chunk_id, name) for name in parameters],
                    )
                loaded += 1
        if loaded == 0 and not skip:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE,
                "No normalized revisions are available; fetch or import sources before rebuilding.",
            )

    def _mark_current(self, connection: sqlite3.Connection) -> None:
        """Flag exactly one revision per document as the searchable current one.

        Older revisions stay in the same generation so historical chunk ids keep
        resolving to their immutable text, but they are not returned by search.
        A current-state file, when present, records the latest successful source
        observation even when that revision was ingested in the past.
        """
        connection.execute("UPDATE revisions SET is_current = 0")
        state = self.data.read_current_state()
        if state is not None:
            for document_id, record in state.items():
                revision_id = record["revision_id"]
                row = connection.execute(
                    "SELECT document_id FROM revisions WHERE revision_id = ?", (revision_id,)
                ).fetchone()
                if row is None or str(row[0]) != document_id:
                    entry = self.catalog.documents.get(document_id)
                    if entry is None or entry.ingest != "fetch":
                        continue
                    raise WorkbenchError(
                        ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                        "The current revision state references an unavailable document revision.",
                    )
                connection.execute("UPDATE revisions SET is_current = 1 WHERE revision_id = ?", (revision_id,))
            return
        self._mark_legacy_current(connection)

    @staticmethod
    def _mark_legacy_current(connection: sqlite3.Connection) -> None:
        connection.execute(
            "UPDATE revisions SET is_current = 1 WHERE revision_id IN ("
            "  SELECT revision_id FROM ("
            "    SELECT revision_id, ROW_NUMBER() OVER ("
            "      PARTITION BY document_id ORDER BY fetched_at DESC, revision_id DESC) AS position"
            "    FROM revisions"
            "  ) WHERE position = 1)"
        )

    def _read_chunks(self, path: Path) -> list[dict]:
        records: list[dict] = []
        if not path.is_file():
            return records
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    payload = json.loads(line)
                    if not isinstance(payload, dict) or "chunk_id" not in payload or "text" not in payload:
                        continue
                    records.append(payload)
        except (OSError, json.JSONDecodeError):
            return []
        return records


def record_job(data: DataRoot, payload: dict[str, Any]) -> Path:
    data.ensure()
    job_id = str(
        payload.get("job_id")
        or ("job_" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:6])
    )
    payload = dict(payload)
    payload["job_id"] = job_id
    target = data.jobs_dir / f"{job_id}.json"
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, target)
    return target
