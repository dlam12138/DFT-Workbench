"""Service layer: one implementation behind CLI, Python API and MCP."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope
from .benchmark import KnowledgeBenchmark
from .build import Builder, pdf_backend, record_job
from .catalog import TOPICS, Catalog, load_catalog, load_vocabulary_file
from .mineru import OCR_RENDER_DPI, load_mineru_identity
from .parsers import _identity_matches
from .search import (
    SearchService,
    generation_list,
    knowledge_age_seconds,
)
from .store import DataRoot, open_read_only, utc_now, verify_generation
from .text import STRATEGY_VERSION, sha256_text

MAINTENANCE_OPTION_KEYS = {
    "workspace_id",
    "catalog_path",
    "vocabulary_path",
    "fetch_timeout_seconds",
    "fetch_max_bytes",
    "fetch_user_agent",
    "fetch_delay_ms",
    "pdf_python_executable",
    "pdf_timeout_seconds",
    "ocr_enabled",
    "ocr_python_executable",
    "ocr_site_packages",
    "ocr_engine",
    "ocr_model_manifest",
    "ocr_dpi",
    "ocr_min_native_chars",
    "ocr_max_pages",
    "ocr_timeout_seconds",
    "ocr_max_chars_per_page",
    "ocr_max_render_pixels",
    "pdf_max_pages",
    "pdf_backend",
    "mineru_timeout_seconds",
    "mineru_site_packages",
    "mineru_model_dir",
    "mineru_model_manifest",
}


def _model_summary(value: object) -> dict[str, int]:
    """Count and total the declared model payload without echoing the list."""
    if not isinstance(value, list):
        return {"count": 0, "bytes": 0}
    count = 0
    total = 0
    for item in value:
        if not isinstance(item, dict):
            continue
        size = item.get("bytes")
        if type(size) is int and size > 0:
            count += 1
            total += size
    return {"count": count, "bytes": total}


class KnowledgeService:
    def __init__(self, context) -> None:
        self.ctx = context
        self.options = dict(context.config.plugin_options("knowledge"))
        self.workspace_id = str(self.options.get("workspace_id", "") or "").strip()
        self.data = DataRoot(context.output_root)
        self._builder_options: dict[str, Any] | None = None
        self._mineru_identity_value: dict[str, Any] | None = None

    # -- configuration and catalog --------------------------------------
    def _require_workspace(self) -> str:
        if not self.workspace_id:
            raise WorkbenchError(
                ErrorCode.CONFIG_INVALID,
                "The knowledge plugin has no workspace configured; set plugins.knowledge.workspace_id locally.",
            )
        return self.workspace_id

    @property
    def builder_options(self) -> dict[str, Any]:
        """Plugin options plus the verified PDF/OCR identity.

        The legacy native path keeps its eager OCR identity probe. MinerU uses a
        lazy provider: only a PDF document in that mode triggers the isolated
        MinerU probe, so non-PDF documents never read MinerU state or change
        their legacy revision identity.
        """
        if self._builder_options is not None:
            return self._builder_options
        options = dict(self.options)
        backend = pdf_backend(options)
        options["_pdf_backend"] = backend
        if backend == "mineru":
            options["_ocr_identity_provider"] = self._ocr_identity
            options["_mineru_identity_provider"] = self._mineru_identity
        else:
            options["_ocr_identity"] = self._ocr_identity()
        self._builder_options = options
        return options

    def _mineru_identity(self) -> dict[str, Any]:
        if self._mineru_identity_value is not None:
            return self._mineru_identity_value
        manifest: object = None
        manifest_error = "MinerU engine manifest is not configured"
        relative = str(self.options.get("mineru_model_manifest", "") or "").strip()
        if relative:
            try:
                path = self.ctx.workspaces.resolve(
                    self._require_workspace(), relative, must_exist=True, must_be_file=True
                )
                manifest = json.loads(path.read_text(encoding="utf-8"))
                manifest_error = ""
            except (WorkbenchError, OSError, json.JSONDecodeError):
                manifest_error = "MinerU engine manifest is unavailable"
        identity = load_mineru_identity(
            interpreter=str(self.options.get("pdf_python_executable", "") or ""),
            site_packages=str(self.options.get("mineru_site_packages", "") or ""),
            model_dir=str(self.options.get("mineru_model_dir", "") or ""),
            ocr_enabled=bool(self.options.get("ocr_enabled", False)),
            manifest=manifest,
            manifest_error=manifest_error,
            work_root=self.data.staging_dir / "mineru",
        )
        self._mineru_identity_value = identity
        return identity

    def _ocr_identity(self) -> dict[str, Any]:
        if not bool(self.options.get("ocr_enabled", False)):
            return {"status": "disabled", "sha": "disabled"}
        interpreter = Path(str(self.options.get("ocr_python_executable", "") or ""))
        site = Path(str(self.options.get("ocr_site_packages", "") or ""))
        if not interpreter.is_absolute() or not interpreter.is_file():
            return {"status": "unavailable", "sha": "unavailable", "error": "OCR interpreter is missing"}
        if not site.is_absolute() or not site.is_dir():
            return {"status": "unavailable", "sha": "unavailable", "error": "OCR site-packages is missing"}
        manifest_relative = str(self.options.get("ocr_model_manifest", "") or "").strip()
        if not manifest_relative:
            return {"status": "unavailable", "sha": "unavailable", "error": "OCR model manifest is not configured"}
        try:
            manifest_path = self.ctx.workspaces.resolve(
                self._require_workspace(), manifest_relative, must_exist=True, must_be_file=True
            )
            expected = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (WorkbenchError, OSError, json.JSONDecodeError) as exc:
            return {
                "status": "unavailable",
                "sha": "unavailable",
                "error": getattr(exc, "message", "") or type(exc).__name__,
            }
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"}
        }
        env["PYTHONPATH"] = str(site)
        env["PYTHONNOUSERSITE"] = "1"
        worker = Path(__file__).with_name("ocr_worker.py")
        try:
            completed = subprocess.run(
                [str(interpreter), "-s", str(worker), "--probe"],
                capture_output=True,
                timeout=60,
                check=False,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            actual = json.loads(completed.stdout.strip().splitlines()[-1])
        except (OSError, subprocess.TimeoutExpired, IndexError, json.JSONDecodeError, ValueError):
            return {"status": "unavailable", "sha": "unavailable", "error": "OCR identity probe failed"}
        if not isinstance(actual, dict) or not actual.get("ok"):
            return {
                "status": "unavailable",
                "sha": "unavailable",
                "error": str((actual or {}).get("reason", "probe unavailable"))[:200],
            }
        actual.pop("ok", None)
        canonical = json.dumps(actual, sort_keys=True, ensure_ascii=False)
        actual_sha = sha256_text(canonical)[:16]
        if not _identity_matches(actual, expected):
            return {
                "status": "mismatch",
                "sha": f"mismatch:{actual_sha}",
                "actual": actual,
                "expected": expected,
                "error": "installed OCR engine/model hashes do not match the registered manifest",
            }
        return {"status": "verified", "sha": actual_sha, "actual": actual, "expected": expected}

    def catalog(self) -> Catalog:
        workspace_id = self._require_workspace()
        relative = str(self.options.get("catalog_path", "") or "").strip()
        if not relative:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "plugins.knowledge.catalog_path is not configured.")
        path = self.ctx.workspaces.resolve(workspace_id, relative, must_exist=True, must_be_file=True)
        return load_catalog(path)

    def vocabulary(self):
        workspace_id = self._require_workspace()
        relative = str(self.options.get("vocabulary_path", "") or "").strip()
        if not relative:
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "plugins.knowledge.vocabulary_path is not configured.")
        path = self.ctx.workspaces.resolve(workspace_id, relative, must_exist=True, must_be_file=True)
        return load_vocabulary_file(path)

    def _builder(self) -> Builder:
        catalog = self.catalog()
        vocabulary = self.vocabulary()
        return Builder(
            data=self.data,
            catalog=catalog,
            vocabulary=vocabulary,
            resolver=lambda workspace_id, relative: self.ctx.workspaces.resolve(
                workspace_id, relative, must_exist=True, must_be_file=True
            ),
        )

    def search_service(self, *, catalog: Catalog | None = None) -> SearchService:
        return SearchService(
            data=self.data,
            catalog=catalog or self.catalog(),
            vocabulary=self.vocabulary(),
            options=self.options,
        )

    # -- read-only model tools -------------------------------------------
    def search(self, params: dict[str, Any]) -> ResultEnvelope:
        return self.search_service().search(params)

    def read(self, params: dict[str, Any]) -> ResultEnvelope:
        return self.search_service().read(params)

    # -- maintenance -----------------------------------------------------
    def status(self) -> dict[str, Any]:
        self.data.ensure()
        catalog: Catalog | None = None
        catalog_error: str = ""
        try:
            catalog = self.catalog()
        except WorkbenchError as exc:
            catalog_error = exc.message
        ingested = self._ingested_documents()
        active = None
        try:
            active = self.data.read_active()
        except WorkbenchError:
            active = None
        generations = [
            {
                "generation_id": item.generation_id,
                "index_revision": item.index_revision,
                "published_at": item.published_at,
                "counts": item.counts or {},
            }
            for item in generation_list(self.data)[:5]
        ]
        pdf_path = str(self.options.get("pdf_python_executable", "") or "")
        pdf_available = bool(pdf_path) and Path(pdf_path).is_file()
        try:
            backend = pdf_backend(self.options)
            backend_error = ""
        except WorkbenchError as exc:
            backend = "invalid"
            backend_error = exc.message
        index_payload = None
        if active:
            index_payload = {
                "generation_id": active.get("generation_id"),
                "index_revision": active.get("index_revision"),
                "published_at": active.get("published_at"),
                "counts": active.get("counts", {}),
                "db_relative_path": active.get("db_relative_path"),
                "age_seconds": knowledge_age_seconds(str(active.get("published_at", ""))),
            }
        registered = len(catalog.documents) if catalog else 0
        link_only = sum(1 for entry in catalog.documents.values() if entry.ingest == "link_only") if catalog else 0
        withdrawn = sum(1 for entry in catalog.documents.values() if entry.withdrawn) if catalog else 0
        inactive_ids = set(self.data.read_tombstones())
        if catalog:
            inactive_ids.update(entry.document_id for entry in catalog.documents.values() if entry.withdrawn)
        active_documents = len([document_id for document_id in ingested if document_id not in inactive_ids])
        last_job = self._last_job()
        return {
            "configured": bool(self.workspace_id),
            "workspace_id": self.workspace_id or None,
            "catalog": (
                {
                    "path": str(self.options.get("catalog_path", "")),
                    "version": catalog.catalog_version,
                    "fingerprint": catalog.fingerprint,
                    "collections": catalog.collection_ids(),
                    "sources": len(catalog.sources),
                    "documents": registered,
                }
                if catalog
                else {"error": catalog_error or "unavailable"}
            ),
            "documents": {
                "registered": registered,
                "ingested": len(ingested),
                "active": active_documents,
                "link_only": link_only,
                "withdrawn": withdrawn,
                "not_ingested": max(0, registered - len(ingested) - link_only),
            },
            "index": index_payload,
            "generations": generations,
            "strategy_version": STRATEGY_VERSION,
            "pdf_backend": {
                "backend": backend,
                "backend_error": backend_error or None,
                "configured": pdf_available,
                "executable_configured": bool(pdf_path),
                "ocr": self._ocr_status(),
                "mineru": self._mineru_status(),
            },
            "last_job": last_job,
            "data_root": str(self.data.root),
        }

    def sources(self) -> dict[str, Any]:
        catalog = self.catalog()
        ingested = self._ingested_documents()
        items = []
        for entry in catalog.documents_for():
            record = ingested.get(entry.document_id, {})
            items.append(
                {
                    "document_id": entry.document_id,
                    "source_id": entry.source_id,
                    "title": entry.title,
                    "collection_id": entry.collection_id,
                    "source_type": entry.kind,
                    "topics": list(entry.topics),
                    "parameters": list(entry.parameters),
                    "language": entry.language,
                    "access": entry.access,
                    "redistribution": entry.redistribution,
                    "version_status": entry.version_status,
                    "versions": list(entry.versions),
                    "reviewed_at": entry.reviewed_at,
                    "ingest": entry.ingest,
                    "url": entry.url,
                    "local_path": entry.local_path,
                    "revisions": record.get("revisions", 0),
                    "chunks": record.get("chunks", 0),
                    "ocr_pages": record.get("ocr_pages", 0),
                    "pages": record.get("pages", 0),
                    "withdrawn": entry.withdrawn,
                    "withdrawn_reason": entry.withdrawn_reason,
                    "superseded_by": entry.superseded_by,
                    "last_fetched_at": record.get("fetched_at", ""),
                }
            )
        return {
            "catalog_version": catalog.catalog_version,
            "collections": [
                {
                    "collection_id": item.collection_id,
                    "title": item.title,
                    "access": item.access,
                }
                for item in catalog.collections.values()
            ],
            "documents": items,
            "counts": {
                "documents": len(items),
                "ingested": sum(1 for item in items if item["revisions"]),
                "link_only": sum(1 for item in items if item["ingest"] == "link_only"),
            },
        }

    def fetch(
        self,
        *,
        document_ids: list[str] | None = None,
        source_id: str | None = None,
        topic: str | None = None,
        collection_id: str | None = None,
        limit: int | None = None,
        force: bool = False,
        rebuild: bool = True,
    ) -> dict[str, Any]:
        catalog = self.catalog()
        if topic is not None and topic not in TOPICS:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The topic filter is not supported.")
        catalog.require_collection(collection_id)
        if document_ids:
            selected = []
            for document_id in document_ids:
                entry = catalog.documents.get(document_id)
                if entry is None:
                    raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A requested document is not declared in the catalog.")
                selected.append(entry)
        else:
            selected = [
                entry
                for entry in catalog.documents_for(collection_id)
                if entry.ingest == "fetch"
                and (source_id is None or entry.source_id == source_id)
                and (topic is None or topic in entry.topics)
            ]
        if limit is not None:
            if limit < 1:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "limit must be positive.")
            selected = selected[:limit]
        if not selected:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "No catalog document matched this selection.")

        self._require_workspace()
        builder = self._builder()
        options = self.builder_options
        delay = max(0, int(options.get("fetch_delay_ms", 300))) / 1000.0
        started = time.perf_counter()
        with self.data.writer_lock():
            results: list[dict[str, Any]] = []
            for index, entry in enumerate(selected):
                if index and entry.url and delay:
                    time.sleep(delay)
                try:
                    results.append(
                        builder.ingest(
                            entry, options=options, default_workspace=self.workspace_id, force=force
                        ).as_dict()
                    )
                except WorkbenchError as exc:
                    results.append(
                        {
                            "document_id": entry.document_id,
                            "status": "failed",
                            "error_code": exc.code,
                            "error": exc.message,
                        }
                    )
            counts: dict[str, int] = {}
            for record in results:
                counts[str(record["status"])] = counts.get(str(record["status"]), 0) + 1
            generation = None
            if rebuild and (counts.get("parsed") or counts.get("unchanged")):
                generation = builder.rebuild(incremental=True, trigger="fetch")
        payload = {
            "job_id": "job_" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S") + "_" + f"{len(selected):02d}",
            "operation": "fetch",
            "started_at": utc_now(),
            "finished_at": utc_now(),
            "catalog_version": catalog.catalog_version,
            "requested": len(selected),
            "counts": counts,
            "documents": results,
            "generation": generation,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }
        record_job(self.data, payload)
        return payload

    def rebuild(self, *, incremental: bool = False) -> dict[str, Any]:
        builder = self._builder()
        return builder.rebuild(incremental=incremental, trigger="manual")

    def unlock(self, *, reason: str, older_than_seconds: int = 3600) -> dict[str, Any]:
        return self.data.force_unlock(reason=reason, older_than_seconds=older_than_seconds)

    def tombstone(self, *, document_id: str, reason: str, restore: bool = False) -> dict[str, Any]:
        catalog = self.catalog()
        entry = catalog.documents.get(document_id)
        if entry is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The document is not declared in the catalog.")
        if not reason.strip():
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A withdrawal reason is required.")
        if restore and entry.withdrawn:
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID,
                "A catalog-withdrawn document cannot be restored until the catalog entry is active.",
            )
        with self.data.writer_lock():
            tombstones = self.data.read_tombstones()
            if restore:
                if document_id not in tombstones:
                    raise WorkbenchError(
                        ErrorCode.ARGUMENT_INVALID,
                        "The document has no persisted tombstone to restore.",
                    )
                candidate_tombstones = dict(tombstones)
                candidate_tombstones.pop(document_id)
                try:
                    # Build and publish while the persisted deny is still in
                    # force. Only a verified candidate may release the denial.
                    generation = self._builder().rebuild(
                        incremental=True,
                        trigger="tombstone",
                        tombstones_override=candidate_tombstones,
                    )
                except WorkbenchError as exc:
                    raise WorkbenchError(
                        exc.code,
                        "The restore index could not be published; the document remains denied.",
                        details={"document_id": document_id, "deny_state": "tombstoned"},
                    ) from None
                try:
                    self.data.write_tombstones(candidate_tombstones)
                except WorkbenchError:
                    raise WorkbenchError(
                        ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                        "The restore index was published, but the persisted denial could not be released.",
                        details={"document_id": document_id, "deny_state": "tombstoned"},
                    ) from None
            else:
                tombstones[document_id] = reason.strip()[:500]
                self.data.write_tombstones(tombstones)
                try:
                    generation = self._builder().rebuild(
                        incremental=True,
                        trigger="tombstone",
                        tombstones_override=tombstones,
                    )
                except WorkbenchError as exc:
                    raise WorkbenchError(
                        exc.code,
                        "The index rebuild failed; the persisted tombstone keeps the document denied.",
                        details={"document_id": document_id, "deny_state": "tombstoned"},
                    ) from None
        return {
            "document_id": document_id,
            "status": "active" if restore else "tombstoned",
            "reason": "" if restore else reason.strip()[:500],
            "generation": generation,
        }

    def bench(
        self,
        *,
        queries_path: str,
        repeats: int = 5,
        synthetic_sizes: list[int] | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        return KnowledgeBenchmark(self).run(
            queries_path=queries_path, repeats=repeats, synthetic_sizes=synthetic_sizes, limit=limit,
        )

    def verify(self) -> dict[str, Any]:
        self.data.ensure()
        active = self.data.read_active()
        if not active:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "No published knowledge index is available.")
        relative = str(active.get("db_relative_path", ""))
        path = self.data.resolve(relative)
        verification = verify_generation(path)
        catalog = self.catalog()
        connection = open_read_only(path)
        try:
            revisions = [
                dict(row)
                for row in connection.execute(
                    "SELECT revision_id, document_id, raw_relative, normalized_relative, content_sha256, "
                    "fetched_at, doc_status FROM revisions ORDER BY document_id"
                ).fetchall()
            ]
            chunk_samples = [
                dict(row)
                for row in connection.execute(
                    "SELECT chunk_id, revision_id, body, char_start, char_end FROM chunks "
                    "ORDER BY document_id, ordinal"
                ).fetchall()
            ]
        finally:
            connection.close()
        raw_checks = 0
        raw_failures = []
        for revision in revisions:
            raw_relative = str(revision.get("raw_relative") or "")
            if not raw_relative:
                continue
            raw_path = self.data.resolve(raw_relative)
            if not raw_path.is_file():
                raw_failures.append({"revision_id": revision["revision_id"], "error": "raw snapshot missing"})
                continue
            digest = hashlib.sha256(raw_path.read_bytes()).hexdigest()
            raw_checks += 1
            if digest != revision["content_sha256"]:
                raw_failures.append({"revision_id": revision["revision_id"], "error": "raw hash mismatch"})
        text_failures = []
        sampled = 0
        for revision_id, records in _group_by(chunk_samples, "revision_id").items():
            document_path = next(self.data.normalized_dir.glob(f"*/{revision_id}/document.txt"), None)
            if document_path is None:
                continue
            document_text = document_path.read_text(encoding="utf-8")
            for record in (records[0], records[-1]):
                sampled += 1
                if document_text[record["char_start"] : record["char_end"]] != record["body"]:
                    text_failures.append(
                        {"chunk_id": record["chunk_id"], "error": "chunk text does not match its location"}
                    )
        report = {
            "generation_id": active.get("generation_id"),
            "index_revision": active.get("index_revision"),
            "db_relative_path": relative,
            "integrity": verification["integrity"],
            "fts_integrity": verification["fts_integrity"],
            "counts": {
                "documents": verification["documents"],
                "revisions": verification["revisions"],
                "chunks": verification["chunks"],
            },
            "raw_snapshots_checked": raw_checks,
            "raw_failures": raw_failures,
            "chunk_locations_sampled": sampled,
            "chunk_location_failures": text_failures,
            "catalog_documents": len(catalog.documents),
            "ok": not raw_failures and not text_failures and verification["integrity"] == "ok",
            "verified_at": utc_now(),
        }
        self._write_report("verify", report)
        return report

    # -- helpers ---------------------------------------------------------
    def _ingested_documents(self) -> dict[str, dict[str, Any]]:
        documents: dict[str, dict[str, Any]] = {}
        if not self.data.normalized_dir.is_dir():
            return documents
        for manifest_path in self.data.normalized_dir.glob("*/*/manifest.json"):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            document_id = str(manifest.get("document_id", ""))
            if not document_id:
                continue
            record = documents.setdefault(
                document_id,
                {"revisions": 0, "chunks": 0, "fetched_at": "", "ocr_pages": 0, "pages": 0},
            )
            record["revisions"] += 1
            record["chunks"] += int(manifest.get("counts", {}).get("chunks", 0) or 0)
            summary = manifest.get("extraction", {}).get("summary", {})
            record["ocr_pages"] += int(summary.get("ocr_pages", 0) or 0)
            record["pages"] += int(summary.get("pages", 0) or 0)
            fetched_at = str(manifest.get("fetched_at", ""))
            if fetched_at > str(record["fetched_at"]):
                record["fetched_at"] = fetched_at
        return documents

    def _mineru_status(self) -> dict[str, Any]:
        """Describe the optional MinerU backend without probing unless selected.

        The probe imports the isolated interpreter's packages and hashes the
        local model payload, so it runs only when ``pdf_backend`` actually
        selects MinerU. In every other mode this reports configuration shape
        only, which keeps the legacy status path untouched.
        """
        try:
            backend = pdf_backend(self.options)
        except WorkbenchError as exc:
            backend = "invalid"
            backend_error = exc.message
        else:
            backend_error = ""
        enabled = backend == "mineru"
        configured = {
            "python_configured": bool(str(self.options.get("pdf_python_executable", "") or "")),
            "site_packages": str(self.options.get("mineru_site_packages", "") or "") or None,
            "model_dir": str(self.options.get("mineru_model_dir", "") or "") or None,
            "model_manifest": str(self.options.get("mineru_model_manifest", "") or "") or None,
            "limits": {
                "timeout_seconds": int(self.options.get("mineru_timeout_seconds", 600)),
                "pdf_max_pages": int(self.options.get("pdf_max_pages", 400)),
                "max_ocr_pages": int(self.options.get("ocr_max_pages", 12)),
                **({"ocr_dpi": OCR_RENDER_DPI} if enabled else {}),
                "max_chars_per_page": int(self.options.get("ocr_max_chars_per_page", 8000)),
                "max_render_pixels": int(self.options.get("ocr_max_render_pixels", 40_000_000)),
            },
        }
        if not enabled:
            return {
                "enabled": False,
                "status": "disabled" if backend == "native" else "unavailable",
                "error": backend_error or None,
                "model_status": "disabled",
                "ocr_effective": False,
                "models": 0,
                "model_bytes": 0,
                **configured,
            }
        identity = self._mineru_identity()
        actual = identity.get("actual") if isinstance(identity.get("actual"), dict) else {}
        expected = identity.get("expected") if isinstance(identity.get("expected"), dict) else {}
        models = _model_summary(actual.get("models"))
        expected_models = _model_summary(expected.get("models"))
        return {
            "enabled": True,
            "status": identity.get("status"),
            "identity_sha": identity.get("sha"),
            "model_status": identity.get("model_status"),
            "ocr_effective": bool(identity.get("ocr_effective", False)),
            "error": identity.get("error") or None,
            "engine": "mineru",
            "engine_version": str(actual.get("engine_version", "")),
            "python_version": str(actual.get("python_version", "")),
            "dependencies": actual.get("dependencies") if isinstance(actual.get("dependencies"), dict) else {},
            "config": actual.get("config") if isinstance(actual.get("config"), dict) else {},
            "models": models["count"],
            "model_bytes": models["bytes"],
            "expected_models": expected_models["count"],
            "expected_model_bytes": expected_models["bytes"],
            **configured,
        }

    def _ocr_status(self) -> dict[str, Any]:
        enabled = bool(self.options.get("ocr_enabled", False))
        try:
            backend = pdf_backend(self.options)
        except WorkbenchError as exc:
            return {
                "enabled": enabled,
                "engine": "",
                "identity_status": "unavailable",
                "identity_error": exc.message,
            }
        if backend == "mineru":
            identity = self._mineru_identity()
            actual = identity.get("actual") if isinstance(identity.get("actual"), dict) else {}
            models = actual.get("models") if isinstance(actual.get("models"), list) else []
            return {
                "enabled": enabled,
                "engine": "mineru",
                "python_configured": bool(str(self.options.get("pdf_python_executable", "") or "")),
                "site_packages_configured": bool(str(self.options.get("mineru_site_packages", "") or "")),
                "model_manifest": str(self.options.get("mineru_model_manifest", "") or "") or None,
                "identity_status": identity.get("status"),
                "identity_sha": identity.get("sha"),
                "model_identity_sha": identity.get("sha"),
                "identity_error": identity.get("error") or None,
                "model_status": identity.get("model_status"),
                "ocr_effective": identity.get("ocr_effective", False),
                "models": _model_summary(models)["count"],
                "model_bytes": _model_summary(models)["bytes"],
                "engine_version": str(actual.get("engine_version", "")),
                "manifest_error": identity.get("error") or None,
                "limits": {
                    "dpi": OCR_RENDER_DPI,
                    "max_pages": int(self.options.get("ocr_max_pages", 12)),
                    "timeout_seconds": int(self.options.get("mineru_timeout_seconds", 600)),
                    "max_chars_per_page": int(self.options.get("ocr_max_chars_per_page", 8000)),
                    "pdf_max_pages": int(self.options.get("pdf_max_pages", 400)),
                    "max_render_pixels": int(self.options.get("ocr_max_render_pixels", 40_000_000)),
                },
            }
        python_path = str(self.options.get("ocr_python_executable", "") or "")
        site_path = str(self.options.get("ocr_site_packages", "") or "")
        manifest_relative = str(self.options.get("ocr_model_manifest", "") or "")
        manifest = None
        error = ""
        if manifest_relative:
            try:
                path = self.ctx.workspaces.resolve(
                    self._require_workspace(), manifest_relative, must_exist=True, must_be_file=True
                )
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (WorkbenchError, OSError, json.JSONDecodeError) as exc:
                error = getattr(exc, "message", "") or type(exc).__name__
        identity = self.builder_options["_ocr_identity"]
        return {
            "enabled": enabled,
            "engine": str(self.options.get("ocr_engine", "rapidocr")),
            "python_configured": bool(python_path) and Path(python_path).is_file(),
            "site_packages_configured": bool(site_path) and Path(site_path).is_dir(),
            "model_manifest": manifest_relative or None,
            "identity_status": identity.get("status"),
            "identity_sha": identity.get("sha"),
            "model_identity_sha": identity.get("sha"),
            "identity_error": identity.get("error"),
            "models": (manifest or {}).get("models", []),
            "engine_version": (manifest or {}).get("engine_version", ""),
            "manifest_error": error or None,
            "limits": {
                "dpi": int(self.options.get("ocr_dpi", 200)),
                "max_pages": int(self.options.get("ocr_max_pages", 12)),
                "timeout_seconds": int(self.options.get("ocr_timeout_seconds", 180)),
                "max_chars_per_page": int(self.options.get("ocr_max_chars_per_page", 8000)),
                "pdf_max_pages": int(self.options.get("pdf_max_pages", 400)),
                "max_render_pixels": int(self.options.get("ocr_max_render_pixels", 40_000_000)),
            },
        }

    def _last_job(self) -> dict[str, Any] | None:
        if not self.data.jobs_dir.is_dir():
            return None
        jobs = sorted(self.data.jobs_dir.glob("*.json"))
        if not jobs:
            return None
        try:
            payload = json.loads(jobs[-1].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return {
            "job_id": payload.get("job_id"),
            "operation": payload.get("operation"),
            "finished_at": payload.get("finished_at"),
            "counts": payload.get("counts", {}),
        }

    def _write_report(self, kind: str, payload: dict[str, Any], *, run_id: str | None = None) -> Path:
        try:
            self.data.ensure()
            report_id = run_id or uuid.uuid4().hex
            relative = f"knowledge/reports/{kind}-{report_id}.json"
            record = {**payload, "run_id": report_id, "report_path": relative}
            encoded = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8")
            return self.data.write_new_file(relative, encoded)
        except (OSError, WorkbenchError, TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
            raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "Could not save the Knowledge report.") from None


def _group_by(records: list[dict], key: str) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(str(record[key]), []).append(record)
    return grouped
