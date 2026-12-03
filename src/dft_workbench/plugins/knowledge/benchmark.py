"""Run local knowledge evaluation and bind reports to the observed inputs."""

from __future__ import annotations

import hashlib
import json
import platform
import sqlite3
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...core.errors import ErrorCode, WorkbenchError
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
from .benchmark_state import capture_active_state, capture_withdrawal_state, is_sha256
from .chunking import CHUNKER_VERSION
from .search import (
    DEFAULT_LIMIT,
    MAX_CANDIDATES,
    MAX_PER_DOCUMENT,
    SearchService,
)
from .store import open_read_only, utc_now

if TYPE_CHECKING:
    from .services import KnowledgeService


class KnowledgeBenchmark:
    def __init__(self, maintenance: KnowledgeService) -> None:
        self.maintenance = maintenance
        self.data = maintenance.data

    def run(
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

        workspace_id = self.maintenance._require_workspace()
        query_file = self.maintenance.ctx.workspaces.resolve(workspace_id, queries_path, must_exist=True, must_be_file=True)
        try:
            query_bytes = query_file.read_bytes()
        except OSError:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query file is unreadable.") from None
        cases = load_queries_bytes(query_bytes)
        service = self.maintenance.search_service()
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
            self.maintenance._write_report("bench", failed_report, run_id=run_id)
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
            self.maintenance._write_report("bench", report, run_id=run_id)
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
            self.maintenance._write_report("bench", failed_report, run_id=run_id)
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
            current_catalog = self.maintenance.catalog()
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

        active, index_state = capture_active_state(self.data)
        state["index"] = index_state
        if index_state["status"] == "unavailable":
            unavailable = True

        if current_catalog is not None:
            withdrawal_state = capture_withdrawal_state(self.data, current_catalog)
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
        vocabulary_path = str(self.maintenance.options.get("vocabulary_path", "") or "").strip()
        if vocabulary_path:
            try:
                resolved_vocabulary = self.maintenance.ctx.workspaces.resolve(
                    self.maintenance._require_workspace(), vocabulary_path, must_exist=True, must_be_file=True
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
            index_identity["built_catalog_sha256"] = built_catalog_sha256 if is_sha256(built_catalog_sha256) else None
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
            "src/dft_workbench/plugins/knowledge/benchmark.py",
            "src/dft_workbench/plugins/knowledge/benchmark_state.py",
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
