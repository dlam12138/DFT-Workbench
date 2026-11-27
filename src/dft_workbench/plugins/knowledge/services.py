"""Service layer: one implementation behind CLI, Python API and MCP."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import sqlite3
import stat
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope
from ...core.runtime import WORKBENCH_VERSION
from .bench import (
    SYNTHETIC_QUERIES,
    build_synthetic,
    evaluate_quality,
    label_sha256,
    load_queries_bytes,
    measure_latency,
    query_synthetic,
    rss_mb,
    safe_bench_response_index_observation,
)
from .build import Builder, pdf_backend, record_job
from .catalog import TOPICS, Catalog, load_catalog, load_vocabulary_file
from .chunking import CHUNKER_VERSION
from .mineru import OCR_RENDER_DPI, load_mineru_identity
from .parsers import _identity_matches
from .search import (
    DEFAULT_LIMIT,
    MAX_CANDIDATES,
    MAX_PER_DOCUMENT,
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
        if type(limit) is not int or not 1 <= limit <= 20:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation cutoff must be between 1 and 20.")
        if type(repeats) is not int or repeats < 1:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Benchmark repeats must be a positive integer.")
        if synthetic_sizes is not None and not isinstance(synthetic_sizes, list):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Synthetic tiers must be a list of sizes.")
        sizes = synthetic_sizes or []
        if (
            any(type(size) is not int or size < 1000 or size > 1_000_000 for size in sizes)
            or len(set(sizes)) != len(sizes)
        ):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Synthetic tier sizes must be unique integers in 1000..1000000.")

        workspace_id = self._require_workspace()
        query_file = self.ctx.workspaces.resolve(workspace_id, queries_path, must_exist=True, must_be_file=True)
        try:
            query_bytes = query_file.read_bytes()
        except OSError:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query file is unreadable.") from None
        cases = load_queries_bytes(query_bytes)
        service = self.search_service()
        run_id = uuid.uuid4().hex
        report_path = f"knowledge/reports/bench-{run_id}.json"
        started = time.perf_counter()
        identity: dict[str, Any] | None = None
        phase = "identity"
        failure_observation: dict[str, Any] | None = None
        quality: dict[str, Any] | None = None
        latency: dict[str, Any] | None = None
        synthetic: list[dict[str, Any]] = []

        def remember_failure_observation(observation: dict[str, Any]) -> None:
            nonlocal failure_observation
            failure_observation = observation

        try:
            try:
                identity = self._bench_identity(
                    queries_path=queries_path,
                    query_bytes=query_bytes,
                    cases=cases,
                    service=service,
                    cutoff=limit,
                )
            except Exception as exc:
                remember_failure_observation(
                    self._unavailable_bench_failure_observation(
                        phase=phase,
                        error_code=self._bench_failure_code(exc),
                        comparison="initial_identity_unavailable",
                        reason="initial benchmark identity could not be verified",
                    )
                )
                raise
            self._assert_bench_state(
                service,
                identity,
                phase=phase,
                on_failure=remember_failure_observation,
            )
            phase = "quality"

            def identity_check() -> None:
                self._assert_bench_state(
                    service,
                    identity,
                    phase=phase,
                    on_failure=remember_failure_observation,
                )

            expected_index = (
                identity["index"].get("generation_id"),
                identity["index"].get("index_revision"),
            )
            quality = evaluate_quality(service, cases, limit=limit, identity_check=identity_check)
            self._assert_bench_response_identity(
                quality,
                expected_index,
                phase=phase,
                on_failure=remember_failure_observation,
            )
            phase = "latency"
            latency = measure_latency(
                service,
                [case.query for case in cases],
                repeats=repeats,
                limit=limit,
                identity_check=identity_check,
            )
            self._assert_bench_response_identity(
                latency,
                expected_index,
                phase=phase,
                on_failure=remember_failure_observation,
            )
            phase = "synthetic"
            for size in sizes:
                scratch_relative = f"knowledge/reports/bench/{run_id}/synthetic-{size}.sqlite"
                scratch = self.data.path_for_write(scratch_relative, overwrite=False)
                built = build_synthetic(scratch, size, vocabulary_terms=service.vocabulary.cjk_segments)
                measured = query_synthetic(
                    scratch,
                    [case.query for case in cases] + list(SYNTHETIC_QUERIES),
                    repeats=3,
                    vocabulary_terms=service.vocabulary.cjk_segments,
                )
                synthetic.append(
                    {
                        "tier": size,
                        "synthetic": True,
                        "chunks": built["chunks"],
                        "db_mb": built["size_mb"],
                        "build_seconds": built["build_seconds"],
                        "build_rss_mb": built["rss_mb"],
                        "query_latency_ms": measured["latency_ms"],
                        "query_samples": measured["samples"],
                        "query_rss_mb": measured["rss_mb"],
                    }
                )
        except Exception as exc:
            failure_code = (
                exc.code
                if isinstance(exc, WorkbenchError)
                and exc.code in {item.value for item in ErrorCode}
                else ErrorCode.INTERNAL_ERROR.value
            )
            failed_report: dict[str, Any] = {
                "kind": "knowledge.bench",
                "run_id": run_id,
                "report_path": report_path,
                "run_status": "failed",
                "metric_version": "2.0",
                "created_at": utc_now(),
                "duration_seconds": round(time.perf_counter() - started, 2),
                "failure_phase": phase,
                "failure_code": failure_code,
                "identity": identity
                or {
                    "run_state": {
                        "status": "unavailable",
                        "unavailable_reason": "initial benchmark identity could not be verified",
                    }
                },
            }
            if failure_observation is not None:
                failed_report["failure_observation"] = failure_observation
            if quality is not None:
                failed_report["partial_quality"] = quality
            if latency is not None:
                failed_report["partial_latency"] = latency
            if synthetic:
                failed_report["completed_synthetic_tiers"] = [item["tier"] for item in synthetic]
            self._write_report("bench", failed_report, run_id=run_id)
            raise

        assert identity is not None
        phase = "report"
        try:
            index_identity = identity["index"]
            index_size = (
                {
                    "db_mb": index_identity.get("db_mb"),
                    "generation_id": index_identity.get("generation_id"),
                    "index_revision": index_identity.get("index_revision"),
                    "counts": index_identity.get("counts", {}),
                }
                if index_identity.get("generation_id") is not None
                else None
            )
            report = {
                "kind": "knowledge.bench",
                "run_id": run_id,
                "report_path": report_path,
                "run_status": "completed",
                "metric_version": "2.0",
                "created_at": utc_now(),
                "duration_seconds": round(time.perf_counter() - started, 2),
                "machine": {
                    "os": platform.platform(),
                    "python": platform.python_version(),
                    "sqlite": sqlite3.sqlite_version,
                    "cpu_count": __import__("os").cpu_count(),
                    "rss_mb": rss_mb(),
                },
                "identity": identity,
                "corpus": index_size,
                "quality": quality,
                "latency": latency,
                "synthetic": synthetic,
                "limits": [
                    "Quality metrics use the real annotated query set and the real corpus.",
                    "Synthetic tiers are performance-only, run-scoped, and never mixed into quality metrics.",
                    "This process measures local service latency; MCP/stdio overhead and LLM time are excluded.",
                    "Metric v2.0 uses answerable-only MRR and explicit answerable/no-answer/unlabelled denominators.",
                ],
            }
            self._assert_bench_state(
                service,
                identity,
                phase=phase,
                on_failure=remember_failure_observation,
            )
            self._write_report("bench", report, run_id=run_id)
        except Exception as exc:
            failure_code = (
                exc.code
                if isinstance(exc, WorkbenchError)
                and exc.code in {item.value for item in ErrorCode}
                else ErrorCode.INTERNAL_ERROR.value
            )
            failed_report = {
                "kind": "knowledge.bench",
                "run_id": run_id,
                "report_path": report_path,
                "run_status": "failed",
                "metric_version": "2.0",
                "created_at": utc_now(),
                "duration_seconds": round(time.perf_counter() - started, 2),
                "failure_phase": phase,
                "failure_code": failure_code,
                "identity": identity,
            }
            if failure_observation is not None:
                failed_report["failure_observation"] = failure_observation
            if quality is not None:
                failed_report["partial_quality"] = quality
            if latency is not None:
                failed_report["partial_latency"] = latency
            if synthetic:
                failed_report["completed_synthetic_tiers"] = [item["tier"] for item in synthetic]
            self._write_report("bench", failed_report, run_id=run_id)
            raise
        return report

    def _bench_runtime_state(self, service: SearchService) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Capture safe mutable identities that affect one benchmark run."""
        state: dict[str, Any] = {
            "status": "verified",
            "catalog_sha256": None,
            "index": {"status": "unavailable"},
            "withdrawal": {
                "status": "invalid_or_unreadable",
                "algorithm": "effective-denied-document-ids-sha256-v1",
                "persisted_count": None,
                "effective_denied_count": None,
                "effective_denied_ids_sha256": None,
            },
        }
        unavailable = False
        changed = False
        try:
            current_catalog = self.catalog()
        except (WorkbenchError, OSError):
            current_catalog = None
            unavailable = True
        if current_catalog is not None:
            catalog_sha256 = current_catalog.fingerprint
            if type(catalog_sha256) is str and catalog_sha256:
                state["catalog_sha256"] = catalog_sha256
                if catalog_sha256 != getattr(service.catalog, "fingerprint", None):
                    changed = True
            else:
                unavailable = True

        active, index_state = self._bench_active_state()
        state["index"] = index_state
        if index_state["status"] == "unavailable":
            unavailable = True

        if current_catalog is not None:
            withdrawal_state = self._bench_withdrawal_state(current_catalog)
            state["withdrawal"] = withdrawal_state
            if withdrawal_state["status"] == "changed":
                changed = True
            elif withdrawal_state["status"] == "invalid_or_unreadable":
                unavailable = True
        else:
            unavailable = True

        if changed:
            state["status"] = "changed"
        elif unavailable:
            state["status"] = "unavailable"
        return state, active

    def _bench_active_state(self) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        path = self.data.active_path
        try:
            before = path.stat()
        except FileNotFoundError:
            try:
                path.stat()
            except FileNotFoundError:
                return None, {
                    "status": "missing",
                    "generation_id": None,
                    "index_revision": None,
                    "db_relative_path_sha256": None,
                    "db_available": False,
                    "counts_sha256": None,
                }
            except OSError:
                pass
            return None, {"status": "unavailable"}
        except OSError:
            return None, {"status": "unavailable"}

        if not stat.S_ISREG(before.st_mode):
            return None, {"status": "unavailable"}
        try:
            active = self.data.read_active()
        except WorkbenchError:
            return None, {"status": "unavailable"}
        try:
            after = path.stat()
        except OSError:
            return None, {"status": "unavailable"}
        if not stat.S_ISREG(after.st_mode) or _same_file_state(before, after) is False or active is None:
            return None, {"status": "unavailable"}

        generation_id = active.get("generation_id")
        index_revision = active.get("index_revision")
        relative = active.get("db_relative_path")
        counts = active.get("counts")
        if (
            type(generation_id) is not str
            or not generation_id
            or type(index_revision) is not int
            or index_revision < 0
            or type(relative) is not str
            or not relative
            or type(counts) is not dict
        ):
            return None, {"status": "unavailable"}
        try:
            counts_bytes = json.dumps(
                counts, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode("ascii")
        except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
            return None, {"status": "unavailable"}
        try:
            database = self.data.resolve(relative, must_exist=True)
            db_available = database.is_file()
        except (OSError, WorkbenchError):
            db_available = False
        built_catalog_sha256 = active.get("catalog_fingerprint")
        if not _is_sha256(built_catalog_sha256):
            built_catalog_sha256 = None
        return active, {
            "status": "active",
            "generation_id": generation_id,
            "index_revision": index_revision,
            "db_relative_path_sha256": hashlib.sha256(relative.encode("utf-8", errors="surrogatepass")).hexdigest(),
            "db_available": db_available,
            "built_catalog_sha256": built_catalog_sha256,
            "counts_sha256": hashlib.sha256(counts_bytes).hexdigest(),
        }

    def _bench_withdrawal_state(self, catalog: Catalog) -> dict[str, Any]:
        path = self.data.tombstones_path

        def unverified(status: str, reason: str) -> dict[str, Any]:
            return {
                "status": status,
                "algorithm": "effective-denied-document-ids-sha256-v1",
                "persisted_count": None,
                "effective_denied_count": None,
                "effective_denied_ids_sha256": None,
                "unavailable_reason": reason,
            }

        try:
            before = path.stat()
        except FileNotFoundError:
            try:
                path.stat()
            except FileNotFoundError:
                source_status = "missing"
                persisted: dict[str, str] = {}
            except OSError:
                return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
            else:
                return unverified("changed", "withdrawal state changed during identity capture")
        except OSError:
            return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
        else:
            if not stat.S_ISREG(before.st_mode):
                return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
            try:
                persisted = self.data.read_tombstones()
            except FileNotFoundError:
                return unverified("changed", "withdrawal state changed during identity capture")
            except (OSError, WorkbenchError):
                return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
            try:
                after = path.stat()
            except FileNotFoundError:
                return unverified("changed", "withdrawal state changed during identity capture")
            except OSError:
                return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
            if not stat.S_ISREG(after.st_mode) or _same_file_state(before, after) is False:
                return unverified("changed", "withdrawal state changed during identity capture")
            source_status = "present"

        identity: dict[str, Any] = {
            "status": source_status,
            "algorithm": "effective-denied-document-ids-sha256-v1",
            "persisted_count": None,
            "effective_denied_count": None,
            "effective_denied_ids_sha256": None,
        }
        denied_ids = set(persisted)
        denied_ids.update(
            document_id for document_id, entry in catalog.documents.items() if entry.withdrawn
        )
        normalized = json.dumps(sorted(denied_ids), ensure_ascii=True, separators=(",", ":")).encode("ascii")
        identity.update(
            {
                "persisted_count": len(persisted),
                "effective_denied_count": len(denied_ids),
                "effective_denied_ids_sha256": hashlib.sha256(normalized).hexdigest(),
            }
        )
        return identity

    @staticmethod
    def _bench_failure_code(exc: Exception) -> str:
        if (
            isinstance(exc, WorkbenchError)
            and exc.code in {item.value for item in ErrorCode}
        ):
            return exc.code
        return ErrorCode.INTERNAL_ERROR.value

    @staticmethod
    def _unavailable_bench_failure_observation(
        *, phase: str, error_code: str, comparison: str, reason: str
    ) -> dict[str, Any]:
        return {
            "phase": phase,
            "status": "unavailable",
            "comparison": comparison,
            "error_code": error_code,
            "reason": reason,
            "run_state": {
                "status": "unavailable",
                "catalog_sha256": None,
                "index": {
                    "status": "unavailable",
                    "generation_id": None,
                    "index_revision": None,
                    "db_relative_path_sha256": None,
                    "db_available": None,
                    "built_catalog_sha256": None,
                    "counts_sha256": None,
                },
                "withdrawal": {
                    "status": "unavailable",
                    "algorithm": "effective-denied-document-ids-sha256-v1",
                    "persisted_count": None,
                    "effective_denied_count": None,
                    "effective_denied_ids_sha256": None,
                    "unavailable_reason": "runtime identity observation unavailable",
                },
            },
        }

    @staticmethod
    def _bench_failure_observation(
        *,
        phase: str,
        current: dict[str, Any],
        comparison: str,
        error_code: str,
        reason: str,
    ) -> dict[str, Any]:
        return {
            "phase": phase,
            "status": current["status"],
            "comparison": comparison,
            "error_code": error_code,
            "reason": reason,
            "run_state": current,
        }

    @staticmethod
    def _safe_bench_response_index_observation(observation: Any) -> dict[str, Any] | None:
        return safe_bench_response_index_observation(observation)

    def _assert_bench_response_identity(
        self,
        metrics: dict[str, Any],
        expected_index: tuple[Any, Any],
        *,
        phase: str,
        on_failure: Callable[[dict[str, Any]], None],
    ) -> None:
        raw_observations = metrics.get("index_observations")
        raw_invalid_count = metrics.pop("_invalid_index_observation_count", 0)
        invalid_count = (
            raw_invalid_count
            if type(raw_invalid_count) is int and raw_invalid_count >= 0
            else 1
        )
        mismatched_index: dict[str, Any] | None = None
        safe_observations: list[dict[str, Any]] = []
        if type(raw_observations) is not list:
            invalid_count = 1
        else:
            for raw_observation in raw_observations:
                observation = self._safe_bench_response_index_observation(raw_observation)
                if observation is None:
                    invalid_count += 1
                    safe_observations.append({"generation_id": None, "index_revision": None})
                    continue
                safe_observations.append(observation)
                if mismatched_index is None and (
                    observation["generation_id"], observation["index_revision"]
                ) != expected_index:
                    mismatched_index = observation
        metrics["index_observations"] = safe_observations

        invalid_detail_count = 0
        if "details" in metrics:
            raw_details = metrics["details"]
            safe_details: list[dict[str, Any]] = []
            if type(raw_details) is not list:
                invalid_detail_count = 1
            else:
                for raw_detail in raw_details:
                    if type(raw_detail) is not dict:
                        invalid_detail_count += 1
                        safe_details.append({"generation_id": None, "index_revision": None})
                        continue
                    detail = dict(raw_detail)
                    if "generation_id" in detail or "index_revision" in detail:
                        detail_identity = self._safe_bench_response_index_observation(detail)
                        if detail_identity is None:
                            invalid_detail_count += 1
                            detail["generation_id"] = None
                            detail["index_revision"] = None
                        else:
                            detail.update(detail_identity)
                    safe_details.append(detail)
            metrics["details"] = safe_details
        invalid_count = max(invalid_count, invalid_detail_count)

        if invalid_count:
            observation = {
                "source": "search_response",
                "phase": phase,
                "status": "unavailable",
                "comparison": "invalid_search_response_identity",
                "error_code": ErrorCode.KNOWLEDGE_INDEX_BUSY.value,
                "reason": "search response identity fields could not be safely verified",
                "observation_granularity": "stage_aggregate",
                "search_response_identity": {"generation_id": None, "index_revision": None},
                "run_state": None,
                "runtime_state_observation": "not_observed",
            }
        elif mismatched_index is not None:
            observation = {
                "source": "search_response",
                "phase": phase,
                "status": "mismatch",
                "comparison": "differs_from_initial_identity",
                "error_code": ErrorCode.KNOWLEDGE_INDEX_BUSY.value,
                "reason": "search response index identity differs from the initial benchmark identity",
                "observation_granularity": "stage_aggregate",
                "selection": "first_sorted_mismatch",
                "search_response_identity": mismatched_index,
                "run_state": None,
                "runtime_state_observation": "not_observed",
            }
        else:
            return

        on_failure(observation)
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_INDEX_BUSY,
            "The active knowledge index changed during the benchmark.",
        )

    def _assert_bench_state(
        self,
        service: SearchService,
        identity: dict[str, Any],
        *,
        phase: str = "identity",
        on_failure: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        expected = identity.get("run_state")
        try:
            current, _active = self._bench_runtime_state(service)
        except Exception as exc:
            if on_failure is not None:
                on_failure(
                    self._unavailable_bench_failure_observation(
                        phase=phase,
                        error_code=self._bench_failure_code(exc),
                        comparison="state_observation_unavailable",
                        reason="current benchmark identity could not be observed",
                    )
                )
            raise
        if current["status"] == "unavailable":
            if on_failure is not None:
                on_failure(
                    self._bench_failure_observation(
                        phase=phase,
                        current=current,
                        comparison="state_unavailable",
                        error_code=ErrorCode.KNOWLEDGE_SCHEMA_INVALID.value,
                        reason="current benchmark access identity is unavailable",
                    )
                )
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_SCHEMA_INVALID,
                "The benchmark access identity could not be verified.",
            )
        if current["status"] == "changed":
            if on_failure is not None:
                on_failure(
                    self._bench_failure_observation(
                        phase=phase,
                        current=current,
                        comparison="state_changed_during_capture",
                        error_code=ErrorCode.KNOWLEDGE_INDEX_BUSY.value,
                        reason="runtime state changed during benchmark observation",
                    )
                )
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_BUSY,
                "The active Knowledge index or withdrawal state changed during the benchmark.",
            )
        if current != expected:
            if on_failure is not None:
                on_failure(
                    self._bench_failure_observation(
                        phase=phase,
                        current=current,
                        comparison="differs_from_initial_identity",
                        error_code=ErrorCode.KNOWLEDGE_INDEX_BUSY.value,
                        reason="current benchmark identity differs from the initial identity",
                    )
                )
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_BUSY,
                "The active Knowledge index or withdrawal state changed during the benchmark.",
            )

    def _bench_identity(
        self,
        *,
        queries_path: str,
        query_bytes: bytes,
        cases,
        service: SearchService,
        cutoff: int,
    ) -> dict[str, Any]:
        unavailable: list[dict[str, str]] = []
        run_state, active = self._bench_runtime_state(service)
        catalog = service.catalog
        catalog_identity = {
            "catalog_version": catalog.catalog_version or None,
            "sha256": catalog.fingerprint or None,
        }
        if not catalog.catalog_version:
            unavailable.append({"field": "catalog.catalog_version", "reason": "catalog version unavailable"})
        if not catalog.fingerprint:
            unavailable.append({"field": "catalog.sha256", "reason": "catalog fingerprint unavailable"})

        vocabulary_payload = json.dumps(
            asdict(service.vocabulary), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        vocabulary_identity: dict[str, Any] = {
            "effective_sha256": hashlib.sha256(vocabulary_payload).hexdigest(),
            "strategy_version": service.vocabulary.strategy_version,
            "chunker_version": CHUNKER_VERSION,
        }
        vocabulary_path = str(self.options.get("vocabulary_path", "") or "").strip()
        if vocabulary_path:
            try:
                resolved_vocabulary = self.ctx.workspaces.resolve(
                    self._require_workspace(), vocabulary_path, must_exist=True, must_be_file=True
                )
                vocabulary_identity["source_sha256"] = hashlib.sha256(resolved_vocabulary.read_bytes()).hexdigest()
            except (OSError, WorkbenchError):
                vocabulary_identity["source_sha256"] = None
                unavailable.append(
                    {"field": "vocabulary.source_sha256", "reason": "configured vocabulary source unavailable"}
                )
        else:
            vocabulary_identity["source_sha256"] = None
            unavailable.append({"field": "vocabulary.source_sha256", "reason": "no vocabulary source configured"})

        index_identity: dict[str, Any] = {
            "generation_id": None,
            "index_revision": None,
            "revision_count": None,
            "revisions_sha256": None,
            "db_mb": None,
            "counts": None,
            "db_relative_path": None,
            "built_catalog_sha256": None,
        }
        if run_state["index"]["status"] == "unavailable":
            unavailable.append({"field": "index.active_pointer", "reason": "active pointer unavailable or invalid"})
        if run_state["withdrawal"]["status"] in {"invalid_or_unreadable", "changed"}:
            reason = (
                "withdrawal state changed while identity was captured"
                if run_state["withdrawal"]["status"] == "changed"
                else "withdrawal state is invalid or unreadable"
            )
            unavailable.append({"field": "withdrawal.state", "reason": reason})
        if run_state["status"] == "changed":
            unavailable.append(
                {"field": "runtime_state", "reason": "catalog, index, or withdrawal state changed while identity was captured"}
            )
        if active:
            generation_id = active.get("generation_id")
            index_revision = active.get("index_revision")
            index_identity["generation_id"] = generation_id if type(generation_id) is str else None
            index_identity["index_revision"] = index_revision if type(index_revision) is int else None
            index_identity["db_relative_path"] = active.get("db_relative_path")
            index_identity["counts"] = active.get("counts")
            built_catalog_sha256 = active.get("catalog_fingerprint")
            index_identity["built_catalog_sha256"] = built_catalog_sha256 if _is_sha256(built_catalog_sha256) else None
            if index_identity["built_catalog_sha256"] is None:
                unavailable.append({"field": "index.built_catalog_sha256", "reason": "active pointer has no catalog fingerprint"})
            if index_identity["generation_id"] is None:
                unavailable.append({"field": "index.generation_id", "reason": "active pointer has no generation id"})
            if index_identity["index_revision"] is None:
                unavailable.append({"field": "index.index_revision", "reason": "active pointer has no index revision"})
            try:
                index_path = self.data.resolve(str(active.get("db_relative_path", "")), must_exist=True)
                index_identity["db_mb"] = round(index_path.stat().st_size / (1024 * 1024), 3)
                connection = open_read_only(index_path)
                try:
                    revisions = [
                        {
                            "revision_id": row["revision_id"],
                            "document_id": row["document_id"],
                            "content_sha256": row["content_sha256"],
                            "text_sha256": row["text_sha256"],
                            "is_current": row["is_current"],
                        }
                        for row in connection.execute(
                            "SELECT revision_id, document_id, content_sha256, text_sha256, is_current "
                            "FROM revisions ORDER BY revision_id"
                        ).fetchall()
                    ]
                finally:
                    connection.close()
                revision_bytes = json.dumps(
                    revisions, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
                index_identity["revision_count"] = len(revisions)
                index_identity["revisions_sha256"] = hashlib.sha256(revision_bytes).hexdigest()
            except (OSError, sqlite3.Error, WorkbenchError, KeyError, TypeError, ValueError):
                unavailable.append(
                    {"field": "index.revisions_sha256", "reason": "immutable revision identity unavailable"}
                )
        else:
            unavailable.append({"field": "index.generation_id", "reason": "no active index pointer"})
            unavailable.append({"field": "index.index_revision", "reason": "no active index pointer"})
            unavailable.append({"field": "index.revisions_sha256", "reason": "no active index pointer"})

        root = Path(__file__).resolve().parents[4]
        source_paths = (
            "pyproject.toml",
            "src/dft_workbench/core/runtime.py",
            "src/dft_workbench/plugins/knowledge/bench.py",
            "src/dft_workbench/plugins/knowledge/services.py",
            "src/dft_workbench/plugins/knowledge/search.py",
            "src/dft_workbench/plugins/knowledge/chunking.py",
            "src/dft_workbench/plugins/knowledge/text.py",
            "src/dft_workbench/plugins/knowledge/store.py",
        )
        code_files: dict[str, str | None] = {}
        for relative in source_paths:
            try:
                code_files[relative] = hashlib.sha256((root / relative).read_bytes()).hexdigest()
            except OSError:
                code_files[relative] = None
                unavailable.append({"field": f"code.{relative}", "reason": "source identity unavailable"})

        return {
            "metric_version": "2.0",
            "query_set": {
                "workspace_relative_path": queries_path.replace("\\", "/"),
                "bytes_sha256": hashlib.sha256(query_bytes).hexdigest(),
                "labels_sha256": label_sha256(cases),
                "query_count": len(cases),
            },
            "catalog": catalog_identity,
            "index": index_identity,
            "vocabulary": vocabulary_identity,
            "ranking_policy": {
                "cutoff_k": cutoff,
                "default_limit": DEFAULT_LIMIT,
                "max_candidates": MAX_CANDIDATES,
                "max_per_document": MAX_PER_DOCUMENT,
                "implementation": "Knowledge SearchService ranking; exact implementation is bound by code file hashes.",
            },
            "code": {
                "package": "dft-workbench",
                "version": WORKBENCH_VERSION,
                "files_sha256": code_files,
            },
            "environment": {
                "python": platform.python_version(),
                "os": platform.platform(),
                "sqlite": sqlite3.sqlite_version,
            },
            "run_state": run_state,
            "unavailable_fields": unavailable,
        }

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


def _same_file_state(before, after) -> bool:
    return (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) == (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )


def _is_sha256(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _group_by(records: list[dict], key: str) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(str(record[key]), []).append(record)
    return grouped
