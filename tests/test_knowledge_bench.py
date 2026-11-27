from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.models import ResultEnvelope, Status
from dft_workbench.plugins.knowledge import services as knowledge_services
from dft_workbench.plugins.knowledge.bench import (
    QueryCase,
    build_synthetic,
    evaluate_quality,
    label_sha256,
    load_queries_bytes,
    measure_latency,
)
from dft_workbench.plugins.knowledge.catalog import load_catalog
from dft_workbench.plugins.knowledge.services import KnowledgeService
from dft_workbench.plugins.knowledge.store import POINTER_SCHEMA_VERSION, DataRoot, create_schema, set_meta
from dft_workbench.plugins.knowledge.text import empty_vocabulary


@dataclass
class _Catalog:
    catalog_version: str = "synthetic-catalog-v1"
    fingerprint: str = "a" * 64


class _FakeSearch:
    def __init__(self, responses: dict[str, Any], *, generation_id: str = "generation-test", revision: int = 7) -> None:
        self.responses = responses
        self.generation_id = generation_id
        self.revision = revision
        self.calls: list[dict[str, Any]] = []
        self.catalog = _Catalog()
        self.vocabulary = empty_vocabulary()

    def search(self, params: dict[str, Any]) -> ResultEnvelope:
        self.calls.append(dict(params))
        value = self.responses.get(params["query"], [])
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, ResultEnvelope):
            return value
        status = "ok"
        document_ids = value
        if isinstance(value, tuple):
            status, document_ids = value
        data = {
            "hits": [{"document_id": document_id} for document_id in document_ids],
            "match_mode": "synthetic",
            "generation_id": self.generation_id,
            "index_revision": self.revision,
        }
        return ResultEnvelope(command="knowledge.search", status=Status(status), data=data)


def _case(
    query_id: str,
    *,
    expect: tuple[str, ...] = (),
    no_answer: bool = False,
    language: str = "en",
    topic: str | None = "scf",
) -> QueryCase:
    return QueryCase(
        query_id=query_id,
        query=query_id,
        language=language,
        expect=expect,
        no_answer=no_answer,
        topic=topic,
    )


def test_frozen_nine_case_oracle_uses_answerable_only_fraction_denominator() -> None:
    cases = [
        _case("A1", expect=("doc-a",)),
        _case("A2", expect=("primary", "alternate"), language="zh", topic="bands"),
        _case("A3", expect=("doc-miss",)),
        _case("A4", expect=("doc-error",)),
        _case("N1", no_answer=True, language="zh", topic="bands"),
        _case("N2", no_answer=True),
        _case("N3", no_answer=True),
        _case("U1"),
        _case("U2", language="zh", topic="bands"),
    ]
    search = _FakeSearch(
        {
            "A1": ["doc-a"],
            "A2": ["other-1", "other-2", "alternate"],
            "A3": ["other-1", "other-2"],
            "A4": WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed"),
            "N1": [],
            "N2": ["not-a-refusal"],
            "N3": WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed"),
            "U1": [],
            "U2": WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed"),
        }
    )

    result = evaluate_quality(search, cases, limit=5)

    expected_mrr = (Fraction(1, 1) + Fraction(1, 3)) / 4
    assert expected_mrr == Fraction(1, 3)
    assert result["metric_version"] == "2.0"
    assert result["cutoff_k"] == 5
    assert (result["answerable_queries"], result["no_answer_queries"], result["unlabelled_queries"]) == (4, 3, 2)
    assert result["scored_queries"] == 7
    assert result["unscored_queries"] == 2
    assert result["execution_errors"] == 3
    assert result["group_denominators"] == {"answerable": 4, "no_answer": 3, "unlabelled": 2}
    assert result["mrr_at_k_answerable"] == round(float(expected_mrr), 4) == 0.3333
    assert result["mrr_answerable"] == result["mrr_at_k_answerable"]
    assert result["hit_at_k_answerable"] == result["hit_at_5_answerable"] == 0.5
    assert result["recall_at_5_answerable_deprecated"] == 0.5
    assert result["no_answer_accuracy"] == round(1 / 3, 4) == 0.3333
    rows = {row["id"]: row for row in result["details"]}
    assert rows["A2"]["rank"] == 3
    assert rows["A2"]["rr_at_k"] == round(float(Fraction(1, 3)), 4)
    assert rows["A4"]["group"] == "answerable" and rows["A4"]["rr_at_k"] == 0.0
    assert rows["A4"]["status"] == "error" and rows["A4"]["error_code"] == ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE
    for query_id in ("N1", "N2", "N3", "U1", "U2"):
        assert rows[query_id]["rr_at_k"] is None
        assert rows[query_id]["hit_at_k"] is None
        assert rows[query_id]["hit"] is None
        assert {"id", "language", "topic", "group", "status", "latency_ms"} <= rows[query_id].keys()
    assert rows["N2"]["status"] == "ok" and rows["N2"]["returned_any"] is True
    assert rows["N2"]["hit"] is None
    assert rows["N3"]["status"] == "error"
    language_groups = {row["language"]: row for row in result["groups"]["language"]}
    assert language_groups["en"]["group_denominators"] == {"answerable": 3, "no_answer": 2, "unlabelled": 1}
    assert language_groups["en"]["execution_errors"] == 2
    assert language_groups["zh"]["group_denominators"] == {"answerable": 1, "no_answer": 1, "unlabelled": 1}
    assert language_groups["zh"]["execution_errors"] == 1
    topic_groups = {row["topic"]: row for row in result["groups"]["topic"]}
    assert topic_groups["bands"]["group_denominators"] == {"answerable": 1, "no_answer": 1, "unlabelled": 1}
    assert topic_groups["bands"]["execution_errors"] == 1
    assert topic_groups["scf"]["group_denominators"] == {"answerable": 3, "no_answer": 2, "unlabelled": 1}
    assert topic_groups["scf"]["execution_errors"] == 2
    assert len(search.calls) == 9
    assert all(call["limit"] == 5 for call in search.calls)
    assert Fraction(1, 1) + Fraction(1, 3) == Fraction(4, 3)
    assert Fraction(4, 3) / 4 == Fraction(1, 3)


def test_prevalidates_complete_query_set_before_search() -> None:
    valid = _case("same", expect=("doc",))
    invalid_sets = [
        [valid, _case("same")],
        [_case("bad-no-answer", expect=("doc",), no_answer=True)],
        [QueryCase("bad-bool", "q", expect=("doc",), no_answer=1)],
        [QueryCase("bad-expect", "q", expect=(1,))],
        [QueryCase("bad-forbidden", "q", forbidden="doc")],
        [QueryCase("bad-overlap", "q", expect=("doc",), forbidden=("doc",))],
        [QueryCase("bad-language", "q", language=1)],
    ]
    for cases in invalid_sets:
        search = _FakeSearch({})
        with pytest.raises(WorkbenchError) as exc_info:
            evaluate_quality(search, cases)
        assert exc_info.value.code == ErrorCode.ARGUMENT_INVALID
        assert search.calls == []

    search = _FakeSearch({})
    with pytest.raises(WorkbenchError) as exc_info:
        evaluate_quality(search, [valid], limit=21)
    assert exc_info.value.code == ErrorCode.ARGUMENT_INVALID
    assert search.calls == []


def test_answerable_mrr_is_invariant_to_no_answer_and_unlabelled_counts() -> None:
    answerable_and_no_answer = [_case("A1", expect=("doc-a",)), _case("N1", no_answer=True)]
    base = evaluate_quality(_FakeSearch({"A1": ["doc-a"], "N1": []}), answerable_and_no_answer)
    expanded = evaluate_quality(
        _FakeSearch({"A1": ["doc-a"], "N1": [], "N2": ["wrong"], "U1": [], "U2": WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed")}),
        answerable_and_no_answer + [_case("N2", no_answer=True), _case("U1"), _case("U2")],
    )
    assert base["mrr_at_k_answerable"] == expanded["mrr_at_k_answerable"] == 1.0
    assert base["hit_at_k_answerable"] == expanded["hit_at_k_answerable"] == 1.0

def test_query_loader_rejects_coercion_duplicate_ids_conflicts_and_empty_sets() -> None:
    cases = load_queries_bytes(b'[[queries]]\nquery="q"\nexpect=["doc"]\n')
    assert cases[0].query_id == "q01"
    for raw in (
        b'[[queries]]\nid="x"\nquery="q"\nno_answer=1\n',
        b'[[queries]]\nid="x"\nquery="q"\nexpect=[1]\n',
        b'[[queries]]\nid="x"\nquery="q"\nexpect=["doc"]\nno_answer=true\n',
        b'[[queries]]\nid="x"\nquery="q"\n[[queries]]\nid="x"\nquery="q2"\n',
        b'queries=[]\n',
    ):
        with pytest.raises(WorkbenchError) as exc_info:
            load_queries_bytes(raw)
        assert exc_info.value.code == ErrorCode.ARGUMENT_INVALID


def test_failure_envelope_is_counted_without_dropping_group_denominator() -> None:
    failed = ResultEnvelope.failure(
        "knowledge.search",
        status=Status.INVALID,
        code=ErrorCode.KNOWLEDGE_QUERY_INVALID,
        message="fixed",
    )
    result = evaluate_quality(
        _FakeSearch({"failed": failed, "ok": ["doc"]}),
        [_case("failed", expect=("doc",)), _case("ok", expect=("doc",))],
    )
    assert result["answerable_queries"] == 2
    assert result["execution_errors"] == 1
    assert result["mrr_at_k_answerable"] == 0.5
    assert result["details"][0]["error_code"] == ErrorCode.KNOWLEDGE_QUERY_INVALID

def test_cutoff_positions_alternatives_duplicates_partial_and_unknown_statuses() -> None:
    cases = [
        _case("rank2", expect=("a", "alt")),
        _case("rank5", expect=("target",)),
        _case("rank6", expect=("sixth",)),
        _case("duplicate", expect=("alt",)),
        _case("partial", expect=("partial-doc",)),
        _case("unknown", expect=("unknown-doc",)),
    ]
    search = _FakeSearch(
        {
            "rank2": ["x", "alt", "a"],
            "rank5": ["x1", "x2", "x3", "x4", "target"],
            "rank6": ["x1", "x2", "x3", "x4", "x5", "sixth"],
            "duplicate": ["x", "alt", "alt", "alt"],
            "partial": ("partial", ["partial-doc"]),
            "unknown": ("unknown", ["unknown-doc"]),
        }
    )
    result = evaluate_quality(search, cases, limit=5)
    rows = {row["id"]: row for row in result["details"]}
    assert rows["rank2"]["rank"] == 2
    assert rows["rank5"]["rank"] == 5
    assert rows["rank6"]["rank"] is None
    assert rows["duplicate"]["rank"] == 2
    assert rows["partial"]["status"] == "partial" and rows["partial"]["rank"] == 1
    assert rows["unknown"]["status"] == "unknown" and rows["unknown"]["rank"] == 1
    assert result["index_observations"] == [{"generation_id": "generation-test", "index_revision": 7}]


def test_empty_all_no_answer_and_unlabelled_nulls_and_non_five_aliases() -> None:
    empty = evaluate_quality(_FakeSearch({}), [], limit=5)
    assert empty["queries"] == 0
    assert empty["hit_rate"] is None
    assert empty["mrr_at_k_answerable"] is None
    assert empty["hit_at_k_answerable"] is None
    assert empty["hit_at_5_answerable"] is None
    assert empty["recall_at_5_answerable_deprecated"] is None
    assert empty["no_answer_accuracy"] is None
    assert empty["groups"] == {"language": [], "topic": []}

    no_answer_cases = [_case("N1", no_answer=True), _case("N2", no_answer=True)]
    no_answer = evaluate_quality(_FakeSearch({"N1": [], "N2": ["doc"]}), no_answer_cases)
    assert no_answer["mrr_at_k_answerable"] is None
    assert no_answer["hit_at_k_answerable"] is None
    assert no_answer["hit_at_5_answerable"] is None
    assert no_answer["no_answer_accuracy"] == 0.5
    answerable_only = evaluate_quality(_FakeSearch({"A": ["doc"]}), [_case("A", expect=("doc",))])
    assert answerable_only["mrr_at_k_answerable"] == 1.0
    assert answerable_only["no_answer_accuracy"] is None
    assert all(row["rr_at_k"] is None and row["hit_at_k"] is None for row in no_answer["details"])
    partial_no_answer = evaluate_quality(
        _FakeSearch({"N": ("partial", [])}), [_case("N", no_answer=True)]
    )
    assert partial_no_answer["no_answer_successes"] == 0
    assert partial_no_answer["no_answer_accuracy"] == 0.0

    unlabelled = evaluate_quality(_FakeSearch({"U1": [], "U2": []}), [_case("U1"), _case("U2")])
    assert unlabelled["answerable_queries"] == 0
    assert unlabelled["unscored_queries"] == 2
    assert unlabelled["no_answer_accuracy"] is None

    k2 = evaluate_quality(_FakeSearch({"a": ["other", "doc"], "n": [], "u": []}), [
        _case("a", expect=("doc",)), _case("n", no_answer=True), _case("u")
    ], limit=2)
    assert k2["cutoff_k"] == 2
    assert k2["mrr_at_k_answerable"] == k2["mrr_answerable"] == 0.5
    assert k2["hit_at_k_answerable"] == 1.0
    assert k2["hit_at_5_answerable"] is None
    assert k2["recall_at_5_answerable_deprecated"] is None
    assert k2["details"][0]["hit_at_5"] is None


def test_expected_search_errors_are_counted_in_latency_with_the_same_cutoff() -> None:
    search = _FakeSearch({
        "q1": WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed"),
        "q2": ["doc"],
    })
    result = measure_latency(search, ["q1", "q2"], repeats=2, limit=3)
    assert result["samples"] == 4
    assert result["execution_errors"] == 2
    assert result["_invalid_index_observation_count"] == 0
    assert result["cutoff_k"] == 3
    assert [call["limit"] for call in search.calls] == [3, 3, 3, 3]


@pytest.mark.parametrize(
    ("identity", "canary"),
    [
        ({}, None),
        ({"generation_id": "generation-test"}, None),
        ({"generation_id": ["GENERATION_TYPE_CANARY"], "index_revision": 7}, "GENERATION_TYPE_CANARY"),
        ({"generation_id": "generation-test", "index_revision": True}, None),
        ({"generation_id": "generation-test", "index_revision": "REVISION_TYPE_CANARY"}, "REVISION_TYPE_CANARY"),
        ({"generation_id": "C:/synthetic/TOKEN_CANARY\nBODY_CANARY", "index_revision": 7}, "TOKEN_CANARY"),
        ({"generation_id": "generation-test", "index_revision": -1}, None),
        ({"generation_id": "generation-test", "index_revision": 2**63}, None),
    ],
)
def test_measure_latency_preserves_invalid_identity_count_without_raw_values(
    identity: dict[str, Any], canary: str | None
) -> None:
    data = {"hits": [], "match_mode": "synthetic", **identity}
    result = ResultEnvelope(command="knowledge.search", status=Status.OK, data=data)
    search = _FakeSearch({"q": result})

    measured = measure_latency(search, ["q"], repeats=2)
    serialized = json.dumps(measured, ensure_ascii=True, sort_keys=True)

    assert measured["samples"] == 2
    assert measured["_invalid_index_observation_count"] == 2
    assert measured["index_observations"] == []
    if canary is not None:
        assert canary not in serialized


def test_measure_latency_keeps_valid_identity_observable() -> None:
    search = _FakeSearch({"q": ["doc"]}, generation_id="generation-safe", revision=9)

    measured = measure_latency(search, ["q"], repeats=2)

    assert measured["_invalid_index_observation_count"] == 0
    assert measured["index_observations"] == [
        {"generation_id": "generation-safe", "index_revision": 9}
    ]


def test_unexpected_evaluator_error_propagates_without_becoming_a_search_error() -> None:
    search = _FakeSearch({"bug": TypeError("evaluator bug")})
    with pytest.raises(TypeError, match="evaluator bug"):
        evaluate_quality(search, [_case("bug", expect=("doc",))])


class _FakeWorkspaces:
    def __init__(self, root: Path) -> None:
        self.root = root

    def resolve(self, workspace_id: str, relative: str, **_kwargs: Any) -> Path:
        assert workspace_id == "test"
        return self.root / relative


class _FakeConfig:
    def __init__(self, root: Path) -> None:
        self.root = root

    def plugin_options(self, plugin: str) -> dict[str, Any]:
        assert plugin == "knowledge"
        return {
            "workspace_id": "test",
            "catalog_path": "catalog/sources.toml",
            "vocabulary_path": "catalog/vocabulary.toml",
        }


class _BenchHarness:
    def __init__(self, root: Path) -> None:
        self.workspace = root / "workspace"
        self.workspace.mkdir(parents=True)
        (self.workspace / "catalog").mkdir()
        (self.workspace / "catalog" / "vocabulary.toml").write_text(
            'schema_version = "1.0"\nstrategy_version = "cjk-seg-v1"\n', encoding="utf-8"
        )
        (self.workspace / "catalog" / "sources.toml").write_text(
            '''schema_version = "1.0"
catalog_version = "synthetic-catalog-v1"

[collections.synthetic]
title = "Synthetic corpus"

[sources.synthetic]
title = "Synthetic source"
kind = "knowledge_card"
collection = "synthetic"

[[documents]]
id = "doc-a"
source_id = "synthetic"
title = "Synthetic document"
local_path = "docs/synthetic.md"

[[documents]]
id = "doc-withdrawn"
source_id = "synthetic"
title = "Synthetic withdrawn document"
local_path = "docs/withdrawn.md"
withdrawn = true
withdrawn_reason = "synthetic catalog withdrawal"
''',
            encoding="utf-8",
        )
        self.output = root / "output"
        self.output.mkdir()
        self.context = SimpleNamespace(
            config=_FakeConfig(self.workspace),
            workspaces=_FakeWorkspaces(self.workspace),
            output_root=self.output,
        )
        self.service = KnowledgeService(self.context)
        self.search = _FakeSearch({"answer": ["doc-a"], "no-answer": []}, generation_id="generation-test", revision=7)
        self.search.catalog = load_catalog(self.workspace / "catalog" / "sources.toml")
        self.service.search_service = lambda: self.search
        self.query_file = self.workspace / "queries.toml"
        self.query_file.write_bytes(
            b'[[queries]]\nid="a"\nquery="answer"\nexpect=["doc-a"]\nlanguage="en"\ntopic="scf"\n'
            b'[[queries]]\nid="n"\nquery="no-answer"\nno_answer=true\nlanguage="zh"\ntopic="bands"\n'
        )
        data = self.service.data
        generation = data.generations_dir / "generation-test"
        generation.mkdir(parents=True)
        self.index_file = generation / "knowledge.sqlite"
        connection = sqlite3.connect(self.index_file)
        try:
            create_schema(connection)
            set_meta(connection, {"schema_version": "1.2", "generation_id": "generation-test"})
            connection.commit()
            connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            connection.execute("PRAGMA journal_mode = DELETE")
        finally:
            connection.close()
        data.publish({
            "schema_version": POINTER_SCHEMA_VERSION,
            "generation_id": "generation-test",
            "index_revision": 7,
            "db_relative_path": "knowledge/generations/generation-test/knowledge.sqlite",
            "counts": {"chunks": 0},
            "catalog_fingerprint": self.search.catalog.fingerprint,
        })


def _identity_for(harness: _BenchHarness) -> dict[str, Any]:
    query_bytes = harness.query_file.read_bytes()
    cases = load_queries_bytes(query_bytes)
    return harness.service._bench_identity(
        queries_path="queries.toml",
        query_bytes=query_bytes,
        cases=cases,
        service=harness.search,
        cutoff=5,
    )


def test_bench_reports_bind_inputs_and_write_unique_files_without_overwrite(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    index_hash_before = hashlib.sha256(harness.index_file.read_bytes()).hexdigest()
    first = harness.service.bench(queries_path="queries.toml", repeats=1, limit=5)
    first_path = harness.output / first["report_path"]
    first_bytes = first_path.read_bytes()
    record = json.loads(first_bytes)
    assert record["run_status"] == "completed"
    assert record["run_id"] == first["run_id"]
    assert record["report_path"] == first["report_path"]
    assert record["identity"]["query_set"]["bytes_sha256"] == hashlib.sha256(harness.query_file.read_bytes()).hexdigest()
    cases = load_queries_bytes(harness.query_file.read_bytes())
    assert record["identity"]["query_set"]["labels_sha256"] == label_sha256(cases)
    assert record["identity"]["catalog"]["sha256"] == harness.search.catalog.fingerprint
    assert record["identity"]["index"]["generation_id"] == "generation-test"
    assert record["identity"]["index"]["index_revision"] == 7
    assert record["identity"]["index"]["built_catalog_sha256"] == harness.search.catalog.fingerprint
    assert record["identity"]["index"]["revision_count"] == 0
    assert record["identity"]["index"]["revisions_sha256"]
    assert record["identity"]["run_state"]["status"] == "verified"
    assert record["identity"]["run_state"]["withdrawal"]["status"] == "missing"
    assert record["identity"]["run_state"]["withdrawal"]["effective_denied_count"] == 1
    assert record["identity"]["vocabulary"]["effective_sha256"]
    assert record["identity"]["code"]["version"]
    source_hashes = record["identity"]["code"]["files_sha256"]
    repo_root = Path(__file__).resolve().parents[1]
    for relative in (
        "src/dft_workbench/core/runtime.py",
        "src/dft_workbench/plugins/knowledge/bench.py",
        "src/dft_workbench/plugins/knowledge/services.py",
    ):
        assert source_hashes[relative] == hashlib.sha256((repo_root / relative).read_bytes()).hexdigest()
    assert record["quality"]["metric_version"] == "2.0"
    assert record["latency"]["cutoff_k"] == record["quality"]["cutoff_k"] == 5
    assert record["quality"]["groups"]["language"]
    assert record["quality"]["groups"]["topic"]

    second = harness.service.bench(queries_path="queries.toml", repeats=1, limit=5)
    second_path = harness.output / second["report_path"]
    assert first_path != second_path
    assert second_path.exists()
    assert first_path.read_bytes() == first_bytes
    assert hashlib.sha256(harness.index_file.read_bytes()).hexdigest() == index_hash_before


def test_report_writer_uses_exclusive_create_for_repeated_run_id(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    run_id = "f" * 32
    first = harness.service._write_report("bench", {"run_status": "completed"}, run_id=run_id)
    before = first.read_bytes()
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service._write_report("bench", {"run_status": "failed"}, run_id=run_id)
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    assert first.read_bytes() == before
    assert json.loads(before)["run_id"] == run_id


def test_report_writer_maps_directory_and_serialization_failures_to_fixed_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _BenchHarness(tmp_path)

    def fail_ensure() -> None:
        raise OSError("REPORT_PATH_CANARY synthetic/private")

    monkeypatch.setattr(harness.service.data, "ensure", fail_ensure)
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service._write_report("bench", {"run_status": "failed"}, run_id="a" * 32)
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    assert "REPORT_PATH_CANARY" not in exc_info.value.message
    assert "synthetic/private" not in exc_info.value.message

    monkeypatch.undo()
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service._write_report("verify", {"not_json": object()}, run_id="b" * 32)
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    assert "object at" not in exc_info.value.message


@pytest.mark.parametrize("operation", ["bench", "verify"])
def test_direct_report_callers_map_write_failure_to_fixed_error(
    operation: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _BenchHarness(tmp_path)
    canary = "DIRECT_REPORT_WRITE_CANARY synthetic/private"

    def fail_write(self: DataRoot, relative: str, payload: bytes) -> Path:
        raise OSError(canary)

    monkeypatch.setattr(DataRoot, "write_new_file", fail_write)

    with pytest.raises(WorkbenchError) as exc_info:
        if operation == "bench":
            harness.service.bench(queries_path="queries.toml", repeats=1)
        else:
            harness.service.verify()

    assert exc_info.value.code == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    assert canary not in exc_info.value.message
    assert "synthetic/private" not in exc_info.value.message
    assert not list((harness.output / "knowledge" / "reports").glob("*.json"))


def test_withdrawal_identity_distinguishes_missing_empty_and_effective_denies(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    missing = _identity_for(harness)
    missing_state = missing["run_state"]["withdrawal"]
    assert missing_state["status"] == "missing"
    assert missing_state["persisted_count"] == 0
    assert missing_state["effective_denied_count"] == 1

    tombstones = harness.service.data.tombstones_path
    tombstones.parent.mkdir(parents=True, exist_ok=True)
    tombstones.write_text("{}", encoding="utf-8")
    empty = _identity_for(harness)
    empty_state = empty["run_state"]["withdrawal"]
    assert empty_state["status"] == "present"
    assert empty_state["persisted_count"] == 0
    assert empty_state["effective_denied_ids_sha256"] == missing_state["effective_denied_ids_sha256"]

    tombstones.write_text('{"doc-extra":"WITHDRAWAL_REASON_CANARY"}', encoding="utf-8")
    denied = _identity_for(harness)
    denied_state = denied["run_state"]["withdrawal"]
    assert denied["catalog"] == empty["catalog"]
    assert denied["index"] == empty["index"]
    assert denied_state["status"] == "present"
    assert denied_state["persisted_count"] == 1
    assert denied_state["effective_denied_count"] == 2
    assert denied_state["effective_denied_ids_sha256"] != empty_state["effective_denied_ids_sha256"]
    assert "WITHDRAWAL_REASON_CANARY" not in json.dumps(denied, sort_keys=True)

    report = harness.service.bench(queries_path="queries.toml", repeats=1)
    report_path = harness.output / report["report_path"]
    report_bytes = report_path.read_bytes()
    record = json.loads(report_bytes)
    assert record["run_status"] == "completed"
    assert record["identity"]["run_state"]["withdrawal"] == denied_state
    assert b"WITHDRAWAL_REASON_CANARY" not in report_bytes


@pytest.mark.parametrize("changed_state", ["active-index", "withdrawal"])
def test_bench_fails_if_state_changes_on_expected_search_error(
    changed_state: str, tmp_path: Path
) -> None:
    harness = _BenchHarness(tmp_path)
    original = harness.search

    class _SwitchingSearch:
        catalog = original.catalog
        vocabulary = original.vocabulary

        def __init__(self) -> None:
            self.calls = 0

        def search(self, params: dict[str, Any]) -> ResultEnvelope:
            self.calls += 1
            if self.calls == 1:
                return original.search(params)
            if changed_state == "active-index":
                harness.service.data.publish(
                    {
                        "schema_version": POINTER_SCHEMA_VERSION,
                        "generation_id": "generation-new",
                        "index_revision": 8,
                        "db_relative_path": "knowledge/generations/generation-new/knowledge.sqlite",
                        "counts": {"chunks": 1},
                        "catalog_fingerprint": original.catalog.fingerprint,
                    }
                )
            else:
                tombstones = harness.service.data.tombstones_path
                tombstones.parent.mkdir(parents=True, exist_ok=True)
                tombstones.write_text('{"doc-extra":"DENY_REASON_CANARY"}', encoding="utf-8")
            raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "synthetic expected search failure")

    switching = _SwitchingSearch()
    harness.service.search_service = lambda: switching
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    assert record["run_status"] == "failed"
    assert record["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert record["failure_phase"] == "quality"
    observation = record["failure_observation"]
    assert observation["phase"] == "quality"
    assert observation["error_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["status"] == "verified"
    if changed_state == "active-index":
        assert record["identity"]["index"]["generation_id"] == "generation-test"
        assert observation["run_state"]["index"]["generation_id"] == "generation-new"
    else:
        initial = record["identity"]["run_state"]["withdrawal"]
        current = observation["run_state"]["withdrawal"]
        assert initial["status"] == "missing"
        assert initial["effective_denied_ids_sha256"] is not None
        assert current["status"] == "present"
        assert current["persisted_count"] == 1
        assert current["effective_denied_ids_sha256"] != initial["effective_denied_ids_sha256"]
    assert b"DENY_REASON_CANARY" not in report_bytes


def test_bench_failure_report_preserves_mid_quality_changed_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _BenchHarness(tmp_path)
    path = harness.service.data.tombstones_path
    original_stat = Path.stat
    original_search = harness.search.search
    search_completed = False
    injected = False
    exception_canary = "MID_QUALITY_CREATE_CANARY /synthetic/private"
    reason_canary = "MID_QUALITY_REASON_CANARY"

    def search_then_arm(params: dict[str, Any]) -> ResultEnvelope:
        nonlocal search_completed
        result = original_search(params)
        search_completed = True
        return result

    def create_during_capture(self: Path, *args: Any, **kwargs: Any):
        nonlocal injected
        if self == path and search_completed and not injected:
            injected = True
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"doc-extra": reason_canary}), encoding="utf-8")
            raise FileNotFoundError(exception_canary)
        return original_stat(self, *args, **kwargs)

    harness.search.search = search_then_arm
    monkeypatch.setattr(Path, "stat", create_during_capture)
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert injected is True
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    initial = record["identity"]["run_state"]["withdrawal"]
    observation = record["failure_observation"]
    withdrawal = observation["run_state"]["withdrawal"]
    assert record["run_status"] == "failed"
    assert record["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert record["failure_phase"] == "quality"
    assert initial["status"] == "missing"
    assert initial["effective_denied_ids_sha256"] is not None
    assert observation["phase"] == "quality"
    assert observation["status"] == "changed"
    assert observation["comparison"] == "state_changed_during_capture"
    assert observation["error_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert withdrawal["status"] == "changed"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "withdrawal state changed during identity capture"
    assert exception_canary.encode() not in report_bytes
    assert reason_canary.encode() not in report_bytes


def test_bench_failure_report_preserves_mid_quality_unreadable_observation(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    path = harness.service.data.tombstones_path
    original_search = harness.search.search
    reason_canary = "MID_QUALITY_INVALID_CANARY"
    injected = False

    def write_invalid_then_search(params: dict[str, Any]) -> ResultEnvelope:
        nonlocal injected
        if not injected:
            injected = True
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{{malformed {reason_canary}}}", encoding="utf-8")
        return original_search(params)

    harness.search.search = write_invalid_then_search
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert exc_info.value.code == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    initial = record["identity"]["run_state"]["withdrawal"]
    observation = record["failure_observation"]
    withdrawal = observation["run_state"]["withdrawal"]
    assert record["failure_phase"] == "quality"
    assert record["failure_code"] == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    assert initial["status"] == "missing"
    assert initial["effective_denied_ids_sha256"] is not None
    assert observation["phase"] == "quality"
    assert observation["status"] == "unavailable"
    assert observation["comparison"] == "state_unavailable"
    assert observation["error_code"] == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    assert withdrawal["status"] == "invalid_or_unreadable"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "withdrawal state is invalid or unreadable"
    assert reason_canary.encode() not in report_bytes


def test_bench_failure_report_preserves_latency_identity_observation(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    original_search = harness.search.search
    path = harness.service.data.tombstones_path
    calls = 0
    reason_canary = "LATENCY_WITHDRAWAL_CANARY"

    def change_during_latency(params: dict[str, Any]) -> ResultEnvelope:
        nonlocal calls
        calls += 1
        result = original_search(params)
        if calls == 3:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"doc-extra": reason_canary}), encoding="utf-8")
        return result

    harness.search.search = change_during_latency
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert calls == 3  # two quality searches, then the first latency sample
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    record = json.loads(reports[0].read_bytes())
    observation = record["failure_observation"]
    assert record["failure_phase"] == "latency"
    assert record["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert observation["phase"] == "latency"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["run_state"]["withdrawal"]["status"] == "present"
    assert observation["run_state"]["withdrawal"]["persisted_count"] == 1
    assert reason_canary.encode() not in reports[0].read_bytes()


def test_bench_failure_observation_is_null_safe_when_recapture_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _BenchHarness(tmp_path)
    original_capture = harness.service._bench_runtime_state
    calls = 0
    canary = "STATE_RECAPTURE_EXCEPTION_CANARY /synthetic/private"

    def fail_after_quality_search(service):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise OSError(canary)
        return original_capture(service)

    monkeypatch.setattr(harness.service, "_bench_runtime_state", fail_after_quality_search)
    with pytest.raises(OSError):
        harness.service.bench(queries_path="queries.toml", repeats=1)

    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    observation = record["failure_observation"]
    assert record["failure_phase"] == "quality"
    assert record["failure_code"] == ErrorCode.INTERNAL_ERROR
    assert observation == {
        "phase": "quality",
        "status": "unavailable",
        "comparison": "state_observation_unavailable",
        "error_code": ErrorCode.INTERNAL_ERROR,
        "reason": "current benchmark identity could not be observed",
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
    assert canary.encode() not in report_bytes


def test_bench_initial_identity_exception_records_only_fixed_unavailable_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _BenchHarness(tmp_path)
    canary = "INITIAL_IDENTITY_EXCEPTION_CANARY /synthetic/private"

    def fail_identity(**_kwargs: Any) -> dict[str, Any]:
        raise OSError(canary)

    monkeypatch.setattr(harness.service, "_bench_identity", fail_identity)
    with pytest.raises(OSError):
        harness.service.bench(queries_path="queries.toml", repeats=1)

    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    observation = record["failure_observation"]
    assert record["failure_phase"] == "identity"
    assert record["failure_code"] == ErrorCode.INTERNAL_ERROR
    assert observation["phase"] == "identity"
    assert observation["status"] == "unavailable"
    assert observation["comparison"] == "initial_identity_unavailable"
    assert observation["error_code"] == ErrorCode.INTERNAL_ERROR
    assert observation["reason"] == "initial benchmark identity could not be verified"
    assert observation["run_state"]["catalog_sha256"] is None
    assert observation["run_state"]["index"]["generation_id"] is None
    assert observation["run_state"]["index"]["index_revision"] is None
    withdrawal = observation["run_state"]["withdrawal"]
    assert withdrawal["status"] == "unavailable"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "runtime identity observation unavailable"
    assert canary.encode() not in report_bytes


def test_failure_observations_are_isolated_across_interleaved_bench_calls(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    original_search = harness.search.search
    in_nested_run = False
    nested_result: dict[str, Any] | None = None
    reason_canary = "INTERLEAVED_WITHDRAWAL_REASON_CANARY"

    def interleave_nested_run(params: dict[str, Any]) -> ResultEnvelope:
        nonlocal in_nested_run, nested_result
        if not in_nested_run:
            in_nested_run = True
            nested_result = harness.service.bench(queries_path="queries.toml", repeats=1)
            path = harness.service.data.tombstones_path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"doc-extra": reason_canary}), encoding="utf-8")
        return original_search(params)

    harness.search.search = interleave_nested_run
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert nested_result is not None and nested_result["run_status"] == "completed"
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    reports = [
        json.loads(path.read_bytes())
        for path in (harness.output / "knowledge" / "reports").glob("bench-*.json")
    ]
    assert len(reports) == 2
    completed = next(record for record in reports if record["run_status"] == "completed")
    failed = next(record for record in reports if record["run_status"] == "failed")
    assert "failure_observation" not in completed
    assert failed["failure_observation"]["phase"] == "quality"
    assert failed["failure_observation"]["comparison"] == "differs_from_initial_identity"
    assert reason_canary not in json.dumps(reports)


def test_bench_fails_when_state_changes_after_last_search_before_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    harness = _BenchHarness(tmp_path)
    original_utc_now = knowledge_services.utc_now
    changed = False

    def switch_before_report_timestamp() -> str:
        nonlocal changed
        if not changed:
            harness.service.data.publish(
                {
                    "schema_version": POINTER_SCHEMA_VERSION,
                    "generation_id": "generation-late",
                    "index_revision": 9,
                    "db_relative_path": "knowledge/generations/generation-late/knowledge.sqlite",
                    "counts": {"chunks": 0},
                    "catalog_fingerprint": harness.search.catalog.fingerprint,
                }
            )
            changed = True
        return original_utc_now()

    monkeypatch.setattr(knowledge_services, "utc_now", switch_before_report_timestamp)
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)
    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    record = json.loads(reports[0].read_bytes())
    assert record["run_status"] == "failed"
    assert record["failure_phase"] == "report"
    assert record["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    observation = record["failure_observation"]
    assert observation["phase"] == "report"
    assert observation["status"] == "verified"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["run_state"]["index"]["generation_id"] == "generation-late"


def test_stable_expected_search_errors_stay_in_metric_denominators(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    harness.search.responses["answer"] = WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed")
    harness.search.responses["no-answer"] = WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed")

    report = harness.service.bench(queries_path="queries.toml", repeats=1)

    assert report["run_status"] == "completed"
    assert report["quality"]["answerable_queries"] == 1
    assert report["quality"]["no_answer_queries"] == 1
    assert report["quality"]["execution_errors"] == 2
    assert report["quality"]["mrr_at_k_answerable"] == 0.0
    assert "failure_observation" not in report


def test_search_response_identity_mismatch_is_recorded_at_quality_without_latency(
    tmp_path: Path,
) -> None:
    harness = _BenchHarness(tmp_path)
    harness.search.generation_id = "generation-intermediate"
    harness.search.revision = 8
    active_before = harness.service.data.active_path.read_bytes()

    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    report = json.loads(report_bytes)
    assert report["run_status"] == "failed"
    assert report["failure_phase"] == "quality"
    assert report["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert report["identity"]["index"]["generation_id"] == "generation-test"
    assert report["identity"]["index"]["index_revision"] == 7
    assert report["partial_quality"]["index_observations"] == [
        {"generation_id": "generation-intermediate", "index_revision": 8}
    ]
    assert "partial_latency" not in report
    observation = report["failure_observation"]
    assert observation == {
        "source": "search_response",
        "phase": "quality",
        "status": "mismatch",
        "comparison": "differs_from_initial_identity",
        "error_code": ErrorCode.KNOWLEDGE_INDEX_BUSY,
        "reason": "search response index identity differs from the initial benchmark identity",
        "observation_granularity": "stage_aggregate",
        "selection": "first_sorted_mismatch",
        "search_response_identity": {"generation_id": "generation-intermediate", "index_revision": 8},
        "run_state": None,
        "runtime_state_observation": "not_observed",
    }
    assert len(harness.search.calls) == 2
    assert harness.service.data.active_path.read_bytes() == active_before
    assert json.loads(report_bytes) == report


def test_search_response_identity_mismatch_is_recorded_at_latency(
    tmp_path: Path,
) -> None:
    harness = _BenchHarness(tmp_path)
    original_search = harness.search.search
    calls = 0

    def change_after_quality(params: dict[str, Any]) -> ResultEnvelope:
        nonlocal calls
        calls += 1
        if calls > 2:
            harness.search.generation_id = "generation-latency"
            harness.search.revision = 9
        return original_search(params)

    harness.search.search = change_after_quality
    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    report_path = next((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    assert report["run_status"] == "failed"
    assert report["failure_phase"] == "latency"
    assert report["partial_quality"]["index_observations"] == [
        {"generation_id": "generation-test", "index_revision": 7}
    ]
    assert report["partial_latency"]["index_observations"] == [
        {"generation_id": "generation-latency", "index_revision": 9}
    ]
    observation = report["failure_observation"]
    assert observation["source"] == "search_response"
    assert observation["phase"] == "latency"
    assert observation["status"] == "mismatch"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["search_response_identity"] == {
        "generation_id": "generation-latency",
        "index_revision": 9,
    }
    assert observation["run_state"] is None
    assert observation["runtime_state_observation"] == "not_observed"
    assert calls == 4
    assert json.loads(report_bytes) == report


def test_invalid_search_response_identity_is_null_and_does_not_leak(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    canary = "RESPONSE_ID_CANARY /synthetic/private\n"
    harness.search.generation_id = canary
    harness.search.revision = 8

    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert exc_info.value.code == ErrorCode.KNOWLEDGE_INDEX_BUSY
    report_path = next((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    assert report["failure_phase"] == "quality"
    assert report["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert report["partial_quality"]["index_observations"] == [
        {"generation_id": None, "index_revision": None}
    ]
    observation = report["failure_observation"]
    assert observation["source"] == "search_response"
    assert observation["phase"] == "quality"
    assert observation["status"] == "unavailable"
    assert observation["comparison"] == "invalid_search_response_identity"
    assert observation["search_response_identity"] == {"generation_id": None, "index_revision": None}
    assert observation["run_state"] is None
    assert canary.encode() not in report_bytes
    assert "RESPONSE_ID_CANARY" not in report_bytes.decode("utf-8", errors="strict")
    assert "/synthetic/private" not in report_bytes.decode("utf-8", errors="strict")
    assert all(
        row.get("generation_id") is None and row.get("index_revision") is None
        for row in report["partial_quality"]["details"]
    )
    assert KnowledgeService._safe_bench_response_index_observation(
        {"generation_id": ["generation-test"], "index_revision": 7}
    ) is None
    assert KnowledgeService._safe_bench_response_index_observation(
        {"generation_id": "generation-test", "index_revision": True}
    ) is None


def test_invalid_withdrawal_state_fails_with_null_identity_and_fixed_reason(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    path = harness.service.data.tombstones_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{malformed withdrawal canary}", encoding="utf-8")

    with pytest.raises(WorkbenchError) as exc_info:
        harness.service.bench(queries_path="queries.toml", repeats=1)

    assert exc_info.value.code == ErrorCode.KNOWLEDGE_SCHEMA_INVALID
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    withdrawal = record["identity"]["run_state"]["withdrawal"]
    assert record["run_status"] == "failed"
    assert withdrawal["status"] == "invalid_or_unreadable"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "withdrawal state is invalid or unreadable"
    observation = record["failure_observation"]
    assert observation["phase"] == "identity"
    assert observation["status"] == "unavailable"
    assert observation["comparison"] == "state_unavailable"
    assert observation["run_state"]["withdrawal"] == withdrawal
    assert b"malformed withdrawal canary" not in report_bytes

def test_withdrawal_identity_marks_missing_to_created_observation_as_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _BenchHarness(tmp_path)
    path = harness.service.data.tombstones_path
    original_stat = Path.stat
    injected = False
    exception_canary = "WITHDRAWAL_CREATE_EXCEPTION_CANARY /synthetic/private"
    reason_canary = "WITHDRAWAL_CREATE_REASON_CANARY"

    def create_between_missing_checks(self: Path, *args: Any, **kwargs: Any):
        nonlocal injected
        if self == path and not injected:
            injected = True
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"doc-extra": reason_canary}), encoding="utf-8")
            raise FileNotFoundError(exception_canary)
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", create_between_missing_checks)
    identity = _identity_for(harness)

    assert injected is True
    assert path.is_file()
    withdrawal = identity["run_state"]["withdrawal"]
    assert identity["run_state"]["status"] == "changed"
    assert withdrawal["status"] == "changed"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "withdrawal state changed during identity capture"
    assert any(item["field"] == "withdrawal.state" for item in identity["unavailable_fields"])
    encoded = json.dumps(identity, sort_keys=True)
    assert exception_canary not in encoded
    assert reason_canary not in encoded


def test_withdrawal_identity_marks_disappearance_during_read_as_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = _BenchHarness(tmp_path)
    path = harness.service.data.tombstones_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"doc-extra":"WITHDRAWAL_READ_REASON_CANARY"}', encoding="utf-8")
    original_read = DataRoot.read_tombstones
    disappeared = False
    exception_canary = "WITHDRAWAL_READ_EXCEPTION_CANARY /synthetic/private"

    def remove_during_read(self: DataRoot) -> dict[str, str]:
        nonlocal disappeared
        if self.tombstones_path == path and not disappeared:
            disappeared = True
            path.unlink()
            raise FileNotFoundError(exception_canary)
        return original_read(self)

    monkeypatch.setattr(DataRoot, "read_tombstones", remove_during_read)
    identity = _identity_for(harness)

    assert disappeared is True
    assert not path.exists()
    withdrawal = identity["run_state"]["withdrawal"]
    assert identity["run_state"]["status"] == "changed"
    assert withdrawal["status"] == "changed"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "withdrawal state changed during identity capture"
    encoded = json.dumps(identity, sort_keys=True)
    assert exception_canary not in encoded
    assert "WITHDRAWAL_READ_REASON_CANARY" not in encoded


def test_unavailable_report_identity_fields_are_null_and_explained(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    harness.service.data.active_path.unlink()
    query_bytes = harness.query_file.read_bytes()
    cases = load_queries_bytes(query_bytes)
    identity = harness.service._bench_identity(
        queries_path="queries.toml",
        query_bytes=query_bytes,
        cases=cases,
        service=harness.search,
        cutoff=5,
    )
    assert identity["index"]["generation_id"] is None
    assert identity["index"]["index_revision"] is None
    assert identity["index"]["revisions_sha256"] is None
    unavailable = {item["field"] for item in identity["unavailable_fields"]}
    assert {"index.generation_id", "index.index_revision", "index.revisions_sha256"} <= unavailable

def test_unexpected_bench_bug_writes_failed_record_not_success(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    harness.search.responses["answer"] = TypeError("synthetic evaluator fault")
    with pytest.raises(TypeError, match="synthetic evaluator fault"):
        harness.service.bench(queries_path="queries.toml", repeats=1)
    reports = list((harness.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    record = json.loads(reports[0].read_bytes())
    assert record["run_status"] == "failed"
    assert record["failure_phase"] == "quality"
    assert record["failure_code"] == ErrorCode.INTERNAL_ERROR
    assert "quality" not in record
    assert "failure_observation" not in record
    assert "synthetic evaluator fault" not in reports[0].read_text(encoding="utf-8")


def test_synthetic_builder_refuses_to_replace_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "existing.sqlite"
    path.write_bytes(b"preserve-me")
    with pytest.raises(WorkbenchError) as exc_info:
        build_synthetic(path, 1)
    assert exc_info.value.code == ErrorCode.OUTPUT_EXISTS
    assert path.read_bytes() == b"preserve-me"


def test_synthetic_tiers_use_run_scoped_paths_and_do_not_change_quality(tmp_path: Path) -> None:
    harness = _BenchHarness(tmp_path)
    first = harness.service.bench(queries_path="queries.toml", repeats=1, synthetic_sizes=[1000])
    first_path = harness.output / "knowledge" / "reports" / "bench" / first["run_id"] / "synthetic-1000.sqlite"
    first_hash = hashlib.sha256(first_path.read_bytes()).hexdigest()
    assert first["quality"]["queries"] == 2
    assert first["synthetic"][0]["tier"] == 1000
    second = harness.service.bench(queries_path="queries.toml", repeats=1, synthetic_sizes=[1000])
    second_path = harness.output / "knowledge" / "reports" / "bench" / second["run_id"] / "synthetic-1000.sqlite"
    assert first["run_id"] != second["run_id"]
    assert first_path != second_path and second_path.is_file()
    assert hashlib.sha256(first_path.read_bytes()).hexdigest() == first_hash
    assert json.loads((harness.output / second["report_path"]).read_bytes())["quality"]["queries"] == 2
