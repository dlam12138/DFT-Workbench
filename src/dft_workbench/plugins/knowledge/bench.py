"""Quality and performance measurements for the local corpus.

Quality numbers always come from the real, annotated query set. Synthetic
capacity tiers are built in a separate scratch database and are never mixed into
coverage or recall claims.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sqlite3
import statistics
import sys
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from .chunking import CHUNKER_VERSION
from .store import create_schema
from .text import STRATEGY_VERSION, tokenize

SYNTHETIC_QUERIES = (
    "ENCUT convergence cutoff energy",
    "ISMEAR SIGMA smearing total energy",
    "KPOINTS Brillouin-zone mesh",
    "截断能 收敛 测试",
    "展宽 参数 金属 体系",
    "费米能 能量 零点",
    "能带 路径 折叠",
    "离子 弛豫 收敛 判据",
    "态密度 空带 数目",
    "自旋 极化 计算",
)

SYNTHETIC_SENTENCES = (
    "The plane-wave cutoff ENCUT controls the basis set size and must be converged.",
    "Smearing with ISMEAR and SIGMA changes the total energy of a metallic system.",
    "The k-point mesh in KPOINTS determines the Brillouin-zone sampling density.",
    "截断能收敛测试需要逐步增加 ENCUT 并记录目标量的变化。",
    "展宽参数影响金属体系的总能量和态密度形状。",
    "费米能作为能量零点时必须在图注中明确说明参考来源。",
    "能带路径由高对称点组成，常规胞会出现能带折叠。",
    "离子弛豫是否收敛要看力和能量的判据，而不是只看任务是否结束。",
    "态密度的空带数目不足会导致高能区曲线截断。",
    "自旋极化计算需要分别输出自旋向上和自旋向下的结果。",
)


def safe_bench_response_index_observation(observation: Any) -> dict[str, Any] | None:
    """Return a bounded response identity or mark the response unavailable."""
    if type(observation) is not dict:
        return None
    generation_id = observation.get("generation_id")
    index_revision = observation.get("index_revision")
    if (
        type(generation_id) is not str
        or not generation_id
        or len(generation_id) > 128
        or not generation_id.isascii()
        or not generation_id[0].isalnum()
        or any(not (character.isalnum() or character in "._-") for character in generation_id)
        or type(index_revision) is not int
        or not 0 <= index_revision <= (2**63 - 1)
    ):
        return None
    return {"generation_id": generation_id, "index_revision": index_revision}


@dataclass
class QueryCase:
    query_id: str
    query: str
    language: str = "en"
    expect: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()
    no_answer: bool = False
    target_version: str | None = None
    topic: str | None = None
    notes: str = ""


def load_queries(path: Path) -> list[QueryCase]:
    try:
        raw = path.read_bytes()
    except OSError:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query file is unreadable.") from None
    return load_queries_bytes(raw)


def load_queries_bytes(raw: bytes) -> list[QueryCase]:
    try:
        payload = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query file is unreadable.") from None
    if not isinstance(payload, dict):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query file is malformed.")
    items = payload.get("queries")
    if not isinstance(items, list) or not items:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query file has no queries.")

    cases: list[QueryCase] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict) or type(item.get("query")) is not str:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "An evaluation query entry is malformed.")
        query_id = item.get("id", f"q{index:02d}")
        language = item.get("language", "en")
        expect = item.get("expect", [])
        forbidden = item.get("forbidden", [])
        no_answer = item.get("no_answer", False)
        target_version = item.get("target_version")
        topic = item.get("topic")
        notes = item.get("notes", "")
        if (
            type(query_id) is not str
            or not query_id.strip()
            or type(language) is not str
            or not language.strip()
            or not _is_string_list(expect)
            or not _is_string_list(forbidden)
            or type(no_answer) is not bool
            or (target_version is not None and (type(target_version) is not str or not target_version))
            or (topic is not None and (type(topic) is not str or not topic))
            or type(notes) is not str
        ):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "An evaluation query entry has invalid labels.")
        cases.append(
            QueryCase(
                query_id=query_id,
                query=item["query"],
                language=language,
                expect=tuple(expect),
                forbidden=tuple(forbidden),
                no_answer=no_answer,
                target_version=target_version,
                topic=topic,
                notes=notes,
            )
        )
    _validate_cases(cases)
    return cases


def _is_string_list(value: object) -> bool:
    return isinstance(value, list) and all(type(item) is str and bool(item) for item in value)


def _is_string_sequence(value: object) -> bool:
    return isinstance(value, (list, tuple)) and all(type(item) is str and bool(item) for item in value)


def _validate_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 20:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation cutoff must be between 1 and 20.")


def _validate_cases(cases: list[QueryCase] | tuple[QueryCase, ...]) -> dict[str, str]:
    if not isinstance(cases, (list, tuple)):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The evaluation query set is malformed.")
    ids: set[str] = set()
    groups: dict[str, str] = {}
    for case in cases:
        if not isinstance(case, QueryCase):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "An evaluation query entry is malformed.")
        if (
            type(case.query_id) is not str
            or not case.query_id.strip()
            or type(case.query) is not str
            or type(case.language) is not str
            or not case.language.strip()
            or not _is_string_sequence(case.expect)
            or not _is_string_sequence(case.forbidden)
            or type(case.no_answer) is not bool
            or (case.target_version is not None and (type(case.target_version) is not str or not case.target_version))
            or (case.topic is not None and (type(case.topic) is not str or not case.topic))
            or type(case.notes) is not str
        ):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "An evaluation query entry has invalid labels.")
        if case.query_id in ids:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Evaluation query ids must be unique.")
        ids.add(case.query_id)
        if case.no_answer and case.expect:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "No-answer queries cannot declare supporting documents.")
        if set(case.expect) & set(case.forbidden):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A document cannot be both expected and forbidden.")
        groups[case.query_id] = "answerable" if case.expect else "no_answer" if case.no_answer else "unlabelled"
    return groups


def label_sha256(cases: list[QueryCase] | tuple[QueryCase, ...]) -> str:
    _validate_cases(cases)
    labels = [
        {
            "id": case.query_id,
            "language": case.language,
            "topic": case.topic,
            "target_version": case.target_version,
            "expect": list(case.expect),
            "forbidden": list(case.forbidden),
            "no_answer": case.no_answer,
        }
        for case in cases
    ]
    canonical = json.dumps(labels, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _new_stats(cases: list[QueryCase] | tuple[QueryCase, ...], groups: dict[str, str]) -> dict[str, Any]:
    result: dict[str, Any] = {
        "queries": len(cases),
        "answerable_queries": 0,
        "no_answer_queries": 0,
        "unlabelled_queries": 0,
        "execution_errors": 0,
        "answerable_rr_sum": Fraction(0, 1),
        "answerable_hits": 0,
        "no_answer_successes": 0,
        "nonempty_responses": 0,
        "version_violations": 0,
        "forbidden_hits": 0,
    }
    for group in groups.values():
        result[f"{group}_queries"] += 1
    return result


def _summarize_stats(stats: dict[str, Any], cutoff: int) -> dict[str, Any]:
    answerable = stats["answerable_queries"]
    no_answer = stats["no_answer_queries"]
    queries = stats["queries"]
    mrr = round(float(stats["answerable_rr_sum"] / answerable), 4) if answerable else None
    hit_at_k = round(stats["answerable_hits"] / answerable, 4) if answerable else None
    hit_at_5 = hit_at_k if cutoff == 5 else None
    return {
        "queries": queries,
        "answerable_queries": answerable,
        "no_answer_queries": no_answer,
        "unlabelled_queries": stats["unlabelled_queries"],
        "scored_queries": answerable + no_answer,
        "unscored_queries": stats["unlabelled_queries"],
        "execution_errors": stats["execution_errors"],
        "group_denominators": {
            "answerable": answerable,
            "no_answer": no_answer,
            "unlabelled": stats["unlabelled_queries"],
        },
        "mrr_at_k_answerable": mrr,
        "hit_at_k_answerable": hit_at_k,
        "mrr_answerable": mrr,
        "hit_at_5_answerable": hit_at_5,
        "recall_at_5_answerable_deprecated": hit_at_5,
        "no_answer_successes": stats["no_answer_successes"],
        "no_answer_accuracy": (
            round(stats["no_answer_successes"] / no_answer, 4) if no_answer else None
        ),
        "hit_rate": round(stats["nonempty_responses"] / queries, 4) if queries else None,
        "version_violations": stats["version_violations"],
        "forbidden_hits": stats["forbidden_hits"],
    }


def evaluate_quality(
    service,
    cases: list[QueryCase],
    *,
    limit: int = 5,
    identity_check: Callable[[], None] | None = None,
) -> dict[str, Any]:
    _validate_limit(limit)
    groups = _validate_cases(cases)
    total_stats = _new_stats(cases, groups)
    language_stats: dict[str, dict[str, Any]] = {}
    topic_stats: dict[str | None, dict[str, Any]] = {}
    for case in cases:
        language_stats.setdefault(case.language, _new_stats([], {}))["queries"] += 1
        topic_stats.setdefault(case.topic, _new_stats([], {}))["queries"] += 1
        language_stats[case.language][f"{groups[case.query_id]}_queries"] += 1
        topic_stats[case.topic][f"{groups[case.query_id]}_queries"] += 1

    rows: list[dict[str, Any]] = []
    latencies: list[float] = []
    index_observations: set[tuple[str, int]] = set()
    for case in cases:
        group = groups[case.query_id]
        params: dict[str, Any] = {"query": case.query, "limit": limit}
        if case.target_version is not None:
            params["target_version"] = case.target_version
        if case.topic is not None:
            params["topic"] = case.topic
        started = time.perf_counter()
        try:
            result = service.search(params)
        except WorkbenchError as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000
            latencies.append(elapsed_ms)
            if identity_check is not None:
                identity_check()
            payload = None
            status = "error"
            error_code = exc.code
            data: dict[str, Any] = {"hits": []}
            is_error = True
        except Exception:
            if identity_check is not None:
                identity_check()
            raise
        else:
            elapsed_ms = (time.perf_counter() - started) * 1000
            latencies.append(elapsed_ms)
            if identity_check is not None:
                identity_check()
            payload = result.to_jsonable()
            status = payload["status"]
            is_error = status not in {"ok", "partial", "unknown"}
            if is_error:
                errors = payload.get("errors") or []
                error_code = errors[0]["code"] if errors else "SERVICE_ERROR"
                data = {"hits": []}
            else:
                error_code = None
                data = payload["data"]
                generation_id = data.get("generation_id")
                index_revision = data.get("index_revision")
                if type(generation_id) is str and type(index_revision) is int:
                    index_observations.add((generation_id, index_revision))

        hits = data["hits"]
        documents = [hit["document_id"] for hit in hits]
        ranked_documents = documents[:limit]
        rank = next(
            (position for position, document_id in enumerate(ranked_documents, start=1) if document_id in case.expect),
            None,
        ) if group == "answerable" and not is_error else None
        rr = Fraction(1, rank) if rank is not None else Fraction(0, 1)
        scored_hit = int(rank is not None) if group == "answerable" else None
        row_forbidden = sum(1 for document_id in documents if document_id in case.forbidden)
        row_version_violations = 0
        if case.target_version is not None and not is_error:
            row_version_violations = sum(
                1 for hit in hits if hit["applies_to"]["status"] == "incompatible"
            )

        selected_stats = [total_stats, language_stats[case.language], topic_stats[case.topic]]
        for stats in selected_stats:
            stats["execution_errors"] += int(is_error)
            stats["nonempty_responses"] += int(bool(hits))
            stats["forbidden_hits"] += row_forbidden
            stats["version_violations"] += row_version_violations
            if group == "answerable":
                stats["answerable_rr_sum"] += rr
                stats["answerable_hits"] += scored_hit or 0
            elif group == "no_answer":
                stats["no_answer_successes"] += int(status == "ok" and not hits)

        row: dict[str, Any] = {
            "id": case.query_id,
            "query": case.query,
            "language": case.language,
            "topic": case.topic,
            "group": group,
            "status": status,
            "latency_ms": round(elapsed_ms, 2),
            "expected": list(case.expect),
            "returned": documents,
            "rank": rank,
            "rr_at_k": round(float(rr), 4) if group == "answerable" else None,
            "mrr": round(float(rr), 4) if group == "answerable" else None,
            "hit_at_k": float(scored_hit) if scored_hit is not None else None,
            "hit_at_5": float(scored_hit) if scored_hit is not None and limit == 5 else None,
            "hit": bool(scored_hit) if scored_hit is not None else None,
            "returned_any": bool(hits),
            "forbidden_hits": row_forbidden,
            "no_answer_case": group == "no_answer",
            "match_mode": data.get("match_mode") if not is_error else None,
        }
        if is_error:
            row["error_code"] = error_code
        if not is_error and payload is not None:
            row["generation_id"] = data.get("generation_id")
            row["index_revision"] = data.get("index_revision")
        rows.append(row)

    metric_notes = {
        "mrr_at_k_answerable": "Mean reciprocal rank over answerable cases only; an expected search error scores zero and remains in the denominator.",
        "mrr_answerable": f"Compatibility alias of mrr_at_k_answerable at cutoff_k={limit}; metric v1 values are not directly comparable.",
        "hit_at_k_answerable": "Hit means any expected document_id occurs in the first cutoff_k returned chunk positions; chunks are not deduplicated.",
        "hit_at_5_answerable": (
            "Same as hit_at_k_answerable when cutoff_k is 5; null at other cutoffs."
        ),
        "recall_at_5_answerable_deprecated": "Deprecated compatibility alias; populated only when cutoff_k is 5.",
        "no_answer_accuracy": "Fraction of no-answer cases with a normal empty response; execution errors count as incorrect.",
        "unlabelled": "Unlabelled cases are reported but do not receive a quality score.",
        "hit_rate": "Non-empty search responses divided by all query cases; service errors are empty responses.",
    }
    return {
        "metric_version": "2.0",
        "cutoff_k": limit,
        **_summarize_stats(total_stats, limit),
        "metric_notes": metric_notes,
        "latency_ms": _percentiles(latencies),
        "groups": {
            "language": [
                {"language": language, **_summarize_stats(stats, limit)}
                for language, stats in sorted(language_stats.items())
            ],
            "topic": [
                {"topic": topic, **_summarize_stats(stats, limit)}
                for topic, stats in sorted(topic_stats.items(), key=lambda item: (item[0] is not None, item[0] or ""))
            ],
        },
        "index_observations": [
            {"generation_id": generation_id, "index_revision": index_revision}
            for generation_id, index_revision in sorted(index_observations)
        ],
        "details": rows,
    }


def measure_latency(
    service,
    queries: list[str],
    *,
    repeats: int = 5,
    limit: int = 5,
    identity_check: Callable[[], None] | None = None,
) -> dict[str, Any]:
    _validate_limit(limit)
    latencies: list[float] = []
    execution_errors = 0
    index_observations: set[tuple[str, int]] = set()
    invalid_index_observation_count = 0
    for _ in range(repeats):
        for query in queries:
            started = time.perf_counter()
            try:
                result = service.search({"query": query, "limit": limit})
            except WorkbenchError:
                elapsed_ms = (time.perf_counter() - started) * 1000
                latencies.append(elapsed_ms)
                execution_errors += 1
                if identity_check is not None:
                    identity_check()
            except Exception:
                if identity_check is not None:
                    identity_check()
                raise
            else:
                elapsed_ms = (time.perf_counter() - started) * 1000
                latencies.append(elapsed_ms)
                if identity_check is not None:
                    identity_check()
                payload = result.to_jsonable()
                if payload["status"] not in {"ok", "partial", "unknown"}:
                    execution_errors += 1
                else:
                    data = payload["data"]
                    observation = safe_bench_response_index_observation(data)
                    if observation is None:
                        invalid_index_observation_count += 1
                    else:
                        index_observations.add(
                            (observation["generation_id"], observation["index_revision"])
                        )
    return {
        "samples": len(latencies),
        "queries": len(queries),
        "repeats": repeats,
        "cutoff_k": limit,
        "execution_errors": execution_errors,
        "_invalid_index_observation_count": invalid_index_observation_count,
        "index_observations": [
            {"generation_id": generation_id, "index_revision": index_revision}
            for generation_id, index_revision in sorted(index_observations)
        ],
        "latency_ms": _percentiles(latencies),
    }


def _percentiles(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "p50": None, "p95": None, "p99": None, "max": None, "mean": None}
    ordered = sorted(values)

    def at(fraction: float) -> float:
        index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
        return round(ordered[index], 3)

    return {
        "min": round(ordered[0], 3),
        "p50": at(0.50),
        "p95": at(0.95),
        "p99": at(0.99),
        "max": round(ordered[-1], 3),
        "mean": round(statistics.fmean(ordered), 3),
    }


def rss_mb() -> float | None:
    """Current resident/working-set size of this process in MiB."""
    if sys.platform == "win32":

        class Counters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_uint32),
                ("PageFaultCount", ctypes.c_uint32),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        try:
            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(Counters), ctypes.c_uint32]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            process = kernel32.GetCurrentProcess()
            if not psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                return None
            return round(counters.WorkingSetSize / (1024 * 1024), 1)
        except (AttributeError, OSError, ValueError):
            return None

    if sys.platform == "linux":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024, 1)
        except (OSError, IndexError, ValueError):
            pass

    if os.name == "posix":
        try:
            import resource

            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            divisor = 1024 * 1024 if sys.platform == "darwin" else 1024
            return round(rss / divisor, 1)
        except (ImportError, OSError, ValueError):
            return None

    return None


def build_synthetic(path: Path, size: int, *, vocabulary_terms: tuple[str, ...] = ()) -> dict[str, Any]:
    """Build a scratch index of ``size`` chunks; performance evidence only."""
    try:
        with path.open("xb"):
            pass
    except FileExistsError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Synthetic benchmark output already exists.") from None
    started = time.perf_counter()
    connection = sqlite3.connect(path)
    try:
        create_schema(connection)
        connection.execute(
            "INSERT INTO documents(document_id, source_id, collection_id, kind, title, language, access, "
            "redistribution, topics, parameters, base_url) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            ("synthetic", "synthetic", "bench", "knowledge_card", "Synthetic corpus", "en", "public", "local_only", "[]", "[]", ""),
        )
        connection.execute(
            "INSERT INTO revisions(revision_id, document_id, source_id, collection_id, title, url, local_path, "
            "raw_relative, normalized_relative, content_sha256, text_sha256, byte_size, fetched_at, parser_name, "
            "parser_version, chunker_version, strategy_version, language, doc_status, tombstone_reason, is_current, "
            "version_status, versions, version_evidence, topics, source_type, http_status, reviewed_at, warnings) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "synthetic-revision",
                "synthetic",
                "synthetic",
                "bench",
                "Synthetic corpus",
                "",
                "",
                "",
                "",
                "0" * 64,
                "0" * 64,
                0,
                "2026-11-10T00:00:00+00:00",
                "synthetic",
                "1.0.0",
                CHUNKER_VERSION,
                STRATEGY_VERSION,
                "en",
                "active",
                "",
                1,
                "unknown",
                "[]",
                "",
                "[]",
                "knowledge_card",
                None,
                "",
                "[]",
            ),
        )
        batch: list[tuple] = []
        fts_batch: list[tuple] = []
        for index in range(size):
            sentence = SYNTHETIC_SENTENCES[index % len(SYNTHETIC_SENTENCES)]
            body = f"{sentence} Synthetic passage {index} keeps the text length comparable to real passages."
            search_text = " ".join(tokenize(body, vocabulary_terms))
            batch.append(
                (
                    f"ck_{index:024x}"[:27],
                    "synthetic-revision",
                    "synthetic",
                    "bench",
                    index,
                    "Synthetic",
                    "Synthetic",
                    body,
                    search_text,
                    0,
                    len(body),
                    None,
                    len(body),
                    "0" * 64,
                )
            )
            if len(batch) >= 2000:
                _flush_synthetic(connection, batch, fts_batch)
                batch, fts_batch = [], []
        _flush_synthetic(connection, batch, fts_batch)
        connection.commit()
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("PRAGMA journal_mode = DELETE")
    finally:
        connection.close()
    elapsed = time.perf_counter() - started
    return {
        "chunks": size,
        "path": str(path),
        "size_mb": round(path.stat().st_size / (1024 * 1024), 2) if path.is_file() else None,
        "build_seconds": round(elapsed, 2),
        "rss_mb": rss_mb(),
    }


def _flush_synthetic(connection: sqlite3.Connection, batch: list[tuple], _fts_batch: list[tuple]) -> None:
    if not batch:
        return
    last_rowid = connection.execute("SELECT COALESCE(MAX(rowid), 0) FROM chunks").fetchone()[0]
    connection.executemany(
        "INSERT OR IGNORE INTO chunks(chunk_id, revision_id, document_id, collection_id, ordinal, heading, "
        "section_path, body, search_text, char_start, char_end, page, char_count, body_sha256) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        batch,
    )
    rows = connection.execute(
        "SELECT rowid, search_text FROM chunks WHERE rowid > ?", (last_rowid,)
    ).fetchall()
    connection.executemany("INSERT INTO chunks_fts(rowid, search_text) VALUES(?, ?)", rows)


def query_synthetic(path: Path, queries: list[str], *, repeats: int = 3, vocabulary_terms: tuple[str, ...] = ()) -> dict[str, Any]:
    from .search import match_expression
    from .text import query_terms

    connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    latencies: list[float] = []
    try:
        for _ in range(repeats):
            for query in queries:
                ascii_terms, cjk_terms = query_terms(query, vocabulary_terms)
                expression = match_expression(ascii_terms, cjk_terms)
                if not expression:
                    continue
                started = time.perf_counter()
                connection.execute(
                    "SELECT c.chunk_id FROM chunks_fts JOIN chunks c ON c.rowid = chunks_fts.rowid "
                    "WHERE chunks_fts MATCH ? ORDER BY bm25(chunks_fts) LIMIT 5",
                    (expression,),
                ).fetchall()
                latencies.append((time.perf_counter() - started) * 1000)
    finally:
        connection.close()
    return {"samples": len(latencies), "latency_ms": _percentiles(latencies), "rss_mb": rss_mb()}


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
