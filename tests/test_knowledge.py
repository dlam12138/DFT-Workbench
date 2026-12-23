from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import types
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pdf_fixtures
import pytest
from knowledge_fixtures import (
    KnowledgeEnv,
    _catalog,
    _code,
    _data,
    _document,
    _manifest,
    _normalized_snapshot,
    corpus,
    knowledge_env,
)

from dft_workbench import Workbench
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.models import ResultEnvelope
from dft_workbench.plugins.knowledge.catalog import load_catalog
from dft_workbench.plugins.knowledge.chunking import chunk_blocks
from dft_workbench.plugins.knowledge.parsers import parse_docx, parse_html, parse_markdown
from dft_workbench.plugins.knowledge.search import SEARCH_CURSOR_VERSION, SearchService, _body_dedup_key
from dft_workbench.plugins.knowledge.store import DataRoot, open_read_only
from dft_workbench.plugins.knowledge.text import (
    STRATEGY_VERSION,
    load_vocabulary,
    normalize_query,
    query_terms,
    sha256_text,
    tokenize,
)

__all__ = ["corpus", "knowledge_env"]

_MISSING_BODY_SHA256 = object()


def _filter_search_service(env: KnowledgeEnv, *document_ids: str) -> SearchService:
    documents = "".join(
        _document(document_id, document_id, f"docs/{document_id}.md") for document_id in document_ids
    )
    env.configure(documents)
    catalog = load_catalog(env.workspace / "catalog" / "sources.toml")
    return SearchService(data=None, catalog=catalog, vocabulary=None, options={})


def _filter_candidate(
    document_id: str,
    chunk_id: str,
    body: str,
    *,
    body_sha256=_MISSING_BODY_SHA256,
) -> dict:
    row = {
        "chunk_id": chunk_id,
        "document_id": document_id,
        "collection_id": "vasp-preparation",
        "revision_id": f"rv_{document_id}",
        "body": body,
        "doc_status": "active",
        "topics": '["convergence"]',
        "version_status": "unknown",
        "versions": "[]",
        "version_evidence": "",
        "source_type": "official_manual",
        "url": "",
    }
    if body_sha256 is not _MISSING_BODY_SHA256:
        row["body_sha256"] = body_sha256
    return row


# ------------------------------------------------------------------ unit


def test_tokenizer_uses_reviewed_terms_and_bigrams() -> None:
    vocabulary = load_vocabulary({"terms": [{"canonical": "fermi energy", "zh": ["费米能"]}]})
    tokens = tokenize("费米能参考 Fermi level", vocabulary.cjk_segments)
    assert "费米能" in tokens
    assert "fermi" in tokens
    assert "参考" in tokens
    ascii_terms, cjk_terms = query_terms("费米能 ENCUT", vocabulary.cjk_segments)
    assert "费米能" in cjk_terms
    assert "encut" in ascii_terms
    assert normalize_query("  ENCUT  ") == "encut"
    assert STRATEGY_VERSION == "cjk-seg-v1"


def test_html_parser_keeps_structure_and_math() -> None:
    raw = """
    <html><head><title>ENCUT - VASP Wiki</title></head><body>
    <nav>Navigation</nav>
    <div id="mw-content-text"><div class="mw-parser-output">
      <h1>ENCUT</h1>
      <p>ENCUT specifies the cutoff. <img class="mwe-math-fallback-image-inline"
         alt="[math]\\displaystyle{ E_{\\mathrm{cut}} }" /></p>
      <table class="wikitable"><tr><th>Value</th><th>Meaning</th></tr>
      <tr><td>400</td><td>typical</td></tr></table>
      <div class="mw-editsection">[edit]</div>
      <h2>Related</h2><ul><li>PREC</li></ul>
    </div></div></body></html>
    """
    parsed = parse_html(raw)
    kinds = [block.kind for block in parsed.blocks]
    assert "heading" in kinds and "table_row" in kinds
    text = parsed.plain_text
    assert "E_{\\mathrm{cut}}" in text
    assert "Navigation" not in text
    assert "[edit]" not in text
    assert parsed.title.startswith("ENCUT")


def test_markdown_chunking_and_docx_parsing() -> None:
    parsed = parse_markdown("# Title\n\nParagraph one.\n\n## Section\n\n- item a\n- item b\n")
    document_text, chunks = chunk_blocks(parsed.blocks)
    assert chunks and chunks[0].heading == "Title"
    assert document_text[chunks[0].char_start : chunks[0].char_end] == chunks[0].text

    import io
    import zipfile

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:pPr><w:pStyle w:val=\"Heading1\"/></w:pPr><w:r><w:t>标题</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>正文内容</w:t></w:r></w:p></w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", document_xml)
    docx = parse_docx(buffer.getvalue())
    assert docx.blocks[0].kind == "heading"
    assert "正文内容" in docx.plain_text


def test_catalog_rejects_unknown_topic(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("x.md", "# X\n\ntext\n")
    catalog_path = knowledge_env.workspace / "catalog" / "sources.toml"
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(
        _catalog(_document("doc-x", "X", path, topics=("not-a-topic",))), encoding="utf-8"
    )
    with pytest.raises(WorkbenchError) as excinfo:
        load_catalog(catalog_path)
    assert excinfo.value.code == "KNOWLEDGE_CATALOG_INVALID"


def test_filter_rows_deduplicates_identical_chunk_bodies_within_and_across_documents(
    knowledge_env: KnowledgeEnv,
) -> None:
    service = _filter_search_service(knowledge_env, "doc-a", "doc-b")
    body = "shared duplicate passage body"
    digest = sha256_text(body)
    rows = [
        _filter_candidate("doc-a", "chunk-a1", body, body_sha256=digest),
        _filter_candidate("doc-a", "chunk-a2", body, body_sha256=digest),
        _filter_candidate("doc-b", "chunk-b1", body, body_sha256=digest),
    ]

    kept, filtered_out = service._filter_rows(
        rows, topic=None, target_version=None, source_type=None, denied_documents={}
    )

    assert [row["chunk_id"] for row in kept] == ["chunk-a1"]
    assert filtered_out["duplicate"] == 2


def test_filter_rows_falls_back_to_body_hash_for_missing_or_empty_hashes(
    knowledge_env: KnowledgeEnv,
) -> None:
    service = _filter_search_service(knowledge_env, "doc-a")
    rows = [
        _filter_candidate("doc-a", "chunk-a1", "first sharedanchor passage"),
        _filter_candidate("doc-a", "chunk-a2", "second sharedanchor passage", body_sha256=""),
    ]

    kept, filtered_out = service._filter_rows(
        rows, topic=None, target_version=None, source_type=None, denied_documents={}
    )

    assert [row["chunk_id"] for row in kept] == ["chunk-a1", "chunk-a2"]
    assert filtered_out["duplicate"] == 0


def test_body_dedup_key_validates_and_normalizes_sha256_values(knowledge_env: KnowledgeEnv) -> None:
    service = _filter_search_service(
        knowledge_env, "doc-a", "doc-b", "doc-c", "doc-d", "doc-e", "doc-f", "doc-g"
    )
    body = "one shared passage for all hash representations"
    digest = sha256_text(body)
    hash_values = [digest, digest.upper(), _MISSING_BODY_SHA256, None, "", " \t", "a" * 63, "g" * 64, 123, b"x"]
    same_body_rows = [
        _filter_candidate("doc-a", f"chunk-same-{index}", body)
        if value is _MISSING_BODY_SHA256
        else _filter_candidate("doc-a", f"chunk-same-{index}", body, body_sha256=value)
        for index, value in enumerate(hash_values)
    ]

    assert [_body_dedup_key(row) for row in same_body_rows] == [digest] * len(hash_values)
    kept, filtered_out = service._filter_rows(
        same_body_rows, topic=None, target_version=None, source_type=None, denied_documents={}
    )
    assert [row["chunk_id"] for row in kept] == ["chunk-same-0"]
    assert filtered_out["duplicate"] == len(hash_values) - 1

    different_bodies = [
        _filter_candidate("doc-b", "chunk-blank-1", "different body blank one", body_sha256=" "),
        _filter_candidate("doc-c", "chunk-blank-2", "different body blank two", body_sha256=" "),
        _filter_candidate("doc-d", "chunk-number-1", "different body numeric one", body_sha256=123),
        _filter_candidate("doc-e", "chunk-number-2", "different body numeric two", body_sha256=123),
        _filter_candidate("doc-f", "chunk-bytes-1", "different body bytes one", body_sha256=b"x"),
        _filter_candidate("doc-g", "chunk-bytes-2", "different body bytes two", body_sha256=b"x"),
    ]
    keys = [_body_dedup_key(row) for row in different_bodies]
    assert len(set(keys)) == len(different_bodies)
    kept, filtered_out = service._filter_rows(
        different_bodies, topic=None, target_version=None, source_type=None, denied_documents={}
    )
    assert len(kept) == len(different_bodies)
    assert filtered_out["duplicate"] == 0


def test_filter_rows_does_not_mark_a_per_document_capped_body_as_seen(
    knowledge_env: KnowledgeEnv,
) -> None:
    service = _filter_search_service(knowledge_env, "doc-a", "doc-b")
    repeated_body = "third sharedanchor passage"
    repeated_hash = sha256_text(repeated_body)
    rows = [
        _filter_candidate("doc-a", "chunk-a1", "first sharedanchor passage", body_sha256=sha256_text("first")),
        _filter_candidate("doc-a", "chunk-a2", "second sharedanchor passage", body_sha256=sha256_text("second")),
        _filter_candidate("doc-a", "chunk-a3", repeated_body, body_sha256=repeated_hash),
        _filter_candidate("doc-b", "chunk-b1", repeated_body, body_sha256=repeated_hash),
    ]

    kept, filtered_out = service._filter_rows(
        rows, topic=None, target_version=None, source_type=None, denied_documents={}
    )

    assert [row["chunk_id"] for row in kept] == ["chunk-a1", "chunk-a2", "chunk-b1"]
    assert filtered_out["duplicate"] == 0


# ----------------------------------------------------------- integration


def test_search_and_read_roundtrip(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, workbench = corpus
    data = _data(workbench.call("knowledge.search", query="费米能"))
    assert data["hits"], data
    hit = data["hits"][0]
    assert hit["document_id"] == "doc-gaas"
    assert hit["applies_to"]["status"] == "verified"
    read = _data(workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]))
    assert "费米能" in read["text"]
    assert read["revision_id"] == hit["revision_id"]
    assert read["citation"]["content_sha256"] == _manifest(env, "doc-gaas")["content_sha256"]
    assert read["truncated"] is False


def test_search_returns_two_distinct_chunks_per_document_and_paginates_consistently(
    knowledge_env: KnowledgeEnv,
) -> None:
    path = knowledge_env.write_doc(
        "multi.md",
        "# Shared anchor\n\n"
        "## First section\n\n" + ("The sharedanchor occurs in the first distinct passage. " * 6) + "\n\n"
        "## Second section\n\n" + ("The sharedanchor occurs in the second distinct passage. " * 6) + "\n\n"
        "## Third section\n\n" + ("The sharedanchor occurs in the third distinct passage. " * 6) + "\n",
    )
    knowledge_env.configure(_document("doc-multi", "Shared anchor", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"

    whole = _data(workbench.call("knowledge.search", query="sharedanchor", limit=20))
    assert whole["candidate_count"] == 3
    assert len(whole["hits"]) == 2
    assert {hit["document_id"] for hit in whole["hits"]} == {"doc-multi"}
    expected = [hit["chunk_id"] for hit in whole["hits"]]
    assert len(set(expected)) == 2

    actual = []
    cursor = None
    for _ in range(3):
        params = {"query": "sharedanchor", "limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = _data(workbench.call("knowledge.search", **params))
        actual.extend(hit["chunk_id"] for hit in page["hits"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert cursor is None
    assert actual == expected

    data_root = DataRoot(knowledge_env.output)
    active = data_root.read_active()
    assert active
    connection = open_read_only(data_root.resolve(active["db_relative_path"], must_exist=True))
    try:
        service = SearchService(
            data=data_root,
            catalog=load_catalog(knowledge_env.workspace / "catalog" / "sources.toml"),
            vocabulary=None,
            options={},
        )
        matched = service._run_match(
            connection, ["sharedanchor"], [], [], collection_id=None, source_documents=None
        )
    finally:
        connection.close()
    assert len(matched) == 3
    assert all("body_sha256" in row.keys() for row in matched)


def test_search_deduplicates_identical_bodies_across_documents(knowledge_env: KnowledgeEnv) -> None:
    shared_body = "The sharedcrossdocanchor passage has identical body text in both source files."
    first_path = knowledge_env.write_doc("first.md", f"# First source\n\n{shared_body}\n")
    second_path = knowledge_env.write_doc("second.md", f"# Second source\n\n{shared_body}\n")
    knowledge_env.configure(
        _document("doc-first", "First source", first_path)
        + _document("doc-second", "Second source", second_path)
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"

    first_manifest = _manifest(knowledge_env, "doc-first")
    second_manifest = _manifest(knowledge_env, "doc-second")
    assert first_manifest["content_sha256"] != second_manifest["content_sha256"]

    data = _data(workbench.call("knowledge.search", query="sharedcrossdocanchor", limit=20))
    assert data["candidate_count"] == 2
    assert data["filtered_count"] == 1
    assert len(data["hits"]) == 1
    assert data["hits"][0]["document_id"] in {"doc-first", "doc-second"}


@pytest.mark.parametrize("invalid_hash", ["", "   "], ids=["empty", "whitespace"])
def test_search_falls_back_for_invalid_sqlite_hash_and_keeps_distinct_bodies(
    knowledge_env: KnowledgeEnv, invalid_hash: str
) -> None:
    shared_body = "The sharedfallbackanchor passage is duplicated across two documents."
    different_body = "The sharedfallbackanchor passage in this third document has different text."
    documents = "".join(
        [
            _document("doc-a", "First duplicate", knowledge_env.write_doc("a.md", f"# First\n\n{shared_body}\n")),
            _document("doc-b", "Second duplicate", knowledge_env.write_doc("b.md", f"# Second\n\n{shared_body}\n")),
            _document("doc-c", "Distinct passage", knowledge_env.write_doc("c.md", f"# Third\n\n{different_body}\n")),
        ]
    )
    knowledge_env.configure(documents)
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"

    data_root = DataRoot(knowledge_env.output)
    active = data_root.read_active()
    assert active
    database = data_root.resolve(active["db_relative_path"], must_exist=True)
    connection = sqlite3.connect(database)
    try:
        updated = connection.execute(
            "UPDATE chunks SET body_sha256 = ? WHERE document_id = ?", (invalid_hash, "doc-a")
        ).rowcount
        assert updated == 1
        connection.commit()
    finally:
        connection.close()

    result = _data(workbench.call("knowledge.search", query="sharedfallbackanchor", limit=20))
    returned_documents = [hit["document_id"] for hit in result["hits"]]
    assert result["candidate_count"] == 3
    assert result["filtered_count"] == 2
    assert len(returned_documents) == 2
    assert "doc-c" in returned_documents
    assert sum(document_id in {"doc-a", "doc-b"} for document_id in returned_documents) == 1


def test_bounded_knowledge_body_is_returned_but_not_audited(knowledge_env: KnowledgeEnv) -> None:
    body = "F04_BOUNDED_KNOWLEDGE_BODY_CANARY: this synthetic passage stays available to the reader."
    path = knowledge_env.write_doc("bounded.md", f"# Bounded retrieval\n\n{body}\n")
    knowledge_env.configure(_document("doc-bounded", "Bounded retrieval", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    search = _data(workbench.call("knowledge.search", query="bounded retrieval", limit=1))
    hit = search["hits"][0]
    result = workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    read = _data(result)
    assert body in read["text"]
    assert len(read["text"]) <= 4000
    audit = (knowledge_env.home / "logs" / "workbench.jsonl").read_bytes()
    assert body.encode() not in audit


def test_parameter_exact_match_ranks_first(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    data = _data(workbench.call("knowledge.search", query="ENCUT cutoff convergence"))
    assert data["hits"][0]["document_id"] == "doc-encut"
    assert data["hits"][0]["score"]["parameter_hits"] == 1


def test_version_filter(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    result = workbench.call("knowledge.search", query="smearing method", target_version="6.5")
    payload = result.to_jsonable()
    assert payload["status"] == "partial"
    documents = {hit["document_id"] for hit in payload["data"]["hits"]}
    assert "doc-smear-54" not in documents
    assert "doc-smear-unknown" in documents
    assert any("Version applicability is unspecified" in warning for warning in payload["warnings"])


def test_version_warning_names_target_and_preserves_prefix_filtering(knowledge_env: KnowledgeEnv) -> None:
    unknown_path = knowledge_env.write_doc(
        "version-unknown.md", "# Version scope\n\nVERSIONTARGETBOUNDARY unknown applicability.\n"
    )
    prefix_path = knowledge_env.write_doc(
        "version-prefix.md", "# Version scope\n\nVERSIONTARGETBOUNDARY parent version.\n"
    )
    adjacent_path = knowledge_env.write_doc(
        "version-adjacent.md", "# Version scope\n\nVERSIONTARGETBOUNDARY adjacent patch.\n"
    )
    knowledge_env.configure(
        "".join(
            [
                _document("doc-version-unknown", "Unknown version", unknown_path),
                _document(
                    "doc-version-prefix", "Parent version", prefix_path,
                    version_status="declared", versions=("6.4",),
                ),
                _document(
                    "doc-version-adjacent", "Adjacent patch", adjacent_path,
                    version_status="declared", versions=("6.4.2",),
                ),
            ]
        )
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    fetched = workbench.call("knowledge.fetch")
    assert fetched.status.value == "ok", fetched.to_jsonable()

    payload = workbench.call(
        "knowledge.search", query="VERSIONTARGETBOUNDARY", target_version="6.4.1", limit=20
    ).to_jsonable()

    assert payload["status"] == "partial"
    hits = payload["data"]["hits"]
    by_document = {hit["document_id"]: hit for hit in hits}
    assert set(by_document) == {"doc-version-unknown", "doc-version-prefix"}
    assert by_document["doc-version-prefix"]["applies_to"]["matched_versions"] == ["6.4"]
    assert by_document["doc-version-prefix"]["applies_to"]["compatible"] is True
    unknown_warnings = [warning for warning in payload["warnings"] if "Version applicability is unspecified" in warning]
    assert unknown_warnings == [
        "Version applicability is unspecified for 1 returned passage(s). Check their sources for VASP 6.4.1."
    ]
    assert any("compatible with 6.4.1" in warning for warning in payload["warnings"])


def test_no_answer_and_invalid_queries(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    data = _data(workbench.call("knowledge.search", query="xyzzy superconductivity"))
    assert data["hits"] == []
    assert data["match_mode"] == "none"
    assert _code(workbench.call("knowledge.search", query="   ")) == "KNOWLEDGE_QUERY_INVALID"
    assert _code(workbench.call("knowledge.search", query="ENCUT", collection_id="nope")) == (
        "KNOWLEDGE_QUERY_INVALID"
    )
    assert _code(workbench.call("knowledge.search", query="ENCUT", topic="not-a-topic")) == (
        "ARGUMENT_INVALID"
    )
    assert _code(workbench.call("knowledge.read", collection_id="vasp-preparation", chunk_id="ck_bad")) == (
        "ARGUMENT_INVALID"
    )
    unknown = workbench.call(
        "knowledge.read", collection_id="vasp-preparation", chunk_id="ck_" + "0" * 24
    )
    assert _code(unknown) == "KNOWLEDGE_REVISION_UNAVAILABLE"


@pytest.fixture
def questions(knowledge_env: KnowledgeEnv) -> Workbench:
    env = knowledge_env
    examples = {
        "clean": "# Surface\n\nClean surface adsorption energy calculation.",
        "reference": "# Reference\n\nSurface adsorption energy reference.",
        "partial": "# Geometry\n\nSurface adsorption evidence.",
        "other": "# Spectral\n\nXPS analysis uses an unrelated spectrum.",
        "review": "# 对照\n\n条件。材料。费米能级。",
        "general": "# 示例\n\n材料。结果。测量。",
        "namespace": (
            "# Examples\n\n## Intro\n\n" + "calc.review reports one cycle. " * 7
            + "\n\n## Next\n\n" + "Archived pressure trace for a run. " * 7
        ),
        "unrelated": "# Other\n\nArchived pressure trace from a log.",
    }
    documents = []
    for key, body in examples.items():
        path = env.write_doc(key + ".md", body + "\n")
        kwargs = {}
        if key == "reference":
            kwargs.update(version_status="declared", versions=("5.4",), topics=("scf",))
        documents.append(_document(key, key, path, **kwargs))
    env.configure("".join(documents))
    work = Workbench.from_config(home=env.home)
    _data(work.call("knowledge.fetch"))
    return work


def test_question_coverage_preserves_strict_matches_and_citations(questions):
    def ask(query, **params):
        return _data(questions.call("knowledge.search", query=query, **params))

    strict = ask("What is the clean surface adsorption energy?")
    assert strict["match_mode"] == "all_terms"
    assert [h["document_id"] for h in strict["hits"]] == ["clean"]
    broad = ask("How to evaluate clean surface adsorption energy?")
    assert broad["match_mode"] == "term_coverage"
    assert any("Partial matches" in w for w in broad["warnings"])
    assert [h["document_id"] for h in broad["hits"]] == ["clean", "reference"]
    assert not broad["terms"]["expansion_used"]
    for hit in broad["hits"]:
        assert "search_text" not in hit
        read = _data(questions.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]))
        assert read["citation"]["revision_id"] == hit["revision_id"]
        assert read["location"] == hit["location"]


@pytest.mark.parametrize("query", [
    "clean surface adsorption energy missing",
    "How is XPS surface adsorption energy measured?",
    "How is a surface adsorption energy without spin?",
    "Why is surface adsorption energy not negative?",
    "How is surface adsorption energy estimated for RELEASE_CODE?",
    "How is surface adsorption energy estimated for 7?",
    "Where are unknown surface data?",
    "How is the surface adsorption energy sampled under different conditions?",
    "How does the adsorbate trigger surface adsorption energy while changing lattice and magnetism over many cycles?",
    "How can surface adsorption energy include 误差?",
])
def test_question_coverage_rejects_unsupported_conditions(questions, query):
    data = _data(questions.call("knowledge.search", query=query))
    assert not data["hits"] and data["match_mode"] == "none"


def test_question_coverage_keeps_command_prefix_in_its_own_revision(questions):
    data = _data(questions.call("knowledge.search", query="What is the archived pressure trace in CALC?"))
    assert data["match_mode"] == "term_coverage"
    assert [h["document_id"] for h in data["hits"]] == ["namespace"]
    assert "another section" in data["warnings"][0]
    _data(questions.call("knowledge.tombstone", document_id="namespace", reason="retired"))
    assert not _data(questions.call("knowledge.search", query="What is the archived pressure trace in CALC?"))["hits"]


def test_question_coverage_enforces_filter_and_cursor_identity(questions):
    query = "How to evaluate clean surface adsorption energy?"

    def ask(**options):
        return _data(questions.call("knowledge.search", query=query, **options))

    whole = ask()
    first = ask(limit=1)
    cursor = first["next_cursor"]
    assert cursor
    second = ask(limit=1, cursor=cursor)
    assert second["next_cursor"] is None
    assert first["hits"] + second["hits"] == whole["hits"]
    assert _code(questions.call(
        "knowledge.search", query="How to evaluate CLEAN surface adsorption energy?", limit=1, cursor=cursor,
    )) == "KNOWLEDGE_QUERY_INVALID"
    assert [h["document_id"] for h in ask(topic="scf")["hits"]] == ["reference"]
    assert not ask(collection_id="example")["hits"]
    assert not ask(source_type="method_paper")["hits"]
    tagged = questions.call("knowledge.search", query=query, target_version="6.5.0").to_jsonable()
    assert tagged["status"] == "partial"
    assert [h["document_id"] for h in tagged["data"]["hits"]] == ["clean"]
    assert tagged["data"]["hits"][0]["effective_version_status"] == "unknown"


def test_long_chinese_question_drops_accidental_bigrams_and_prefers_reviewed_terms(questions):
    def matches(query):
        data = _data(questions.call("knowledge.search", query=query))
        return [h["document_id"] for h in data["hits"]]

    assert set(matches("材料")) == {"general", "review"}
    assert matches("材料在超高压下如何发生相变") == []
    assert matches("材料测量结果应该怎样记录") == ["general"]
    assert matches("如何从测量结果判断费米能级")[:2] == ["review", "general"]


def test_question_expansion_requires_a_whole_alias_before_candidate_limit(knowledge_env: KnowledgeEnv):
    env = knowledge_env
    unrelated = "# Glossary\n\n" + "\n\n".join(
        f"## Entry {i}\n\n" + "energy " * 32 for i in range(420)
    )
    a = env.write_doc("common.md", unrelated)
    b = env.write_doc("x.md", "# Grid\n\nThe Fermi-level reference comes from the uniform grid.")
    c = env.write_doc("y.md", "# Sampling\n\nReport the Fermi reference energy together with the sampling.")
    env.configure(_document("other", "Glossary", a) + _document("one", "Grid", b) + _document("two", "Sampling", c))
    work = Workbench.from_config(home=env.home)
    _data(work.call("knowledge.fetch"))
    root = DataRoot(env.output)
    active = root.read_active()
    assert active["counts"]["chunks"] > 400
    data = _data(work.call("knowledge.search", query="费米能级"))
    assert data["match_mode"] == "expanded"
    assert data["candidate_count"] == 2
    assert {h["document_id"] for h in data["hits"]} == {"one", "two"}
    assert not any(h["document_id"] == "other" for h in data["hits"])


def test_question_expansion_budget_never_truncates_to_a_broader_alias():
    from dft_workbench.plugins.knowledge.search import MAX_QUERY_TERMS, _expansion_expression

    overlong = " ".join(f"word{i}" for i in range(MAX_QUERY_TERMS + 1))
    assert _expansion_expression([overlong, "a", "red shift", "red shift"], ()) == '("red" AND "shift")'
    assert _expansion_expression(["or", "the", overlong], ()) == ""
    assert _expansion_expression(['red" OR shift*'], ()) == '("red" AND "shift")'


def test_missing_index_reports_unavailable(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("a.md", "# A\n\nSome text about ENCUT.\n")
    knowledge_env.configure(_document("doc-a", "A", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert _code(workbench.call("knowledge.search", query="ENCUT")) == "KNOWLEDGE_INDEX_UNAVAILABLE"
    assert workbench.call("knowledge.fetch").status.value == "ok"


def test_cursor_is_bound_to_generation(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, workbench = corpus
    first = _data(workbench.call("knowledge.search", query="smearing method", limit=1))
    assert first["next_cursor"]
    from dft_workbench.plugins.knowledge.search import _decode_cursor

    assert _decode_cursor(first["next_cursor"])["v"] == SEARCH_CURSOR_VERSION
    workbench.call("knowledge.rebuild")
    assert _code(workbench.call("knowledge.search", query="smearing method", limit=1, cursor=first["next_cursor"])) == (
        "KNOWLEDGE_QUERY_INVALID"
    )


_MISSING_CURSOR_VERSION = object()


@pytest.mark.parametrize(
    "version",
    [
        pytest.param(_MISSING_CURSOR_VERSION, id="legacy-missing"),
        pytest.param(1, id="older-version"),
        pytest.param(3, id="before-coverage"),
        pytest.param(99, id="future-version"),
        pytest.param("2", id="string-version"),
        pytest.param(True, id="bool-is-not-int-version"),
    ],
)
def test_cursor_rejects_missing_or_mismatched_search_version(
    corpus: tuple[KnowledgeEnv, Workbench], version,
) -> None:
    from dft_workbench.plugins.knowledge.search import _decode_cursor, _encode_cursor

    _, workbench = corpus
    first = _data(workbench.call("knowledge.search", query="smearing method", limit=1))
    payload = _decode_cursor(first["next_cursor"])
    if version is _MISSING_CURSOR_VERSION:
        payload.pop("v")
    else:
        payload["v"] = version

    result = workbench.call(
        "knowledge.search", query="smearing method", limit=1, cursor=_encode_cursor(payload)
    )
    assert _code(result) == "KNOWLEDGE_QUERY_INVALID"


def test_truncated_response_cursor_contains_search_version(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dft_workbench.plugins.knowledge import search as search_module
    from dft_workbench.plugins.knowledge.search import _decode_cursor

    _, workbench = corpus
    monkeypatch.setattr(search_module, "SEARCH_RESPONSE_BYTES", 50)

    def small_hit(self, row, query, terms, target_version):
        return {"effective_version_status": None}

    monkeypatch.setattr(SearchService, "_hit", small_hit)
    data = _data(workbench.call("knowledge.search", query="smearing method", limit=20))

    assert data["truncated"] is True
    assert len(data["hits"]) == 1
    assert data["next_cursor"]
    assert _decode_cursor(data["next_cursor"])["v"] == SEARCH_CURSOR_VERSION


def test_expanded_search_pagination_preserves_all_hits(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    # Chinese term expansion finds multiple English-only documents.
    whole = _data(workbench.call("knowledge.search", query="展宽", limit=20))
    assert whole["match_mode"] == "expanded"
    expected = [hit["chunk_id"] for hit in whole["hits"]]
    assert len(expected) >= 2
    actual = []
    cursor = None
    for _ in range(20):
        params = {"query": "展宽", "limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = _data(workbench.call("knowledge.search", **params))
        actual.extend(hit["chunk_id"] for hit in page["hits"])
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert cursor is None
    assert actual == expected


@pytest.mark.parametrize("offset", [-1, "bad", True, 401])
def test_cursor_rejects_invalid_offsets(corpus: tuple[KnowledgeEnv, Workbench], offset) -> None:
    from dft_workbench.plugins.knowledge.search import _decode_cursor, _encode_cursor

    _, workbench = corpus
    first = _data(workbench.call("knowledge.search", query="smearing method", limit=1))
    payload = _decode_cursor(first["next_cursor"])
    payload["o"] = offset
    result = workbench.call("knowledge.search", query="smearing method", limit=1, cursor=_encode_cursor(payload))
    assert _code(result) == "KNOWLEDGE_QUERY_INVALID"


def test_update_keeps_historical_chunk_text(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, workbench = corpus
    original = _data(workbench.call("knowledge.search", query="折叠 常规胞"))
    gaas_hits = [hit for hit in original["hits"] if hit["document_id"] == "doc-gaas"]
    assert gaas_hits, original
    old_chunk = gaas_hits[0]
    old_text = _data(
        workbench.call("knowledge.read", collection_id=old_chunk["collection_id"], chunk_id=old_chunk["chunk_id"])
    )["text"]

    (env.docs / "gaas.md").write_text(
        "# GaAs 常规胞\n\n改写后的说明：常规胞能带出现折叠，需要原胞对照。\n", encoding="utf-8"
    )
    assert workbench.call("knowledge.fetch", document_ids=["doc-gaas"]).status.value == "ok"

    historical = _data(
        workbench.call("knowledge.read", collection_id=old_chunk["collection_id"], chunk_id=old_chunk["chunk_id"])
    )
    assert historical["stale"] is True
    assert historical["text"] == old_text
    assert historical["revision_id"] == old_chunk["revision_id"]
    fresh = _data(workbench.call("knowledge.search", query="折叠 原胞"))
    assert fresh["hits"]
    assert all(hit["chunk_id"] != old_chunk["chunk_id"] for hit in fresh["hits"])


def test_tombstone_hides_document_and_read_reports_status(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    result = workbench.call("knowledge.tombstone", document_id="doc-encut", reason="superseded for a test")
    assert result.status.value == "ok"
    data = _data(workbench.call("knowledge.search", query="ENCUT"))
    assert all(item["document_id"] != "doc-encut" for item in data["hits"])
    failure = workbench.call(
        "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
    ).to_jsonable()
    assert failure["status"] == "error"
    assert failure["errors"][0]["code"] == "KNOWLEDGE_REVISION_UNAVAILABLE"
    assert failure["errors"][0]["details"]["status"] == "tombstoned"
    restored = workbench.call("knowledge.tombstone", document_id="doc-encut", reason="restore", restore=True)
    assert restored.status.value == "ok"
    assert _data(workbench.call("knowledge.search", query="ENCUT"))["hits"]


def test_incremental_rebuild_reuses_unchanged(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    result = workbench.call("knowledge.rebuild", incremental=True)
    data = result.to_jsonable()["data"]
    assert data["counts"]["revisions"] == 4
    assert data["reused_revisions"] == 4


def test_old_generation_remains_readable(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, workbench = corpus
    first = workbench.call("knowledge.status").data
    first_generation = first["index"]["generation_id"]
    workbench.call("knowledge.rebuild")
    second = workbench.call("knowledge.status").data
    assert second["index"]["generation_id"] != first_generation
    assert any(item["generation_id"] == first_generation for item in second["generations"])
    assert (env.output / "knowledge" / "generations" / first_generation / "knowledge.sqlite").is_file()


def test_writer_lock_reports_busy(knowledge_env: KnowledgeEnv, corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    from dft_workbench.plugins.knowledge.store import DataRoot

    data_root = DataRoot(workbench.config.security.output_root)
    data_root.ensure()
    with data_root.writer_lock():
        result = workbench.call("knowledge.rebuild")
    assert _code(result) == "KNOWLEDGE_INDEX_BUSY"


def test_verify_reports_hashes_and_locations(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    report = _data(workbench.call("knowledge.verify"))
    assert report["integrity"] == "ok"
    assert report["raw_snapshots_checked"] >= 4
    assert report["raw_failures"] == []
    assert report["chunk_location_failures"] == []
    assert report["ok"] is True


@pytest.fixture
def verification_archive(knowledge_env: KnowledgeEnv) -> tuple[KnowledgeEnv, Workbench, Path, Path]:
    env = knowledge_env
    sections = [f"## Part {i}\n\n" + f"Band sampling {i} 中文. " * 12 for i in range(5)]
    source = env.write_doc("verify.md", "# Local verification\n\n" + "\n\n".join(sections))
    env.configure(_document("local-check", "Example", source))
    work = Workbench.from_config(home=env.home)
    _data(work.call("knowledge.fetch"))
    root = DataRoot(env.output)
    active = root.read_active()
    database = root.resolve(active["db_relative_path"], must_exist=True)
    folder = next((root.normalized_dir / "local-check").glob("rv_*"))
    assert len((folder / "chunks.jsonl").read_bytes().splitlines()) >= 3
    return env, work, database, folder


@pytest.mark.parametrize(
    ("damage", "group"),
    [
        ("missing_raw", "raw"),
        ("raw_content", "raw"),
        ("raw_empty_path", "raw"),
        ("wrong_directory", "normalized"),
        ("missing_text", "normalized"),
        ("missing_manifest", "normalized"),
        ("missing_chunks", "normalized"),
        ("bad_hash", "normalized"),
        ("bad_policy", "normalized"),
        ("bad_counts", "normalized"),
        ("bad_utf8", "normalized"),
        ("duplicate_key", "normalized"),
        ("middle", "chunk_location"),
        ("extra", "chunk_location"),
        ("gap", "chunk_location"),
        ("wrong_source_page", "chunk_location"),
        ("chunk_sha", "chunk_location"),
        ("db_sha", "chunk_location"),
        ("db_ordinal", "chunk_location"),
        ("db_heading", "chunk_location"),
        ("db_location", "chunk_location"),
    ],
)
def test_verify_detects_missing_and_inconsistent_sources(verification_archive, damage: str, group: str):
    env, work, database, folder = verification_archive
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    raw = env.output / manifest["raw_relative"]
    body = folder / "document.txt"
    segments = folder / "chunks.jsonl"
    chunks = [json.loads(line) for line in segments.read_bytes().splitlines()]
    confidential = "VERIFY_PRIVATE_TEXT"
    if damage.startswith("missing_"):
        {"raw": raw, "text": body, "manifest": manifest_path, "chunks": segments}[damage[8:]].rename(folder / "held")
    elif damage == "raw_content":
        raw.write_bytes(confidential.encode())
    elif damage == "bad_utf8":
        body.write_bytes(b"\xff")
    elif damage == "duplicate_key":
        manifest_path.write_bytes(b'{"byte_size":0,' + manifest_path.read_bytes()[1:])
    elif damage in {"bad_hash", "bad_policy", "bad_counts"}:
        if damage == "bad_hash":
            manifest["content_sha256"] = "d" * 64
        if damage == "bad_policy":
            manifest["pipeline"]["policy"] = "2.0.0"
        if damage == "bad_counts":
            manifest["counts"]["characters"] += 1
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    elif damage == "middle":
        text = body.read_text(encoding="utf-8")
        start = chunks[1]["char_start"]
        body.write_bytes((text[:start] + confidential + text[start + len(confidential):]).encode())
    elif damage in {"extra", "gap", "wrong_source_page", "chunk_sha"}:
        if damage == "extra":
            chunks.append(chunks[-1])
        if damage == "gap":
            chunks.pop(1)
        if damage == "wrong_source_page":
            chunks[1]["page"] = 8
        if damage == "chunk_sha":
            chunks[1]["sha256"] = "c" * 64
        segments.write_text("".join(json.dumps(c) + "\n" for c in chunks), encoding="utf-8")
    else:
        sql = {
            "raw_empty_path": "UPDATE revisions SET raw_relative = ''",
            "wrong_directory": "UPDATE revisions SET normalized_relative = 'knowledge/normalized/other'",
            "db_sha": "UPDATE chunks SET body_sha256 = 'x' WHERE ordinal = 1",
            "db_ordinal": "UPDATE chunks SET ordinal = 0 WHERE ordinal = 1",
            "db_heading": "UPDATE chunks SET heading = 'VERIFY_PRIVATE_TEXT' WHERE ordinal = 1",
            "db_location": "UPDATE chunks SET char_end = char_end+1 WHERE ordinal = 1",
        }[damage]
        db = sqlite3.connect(database)
        try:
            db.execute(sql)
            db.commit()
        finally:
            db.close()
    root = DataRoot(env.output)
    before = {f: (f.stat().st_mtime_ns, hashlib.sha256(f.read_bytes()).digest())
              for f in (database, root.active_path, *folder.glob("*"))}
    report = _data(work.call("knowledge.verify"))
    assert report["ok"] is False
    assert report[f"{group}_failures"] and report["failure_counts"][group] >= 1
    assert not list(root.staging_dir.glob("verify-*"))
    assert all((f.stat().st_mtime_ns, hashlib.sha256(f.read_bytes()).digest()) == v for f, v in before.items())
    saved = json.loads(next(root.reports_dir.glob("verify-*.json")).read_bytes())
    assert all(saved[k] == value for k, value in report.items())
    assert confidential not in json.dumps(saved) and str(folder) not in json.dumps(saved)
    assert confidential not in (env.home / "logs/workbench.jsonl").read_text(encoding="utf-8")


def test_verify_opens_published_index_read_only_and_checks_every_passage(verification_archive, monkeypatch):
    env, work, database, _ = verification_archive
    connect = sqlite3.connect
    accesses = []

    def trace(path, *args, **kwargs):
        accesses.append((path, kwargs.get("uri")))
        return connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", trace)
    report = _data(work.call("knowledge.verify"))
    assert report["ok"] and report["counts"]["chunks"] >= 3
    assert report["chunk_locations_checked"] == report["chunk_locations_sampled"] == report["counts"]["chunks"]
    assert report["normalized_revisions_checked"] == report["raw_snapshots_checked"] == 1
    assert report["legacy_revisions"] == 0 and not any(report["failure_counts"].values())
    published = [(str(p), uri) for p, uri in accesses if database.parent.name in str(p)]
    assert published and all(uri and "mode=ro" in p for p, uri in published)
    assert any("verify-" in str(p) for p, _ in accesses)
    assert not list(DataRoot(env.output).staging_dir.glob("verify-*"))


@pytest.mark.subprocess
def test_verify_cli_nonzero_for_completed_negative_check(verification_archive):
    env, _, _, folder = verification_archive

    def invoke():
        return subprocess.run(
            [sys.executable, "-m", "dft_workbench", "--home", str(env.home),
             "--config", str(env.home / "config.toml"), "--json", "knowledge", "verify"],
            capture_output=True, timeout=30,
        )

    clean = invoke()
    assert clean.returncode == 0 and json.loads(clean.stdout)["data"]["ok"]
    (folder / "document.txt").rename(folder / "moved")
    damaged = invoke()
    assert damaged.returncode == 1 and not damaged.stderr
    assert json.loads(damaged.stdout)["data"]["ok"] is False
    DataRoot(env.output).active_path.rename(env.output / "held-active")
    missing = invoke()
    assert missing.returncode == 2 and not missing.stderr
    assert json.loads(missing.stdout)["errors"][0]["code"] == "KNOWLEDGE_INDEX_UNAVAILABLE"


@pytest.mark.parametrize("policy", ["2.0.0", None])
def test_verify_legacy_revision_directory_without_renumbering(verification_archive, policy):
    env, work, database, folder = verification_archive
    path = folder / "manifest.json"
    m = json.loads(path.read_bytes())
    initial = env.output / m["raw_relative"]
    legacy = initial.parents[1] / folder.name / initial.name
    legacy.parent.mkdir()
    initial.rename(legacy)
    m["raw_relative"] = legacy.relative_to(env.output).as_posix()
    if policy is None:
        m.pop("pipeline")
    else:
        m["pipeline"]["policy"] = policy
    path.write_text(json.dumps(m), encoding="utf-8")
    conn = sqlite3.connect(database)
    try:
        conn.execute("UPDATE revisions SET raw_relative=?, pipeline_fingerprint=?",
                     (m["raw_relative"], m.get("pipeline", {}).get("fingerprint", "")))
        conn.commit()
    finally:
        conn.close()
    before = path.read_bytes()
    report = _data(work.call("knowledge.verify"))
    assert report["ok"] and report["legacy_revisions"] == 1 and path.read_bytes() == before
    assert legacy.exists() and not initial.exists()


def test_verify_overlapping_publication_refuses_stale_report(verification_archive, monkeypatch):
    env, work, _, _ = verification_archive
    original = DataRoot.read_active
    reads = 0

    def switch(data):
        nonlocal reads
        current = original(data)
        reads += 1
        if reads >= 2:
            current["index_revision"] += 1
        return current

    monkeypatch.setattr(DataRoot, "read_active", switch)
    assert _code(work.call("knowledge.verify")) == "KNOWLEDGE_INDEX_BUSY"
    assert not list(DataRoot(env.output).reports_dir.glob("verify-*.json"))
    assert not list(DataRoot(env.output).staging_dir.glob("verify-*"))


@pytest.mark.parametrize("field", ["counts", "generation_id", "db_relative_path", "index_revision", "catalog_fingerprint"])
def test_verify_checks_pointer_against_generation(verification_archive, field):
    env, work, _, _ = verification_archive
    root = DataRoot(env.output)
    active = root.read_active()
    active[field] = {"counts": {}, "index_revision": 2}.get(field, "hidden_path_marker")
    root.publish(active)
    result = work.call("knowledge.verify")
    assert _code(result) == "KNOWLEDGE_SCHEMA_INVALID"
    assert "hidden_path_marker" not in json.dumps(result.to_jsonable())
    assert not list(root.reports_dir.glob("verify-*"))


def test_verify_scratch_io_failure_is_safe(verification_archive, monkeypatch):
    env, work, database, _ = verification_archive
    original = sqlite3.connect
    initial = hashlib.sha256(database.read_bytes()).digest()

    def fail(path, *args, **kwargs):
        if "verify-" in str(path) and "snapshot.sqlite" in str(path):
            raise sqlite3.OperationalError("PRIVATE_MARKER")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fail)
    result = work.call("knowledge.verify")
    assert _code(result) == "KNOWLEDGE_SCHEMA_INVALID"
    assert "PRIVATE_MARKER" not in json.dumps(result.to_jsonable())
    assert hashlib.sha256(database.read_bytes()).digest() == initial
    assert not list(DataRoot(env.output).staging_dir.glob("verify-*"))


def test_verify_same_fts_count_different_rowids_fails(verification_archive):
    _, work, database, _ = verification_archive
    db = sqlite3.connect(database)
    try:
        db.execute("UPDATE chunks SET rowid=40000 WHERE ordinal=1")
        db.commit()
    finally:
        db.close()
    assert _code(work.call("knowledge.verify")) == "KNOWLEDGE_SCHEMA_INVALID"


def test_verify_bounded_errors_for_many_bad_passages(verification_archive, monkeypatch):
    from dft_workbench.plugins.knowledge import verification

    _, work, database, _ = verification_archive
    monkeypatch.setattr(verification, "MAX_EXAMPLES", 2)
    db = sqlite3.connect(database)
    try:
        db.execute("UPDATE chunks SET body_sha256='hidden_text'")
        db.commit()
    finally:
        db.close()
    result = _data(work.call("knowledge.verify"))
    assert not result["ok"] and result["failure_counts"]["chunk_location"] == result["counts"]["chunks"]
    assert len(result["chunk_location_failures"]) == result["failure_limit_per_group"] == 2
    assert "hidden_text" not in json.dumps(result)


def test_verify_handles_fragment_and_percent_in_workspace_path(tmp_path):
    env = KnowledgeEnv(tmp_path / "索引 # 100%25")
    path = env.write_doc("sample.md", "# Title\n\nReview an archived calculation.\n")
    env.configure(_document("citations", "Read back", path))
    work = Workbench.from_config(home=env.home)
    _data(work.call("knowledge.fetch"))
    assert _data(work.call("knowledge.verify"))["ok"]
    assert _data(work.call("knowledge.search", query="archived"))["hits"]


def test_verify_history_covers_superseded_and_withdrawn_records(verification_archive):
    env, work, _, old = verification_archive
    env.write_doc("verify.md", "# New title\n\nCheck a newer revision.\n")
    _data(work.call("knowledge.fetch", force=True))
    _data(work.call("knowledge.tombstone", document_id="local-check", reason="no longer used"))
    report = _data(work.call("knowledge.verify"))
    assert report["ok"] and report["normalized_revisions_checked"] == 2
    (old / "document.txt").rename(old / "held")
    assert not _data(work.call("knowledge.verify"))["ok"]
    assert not _data(work.call("knowledge.search", query="newer"))["hits"]


def test_runtime_bench_report_directory_failure_is_fixed_and_audited(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )
    original_ensure = DataRoot.ensure
    canary = "REPORT_WRITE_CANARY E:\\synthetic\\private"

    def fail_report_directory(self: DataRoot) -> None:
        if self.output_root.resolve() == env.output.resolve():
            raise OSError(canary)
        original_ensure(self)

    monkeypatch.setattr(DataRoot, "ensure", fail_report_directory)
    result = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1)
    payload = result.to_jsonable()
    (env.root / "runtime-result-envelope.json").write_bytes(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )

    assert payload["status"] == "error"
    assert payload["errors"][0]["code"] == "KNOWLEDGE_SCHEMA_INVALID"
    assert canary not in json.dumps(payload)
    audit_path = env.home / "logs" / "workbench.jsonl"
    audit_bytes = audit_path.read_bytes()
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    assert audit_bytes
    assert canary not in audit_text
    records = [json.loads(line) for line in audit_text.splitlines()]
    assert any(
        record.get("event") == "command"
        and record.get("command") == "knowledge.bench"
        and record.get("error_code") == "KNOWLEDGE_SCHEMA_INVALID"
        for record in records
    )


def test_runtime_verify_report_directory_failure_is_fixed_and_audited(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    original_ensure = DataRoot.ensure
    calls = 0
    canary = "VERIFY_REPORT_CANARY \\\\synthetic\\private"

    def fail_second_ensure(self: DataRoot) -> None:
        nonlocal calls
        if self.output_root.resolve() == env.output.resolve():
            calls += 1
            if calls == 2:
                raise OSError(canary)
        original_ensure(self)

    monkeypatch.setattr(DataRoot, "ensure", fail_second_ensure)
    result = workbench.call("knowledge.verify")
    payload = result.to_jsonable()

    assert calls == 2
    assert payload["status"] == "error"
    assert payload["errors"][0]["code"] == "KNOWLEDGE_SCHEMA_INVALID"
    assert canary not in json.dumps(payload)
    audit_path = env.home / "logs" / "workbench.jsonl"
    audit_text = audit_path.read_bytes().decode("utf-8", errors="strict")
    assert canary not in audit_text
    records = [json.loads(line) for line in audit_text.splitlines()]
    assert any(
        record.get("event") == "command"
        and record.get("command") == "knowledge.verify"
        and record.get("error_code") == "KNOWLEDGE_SCHEMA_INVALID"
        for record in records
    )


def test_runtime_bench_report_identity_tracks_effective_withdrawal_state(
    corpus: tuple[KnowledgeEnv, Workbench]
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )
    data_root = DataRoot(env.output)
    active_before = data_root.active_path.read_bytes()

    first_result = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1)
    first_payload = first_result.to_jsonable()
    assert first_payload["status"] == "ok", first_payload
    first = first_payload["data"]
    first_report_path = env.output / first["report_path"]
    first_bytes = first_report_path.read_bytes()
    first_record = json.loads(first_bytes)
    assert first_record["run_status"] == "completed"
    assert first_record["identity"]["run_state"]["withdrawal"]["status"] == "missing"
    assert first["quality"]["hit_at_k_answerable"] == 1.0

    canary = "WITHDRAWAL_REASON_CANARY"
    data_root.write_tombstones({"doc-encut": canary})
    second_result = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1)
    second_payload = second_result.to_jsonable()
    assert second_payload["status"] == "ok", second_payload
    second = second_payload["data"]
    second_path = env.output / second["report_path"]
    second_bytes = second_path.read_bytes()
    second_record = json.loads(second_bytes)

    assert second_record["run_status"] == "completed"
    assert first_record["identity"]["query_set"] == second_record["identity"]["query_set"]
    assert first_record["identity"]["catalog"] == second_record["identity"]["catalog"]
    assert first_record["identity"]["index"]["generation_id"] == second_record["identity"]["index"]["generation_id"]
    assert first_record["identity"]["index"]["index_revision"] == second_record["identity"]["index"]["index_revision"]
    assert (
        first_record["identity"]["run_state"]["withdrawal"]["effective_denied_ids_sha256"]
        != second_record["identity"]["run_state"]["withdrawal"]["effective_denied_ids_sha256"]
    )
    assert second_record["identity"]["run_state"]["withdrawal"]["status"] == "present"
    assert second_record["identity"]["run_state"]["withdrawal"]["persisted_count"] == 1
    assert second["quality"]["hit_at_k_answerable"] == 0.0
    assert first_report_path.read_bytes() == first_bytes
    assert data_root.active_path.read_bytes() == active_before
    assert canary.encode() not in first_bytes and canary.encode() not in second_bytes

    audit_path = env.home / "logs" / "workbench.jsonl"
    audit_bytes = audit_path.read_bytes()
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    assert audit_bytes
    assert canary not in audit_text
    records = [json.loads(line) for line in audit_text.splitlines()]
    assert sum(record.get("command") == "knowledge.bench" for record in records) >= 2


def test_runtime_bench_fails_when_withdrawal_changes_during_expected_search_error(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n'
        '[[queries]]\nid="a2"\nquery="Fermi"\nexpect=["doc-gaas"]\n',
        encoding="utf-8",
    )
    data_root = DataRoot(env.output)
    active_before = data_root.active_path.read_bytes()
    (env.root / "active-before.bin").write_bytes(active_before)
    original_search = SearchService.search
    calls = 0
    canary = "RUNTIME_DENY_REASON_CANARY"

    def switch_deny_then_fail(self: SearchService, params: dict) -> ResultEnvelope:
        nonlocal calls
        calls += 1
        if calls == 2:
            data_root.write_tombstones({"doc-encut": canary})
            raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed synthetic search failure")
        return original_search(self, params)

    monkeypatch.setattr(SearchService, "search", switch_deny_then_fail)
    result = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1)
    payload = result.to_jsonable()
    (env.root / "runtime-result-envelope.json").write_bytes(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )

    assert calls == 2
    assert payload["status"] == "error"
    error = payload["errors"][0]
    assert error["code"] == "KNOWLEDGE_INDEX_BUSY"
    event_id = error["details"]["event_id"]
    assert isinstance(event_id, str) and event_id
    assert canary not in json.dumps(payload)
    reports = list((env.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    assert record["run_status"] == "failed"
    assert record["failure_code"] == "KNOWLEDGE_INDEX_BUSY"
    assert record["failure_phase"] == "quality"
    observation = record["failure_observation"]
    assert observation["phase"] == "quality"
    assert observation["status"] == "verified"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["error_code"] == "KNOWLEDGE_INDEX_BUSY"
    assert record["identity"]["run_state"]["withdrawal"]["status"] == "missing"
    assert observation["run_state"]["withdrawal"]["status"] == "present"
    assert observation["run_state"]["withdrawal"]["persisted_count"] == 1
    assert observation["run_state"]["withdrawal"]["effective_denied_ids_sha256"]
    assert canary.encode() not in report_bytes
    assert data_root.active_path.read_bytes() == active_before

    audit_path = env.home / "logs" / "workbench.jsonl"
    audit_bytes = audit_path.read_bytes()
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    assert audit_bytes
    assert canary not in audit_text
    records = [json.loads(line) for line in audit_text.splitlines()]
    assert any(
        record.get("command") == "knowledge.bench"
        and record.get("error_code") == "KNOWLEDGE_INDEX_BUSY"
        and record.get("event_id") == event_id
        for record in records
    )


def test_runtime_bench_records_latency_failure_observation_and_audit_event(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )
    data_root = DataRoot(env.output)
    original_search = SearchService.search
    calls = 0
    canary = "RUNTIME_LATENCY_WITHDRAWAL_CANARY"

    def change_during_latency(self: SearchService, params: dict) -> ResultEnvelope:
        nonlocal calls
        calls += 1
        result = original_search(self, params)
        if calls == 2:
            data_root.write_tombstones({"doc-extra": canary})
        return result

    monkeypatch.setattr(SearchService, "search", change_during_latency)
    payload = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1).to_jsonable()
    (env.root / "runtime-result-envelope.json").write_bytes(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    )

    assert calls == 2  # quality then the first latency sample
    assert payload["status"] == "error"
    error = payload["errors"][0]
    assert error["code"] == "KNOWLEDGE_INDEX_BUSY"
    event_id = error["details"]["event_id"]
    assert isinstance(event_id, str) and event_id
    reports = list((env.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    observation = record["failure_observation"]
    assert record["run_status"] == "failed"
    assert record["failure_phase"] == "latency"
    assert record["failure_code"] == "KNOWLEDGE_INDEX_BUSY"
    assert observation["phase"] == "latency"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["run_state"]["withdrawal"]["status"] == "present"
    assert observation["run_state"]["withdrawal"]["persisted_count"] == 1
    assert canary.encode() not in report_bytes

    audit_bytes = (env.home / "logs" / "workbench.jsonl").read_bytes()
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    assert audit_bytes and canary not in audit_text
    audit_records = [json.loads(line) for line in audit_text.splitlines()]
    assert any(
        item.get("command") == "knowledge.bench"
        and item.get("error_code") == "KNOWLEDGE_INDEX_BUSY"
        and item.get("event_id") == event_id
        for item in audit_records
    )


def test_runtime_bench_fails_closed_when_withdrawal_appears_during_initial_identity(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )
    data_root = DataRoot(env.output)
    path = data_root.tombstones_path
    assert not path.exists()
    original_stat = Path.stat
    injected = False
    exception_canary = "WITHDRAWAL_CREATE_EXCEPTION_CANARY /synthetic/private"
    reason_canary = "WITHDRAWAL_CREATE_REASON_CANARY"
    path_canary = "WITHDRAWAL_CREATE_PATH_CANARY"

    def create_between_missing_checks(self: Path, *args, **kwargs):
        nonlocal injected
        if self == path and not injected:
            injected = True
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"doc-encut": reason_canary}), encoding="utf-8")
            raise FileNotFoundError(f"{exception_canary}/{path_canary}")
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", create_between_missing_checks)
    result = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1)
    payload = result.to_jsonable()
    envelope_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    (env.root / "runtime-result-envelope.json").write_bytes(envelope_bytes)
    assert injected is True
    assert payload["status"] == "error"
    error = payload["errors"][0]
    assert error["code"] == "KNOWLEDGE_INDEX_BUSY"
    event_id = error["details"]["event_id"]
    assert isinstance(event_id, str) and event_id

    serialized_payload = json.dumps(payload, sort_keys=True)
    for marker in (exception_canary, reason_canary, path_canary, "/synthetic/private"):
        assert marker not in serialized_payload
    reports = list((env.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(reports) == 1
    report_bytes = reports[0].read_bytes()
    record = json.loads(report_bytes)
    assert record["run_status"] == "failed"
    assert record["failure_phase"] == "identity"
    assert record["failure_code"] == "KNOWLEDGE_INDEX_BUSY"
    assert record["identity"]["run_state"]["status"] == "changed"
    observation = record["failure_observation"]
    assert observation["phase"] == "identity"
    assert observation["status"] == "verified"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["run_state"]["withdrawal"]["status"] == "present"
    withdrawal = record["identity"]["run_state"]["withdrawal"]
    assert withdrawal["status"] == "changed"
    assert withdrawal["persisted_count"] is None
    assert withdrawal["effective_denied_count"] is None
    assert withdrawal["effective_denied_ids_sha256"] is None
    assert withdrawal["unavailable_reason"] == "withdrawal state changed during identity capture"
    for marker in (exception_canary, reason_canary, path_canary, "/synthetic/private"):
        assert marker.encode() not in report_bytes

    audit_path = env.home / "logs" / "workbench.jsonl"
    audit_bytes = audit_path.read_bytes()
    assert audit_bytes
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    for marker in (exception_canary, reason_canary, path_canary, "/synthetic/private"):
        assert marker not in audit_text
    audit_records = [json.loads(line) for line in audit_text.splitlines()]
    matching = [
        item for item in audit_records
        if item.get("command") == "knowledge.bench"
        and item.get("error_code") == "KNOWLEDGE_INDEX_BUSY"
        and item.get("event_id") == event_id
    ]
    assert matching


def test_http_fetch_and_failed_source_isolation(knowledge_env: KnowledgeEnv) -> None:
    served = knowledge_env.root / "served"
    served.mkdir()
    (served / "page.html").write_text(
        "<html><head><title>Served page</title></head><body><div id='mw-content-text'>"
        "<p>The plane-wave cutoff ENCUT is set in INCAR.</p></div></body></html>",
        encoding="utf-8",
    )

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(served), **kwargs)

        def log_message(self, *args):  # keep pytest output clean
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        documents = (
            f"""
[[documents]]
id = "doc-http"
source_id = "vasp-wiki"
title = "Served ENCUT"
url = "http://127.0.0.1:{port}/page.html"
topics = ["convergence"]
parameters = ["ENCUT"]
version_status = "unknown"

[[documents]]
id = "doc-missing"
source_id = "vasp-wiki"
title = "Missing"
url = "http://127.0.0.1:{port}/missing.html"
topics = ["convergence"]
version_status = "unknown"
"""
        )
        knowledge_env.configure(documents)
        workbench = Workbench.from_config(home=knowledge_env.home)
        payload = workbench.call("knowledge.fetch").to_jsonable()
        assert payload["status"] == "ok"
        by_id = {item["document_id"]: item for item in payload["data"]["documents"]}
        assert by_id["doc-http"]["status"] == "parsed"
        assert by_id["doc-missing"]["status"] == "failed"
        assert by_id["doc-missing"]["error_code"] == "KNOWLEDGE_FETCH_FAILED"
        hits = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"]
        assert any(hit["document_id"] == "doc-http" for hit in hits)
    finally:
        server.shutdown()
        server.server_close()


def test_concurrent_readers_see_a_consistent_generation(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    results: list[tuple[str, int]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            for _ in range(5):
                data = _data(workbench.call("knowledge.search", query="ENCUT"))
                results.append((data["generation_id"], len(data["hits"])))
        except BaseException as exc:  # noqa: BLE001 - surfaced by the assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    assert len(results) == 40
    assert len({generation for generation, _ in results}) == 1
    assert all(count >= 1 for _, count in results)


def test_corrupt_index_is_reported_and_rebuilt(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("a.md", "# A\n\nText about ENCUT.\n")
    knowledge_env.configure(_document("doc-a", "A", path, parameters=("ENCUT",)))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    active = json.loads((knowledge_env.output / "knowledge" / "active.json").read_text(encoding="utf-8"))
    database = knowledge_env.output / active["db_relative_path"]
    database.write_bytes(b"this is not a sqlite database")
    assert _code(workbench.call("knowledge.search", query="ENCUT")) in {
        "KNOWLEDGE_SCHEMA_INVALID",
        "KNOWLEDGE_INDEX_UNAVAILABLE",
    }
    rebuilt = workbench.call("knowledge.rebuild")
    assert rebuilt.status.value == "ok", rebuilt.to_jsonable()
    assert _data(workbench.call("knowledge.search", query="ENCUT"))["hits"]


def test_local_path_escape_is_rejected(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("inside.md", "# Inside\n\nENCUT text.\n")
    documents = _document("doc-inside", "Inside", path) + """
[[documents]]
id = "doc-escape"
source_id = "vasp-wiki"
title = "Escape"
local_path = "../outside.md"
topics = ["convergence"]
version_status = "unknown"
"""
    knowledge_env.configure(documents)
    workbench = Workbench.from_config(home=knowledge_env.home)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok"
    for item in payload["data"]["documents"]:
        if item["document_id"] == "doc-escape":
            assert item["status"] == "failed"
            assert item["error_code"] in {"PATH_INVALID", "PATH_OUTSIDE_WORKSPACE"}
            break
    else:  # pragma: no cover - the document must be reported
        raise AssertionError(payload)


@pytest.mark.subprocess
def test_cli_and_mcp_match_python(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, workbench = corpus
    python_payload = workbench.call("knowledge.search", query="ENCUT", limit=2).to_jsonable()

    cli = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(env.home),
            "--json",
            "knowledge",
            "search",
            "ENCUT",
            "--limit",
            "2",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "DFTW_HOME": str(env.home)},
        timeout=60,
        check=False,
    )
    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout) == python_payload

    mcp_payload = _mcp_tool(env.home, "knowledge_search", {"query": "ENCUT", "limit": 2})
    assert mcp_payload == python_payload


def _read_message(proc: subprocess.Popen[str]) -> dict:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout"
    return json.loads(line)


def _mcp_tool(home: Path, name: str, arguments: dict) -> dict:
    env = {**os.environ, "DFTW_HOME": str(home)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        _read_message(proc)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        called = _read_message(proc)
        assert called["result"]["isError"] is False
        return json.loads(called["result"]["content"][0]["text"])
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=15)
        if proc.stderr:
            proc.stderr.close()


# --------------------------------------------------------------- OCR and identity

REPO_ROOT = Path(__file__).resolve().parent.parent
PDF_PYTHON = os.environ.get("DFTW_TEST_PDF_PYTHON") or pdf_fixtures.default_pdf_python()
OCR_SITE = os.environ.get("DFTW_TEST_OCR_SITE") or str(REPO_ROOT / ".ocr-site")
requires_pdf = pytest.mark.skipif(
    not Path(PDF_PYTHON).is_file(), reason="a configured PDF interpreter is required"
)
requires_ocr = pytest.mark.skipif(
    not (Path(PDF_PYTHON).is_file() and Path(OCR_SITE).is_dir()),
    reason="a local OCR backend (interpreter + site packages) is required",
)





def _pdf_workspace(tmp_path: Path, names: tuple[str, ...], options: dict) -> tuple[KnowledgeEnv, Workbench]:
    env = KnowledgeEnv(tmp_path / "pdf-env")
    fixture_dir = tmp_path / "pdf-fixtures"
    assert pdf_fixtures.build(PDF_PYTHON, fixture_dir), "PDF fixture generation failed"
    documents = ""
    for name in names:
        source = fixture_dir / name
        if not source.is_file():
            continue
        shutil.copyfile(source, env.docs / name)
        documents += _document(f"doc-{source.stem}", source.stem, f"docs/{name}", parameters=("ENCUT",))
    manifest_source = REPO_ROOT / "knowledge" / "catalog" / "ocr-model.json"
    if manifest_source.is_file():
        (env.workspace / "catalog").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest_source, env.workspace / "catalog" / "ocr-model.json")
    env.configure(documents, options)
    workbench = Workbench.from_config(home=env.home)
    return env, workbench


def _ocr_options(**overrides) -> dict:
    options = {
        "pdf_python_executable": PDF_PYTHON,
        "ocr_enabled": True,
        "ocr_python_executable": PDF_PYTHON,
        "ocr_site_packages": OCR_SITE,
        "ocr_engine": "rapidocr",
        "ocr_model_manifest": "catalog/ocr-model.json",
        "ocr_dpi": 150,
        "ocr_min_native_chars": 40,
        "ocr_max_pages": 5,
        "ocr_timeout_seconds": 120,
        "ocr_max_chars_per_page": 8000,
    }
    options.update(overrides)
    return options


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_ocr
def test_mixed_pdf_keeps_native_text_and_adds_ocr(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("text_only.pdf", "mixed_native_scan.pdf", "scan_only_en.pdf", "scan_only_zh.pdf"), _ocr_options()
    )
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    mixed = _manifest(env, "doc-mixed_native_scan")
    pages = mixed["extraction"]["pages"]
    assert pages[0]["method"] == "native"
    assert pages[1]["method"] == "ocr"
    assert pages[1]["confidence"] and pages[1]["confidence"] > 0.5
    assert mixed["extraction"]["ocr"]["engine"] == "rapidocr-onnxruntime"
    assert mixed["extraction"]["ocr"]["models"]
    document_text = (env.output / "knowledge" / "normalized" / "doc-mixed_native_scan" /
                     mixed["revision_id"] / "document.txt").read_text(encoding="utf-8")
    assert "Draft note" in document_text  # native layer preserved
    assert any(page["image"] for page in pages)
    images = [Path(page["image"]) for page in pages if page["image"]]
    assert images and all(image.is_file() for image in images)
    assert any("OCR" in warning for warning in mixed["warnings"])

    scroll = workbench.call("knowledge.search", query="ENCUT convergence").to_jsonable()
    hits = [hit for hit in scroll["data"]["hits"] if hit["document_id"] == "doc-mixed_native_scan"]
    assert hits
    assert hits[0]["extraction"]["method"] in {"ocr", "native+ocr", "mixed"}
    assert any("OCR" in warning for warning in hits[0]["warnings"])

    zh = workbench.call("knowledge.search", query="截断能 收敛 测试").to_jsonable()
    zh_hits = [hit for hit in zh["data"]["hits"] if hit["document_id"] == "doc-scan_only_zh"]
    if (tmp_path / "pdf-fixtures" / "scan_only_zh.pdf").is_file():
        assert zh_hits
        assert any("\u4e00" <= char <= "\u9fff" for char in zh_hits[0]["snippet"])


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_pdf
def test_ocr_disabled_keeps_native_and_reports_scanned_page(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path,
        ("mixed_native_scan.pdf", "scan_only_en.pdf"),
        {"pdf_python_executable": PDF_PYTHON, "ocr_enabled": False},
    )
    payload = workbench.call("knowledge.fetch").to_jsonable()
    results = {item["document_id"]: item for item in payload["data"]["documents"]}
    assert results["doc-mixed_native_scan"]["status"] == "parsed"
    assert results["doc-scan_only_en"]["status"] == "failed"
    assert results["doc-scan_only_en"]["error_code"] == "KNOWLEDGE_OCR_UNAVAILABLE"
    mixed = _manifest(env, "doc-mixed_native_scan")
    assert mixed["extraction"]["pages"][0]["method"] == "native"
    assert mixed["extraction"]["pages"][1]["method"] == "none"
    assert any("OCR" in warning for warning in mixed["warnings"])


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_pdf
def test_ocr_backend_missing_keeps_native_and_fails_scanned(tmp_path: Path) -> None:
    options = _ocr_options(ocr_python_executable=str(tmp_path / "missing-python.exe"))
    env, workbench = _pdf_workspace(tmp_path, ("mixed_native_scan.pdf", "scan_only_en.pdf"), options)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    results = {item["document_id"]: item for item in payload["data"]["documents"]}
    assert results["doc-mixed_native_scan"]["status"] == "parsed"
    assert results["doc-scan_only_en"]["status"] == "failed"
    assert results["doc-scan_only_en"]["error_code"] == "KNOWLEDGE_OCR_UNAVAILABLE"
    mixed = _manifest(env, "doc-mixed_native_scan")
    assert mixed["extraction"]["pages"][0]["method"] == "native"
    assert "Draft note" in (env.output / "knowledge" / "normalized" / "doc-mixed_native_scan" /
                            mixed["revision_id"] / "document.txt").read_text(encoding="utf-8")


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_pdf
def test_ocr_page_limit_is_reported_not_silent(tmp_path: Path) -> None:
    options = _ocr_options(ocr_max_pages=0)
    env, workbench = _pdf_workspace(tmp_path, ("mixed_native_scan.pdf",), options)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    mixed = _manifest(env, "doc-mixed_native_scan")
    assert mixed["extraction"]["pages"][1]["method"] == "none"
    assert "OCR page limit" in mixed["extraction"]["pages"][1]["reason"] or any(
        "OCR page limit" in warning for warning in mixed["warnings"]
    )


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_pdf
def test_bad_pdf_reports_stable_error(tmp_path: Path) -> None:
    env = KnowledgeEnv(tmp_path / "bad-pdf")
    (env.docs / "broken.pdf").write_bytes(b"%PDF-1.7 not really a pdf")
    env.configure(_document("doc-broken", "broken", "docs/broken.pdf"), {"pdf_python_executable": PDF_PYTHON})
    workbench = Workbench.from_config(home=env.home)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = {item["document_id"]: item for item in payload["data"]["documents"]}["doc-broken"]
    assert result["status"] == "failed"
    assert result["error_code"] in {"KNOWLEDGE_PARSE_FAILED", "KNOWLEDGE_PDF_UNAVAILABLE"}
    assert workbench.call("knowledge.status").status.value == "ok"




# --------------------------------------------------------------- immutability and limits




def _revision_manifests(env: KnowledgeEnv, document_id: str) -> list[dict]:
    paths = (env.output / "knowledge" / "normalized" / document_id).glob("*/manifest.json")
    return [json.loads(path.read_text(encoding="utf-8")) for path in paths]


def test_force_never_rewrites_a_published_revision(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("immutable.md", "# ENCUT\n\nENCUT convergence text.\n")
    knowledge_env.configure(_document("doc-immutable", "Immutable", path, parameters=("ENCUT",)))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch", force=True).status.value == "ok"
    manifest = _manifest(knowledge_env, "doc-immutable")
    before = _normalized_snapshot(knowledge_env, "doc-immutable", manifest["revision_id"])

    result = workbench.call("knowledge.fetch", document_ids=["doc-immutable"], force=True).to_jsonable()
    assert result["status"] == "ok"
    assert result["data"]["documents"][0]["status"] == "unchanged"
    after = _normalized_snapshot(knowledge_env, "doc-immutable", manifest["revision_id"])
    assert before == after


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_ocr
def test_ocr_failure_then_success_creates_new_revision_and_keeps_old_text(tmp_path: Path) -> None:
    empty_site = tmp_path / "empty-ocr-site"
    empty_site.mkdir()
    options = _ocr_options(ocr_site_packages=str(empty_site))
    env, workbench = _pdf_workspace(tmp_path, ("mixed_native_scan.pdf",), options)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    first = _manifest(env, "doc-mixed_native_scan")
    assert first["extraction"]["summary"]["ocr_pages"] == 0
    first_snapshot = _normalized_snapshot(env, "doc-mixed_native_scan", first["revision_id"])
    hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    old_text = _data(
        workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    )["text"]

    env.configure(
        _document("doc-mixed_native_scan", "mixed_native_scan", "docs/mixed_native_scan.pdf", parameters=("ENCUT",)),
        _ocr_options(),
    )
    workbench = Workbench.from_config(home=env.home)
    assert workbench.call("knowledge.fetch", document_ids=["doc-mixed_native_scan"], force=True).status.value == "ok"
    manifests = _revision_manifests(env, "doc-mixed_native_scan")
    assert len(manifests) == 2
    second = next(item for item in manifests if item["revision_id"] != first["revision_id"])
    assert second["extraction"]["summary"]["ocr_pages"] >= 1
    assert _normalized_snapshot(env, "doc-mixed_native_scan", first["revision_id"]) == first_snapshot
    historical = _data(
        workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    )
    assert historical["text"] == old_text
    assert historical["stale"] is True


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_ocr
def test_pdf_page_limit_is_part_of_revision_identity(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("mixed_native_scan.pdf",), _ocr_options(pdf_max_pages=1)
    )
    assert workbench.call("knowledge.fetch").status.value == "ok"
    first = _manifest(env, "doc-mixed_native_scan")
    first_snapshot = _normalized_snapshot(env, "doc-mixed_native_scan", first["revision_id"])
    assert len(first["extraction"]["pages"]) == 1

    env.configure(
        _document("doc-mixed_native_scan", "mixed", "docs/mixed_native_scan.pdf", parameters=("ENCUT",)),
        _ocr_options(pdf_max_pages=2),
    )
    workbench = Workbench.from_config(home=env.home)
    assert workbench.call("knowledge.fetch", document_ids=["doc-mixed_native_scan"], force=True).status.value == "ok"
    second = _manifest(env, "doc-mixed_native_scan")
    assert second["revision_id"] != first["revision_id"]
    assert len(second["extraction"]["pages"]) == 2
    assert _normalized_snapshot(env, "doc-mixed_native_scan", first["revision_id"]) == first_snapshot


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_ocr
def test_ocr_character_limit_is_part_of_revision_identity(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("scan_only_en.pdf",), _ocr_options(ocr_max_chars_per_page=120)
    )
    assert workbench.call("knowledge.fetch").status.value == "ok"
    first = _manifest(env, "doc-scan_only_en")
    first_snapshot = _normalized_snapshot(env, "doc-scan_only_en", first["revision_id"])
    assert first["counts"]["characters"] <= 400

    env.configure(
        _document("doc-scan_only_en", "scan", "docs/scan_only_en.pdf", parameters=("ENCUT",)),
        _ocr_options(ocr_max_chars_per_page=8000),
    )
    workbench = Workbench.from_config(home=env.home)
    assert workbench.call("knowledge.fetch", document_ids=["doc-scan_only_en"], force=True).status.value == "ok"
    second = _manifest(env, "doc-scan_only_en")
    assert second["revision_id"] != first["revision_id"]
    assert second["counts"]["characters"] > first["counts"]["characters"]
    assert _normalized_snapshot(env, "doc-scan_only_en", first["revision_id"]) == first_snapshot


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_ocr
def test_ocr_model_manifest_mismatch_blocks_ocr(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("scan_only_en.pdf", "text_only.pdf"), _ocr_options()
    )
    manifest_path = env.workspace / "catalog" / "ocr-model.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["models"][0]["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    payload = workbench.call("knowledge.fetch").to_jsonable()
    results = {item["document_id"]: item for item in payload["data"]["documents"]}
    assert results["doc-scan_only_en"]["status"] == "failed"
    assert results["doc-scan_only_en"]["error_code"] == "KNOWLEDGE_OCR_MODEL_MISMATCH"
    assert results["doc-text_only"]["status"] == "parsed"
    status = workbench.call("knowledge.status").to_jsonable()["data"]
    assert status["pdf_backend"]["ocr"]["identity_status"] == "mismatch"


def test_pypdf_fallback_respects_page_and_char_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    module_path = REPO_ROOT / "src" / "dft_workbench" / "plugins" / "knowledge" / "pdf_worker.py"
    spec = importlib.util.spec_from_file_location("knowledge_pdf_worker", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class FakePage:
        def extract_text(self) -> str:
            return "ENCUT " * 100

    class FakeReader:
        pages = [FakePage() for _ in range(5)]
        metadata = {}
        is_encrypted = False

    fake = types.ModuleType("pypdf")
    fake.PdfReader = lambda path: FakeReader()  # type: ignore[attr-defined]
    fake.__version__ = "test"  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pypdf", fake)
    payload = module._native_pypdf("ignored.pdf", {"max_pages": 2, "max_chars_per_page": 100})
    assert payload["ok"] is True
    assert len(payload["pages"]) == 2
    assert payload["page_count"] == 5
    assert len(payload["pages"][0]["text"]) == 100
    assert payload["pages"][0]["truncated"] is True
    assert any("first 2 of 5 pages" in warning for warning in payload["warnings"])


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_pdf
def test_blank_pdf_is_reported_not_indexed(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("blank.pdf",), {"pdf_python_executable": PDF_PYTHON, "ocr_enabled": False}
    )
    payload = workbench.call("knowledge.fetch").to_jsonable()
    document = payload["data"]["documents"][0]
    assert document["status"] == "failed"
    assert document["error_code"] == "KNOWLEDGE_OCR_UNAVAILABLE"


@pytest.mark.external_backend
@pytest.mark.subprocess
@requires_ocr
def test_missing_ocr_manifest_blocks_ocr(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("scan_only_en.pdf",), _ocr_options(ocr_model_manifest="catalog/missing.json")
    )
    document = workbench.call("knowledge.fetch").to_jsonable()["data"]["documents"][0]
    assert document["status"] == "failed"
    assert document["error_code"] == "KNOWLEDGE_OCR_UNAVAILABLE"
    status = workbench.call("knowledge.status").to_jsonable()["data"]
    assert status["pdf_backend"]["ocr"]["identity_status"] == "unavailable"


def test_ocr_timeout_is_reported(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dft_workbench.plugins.knowledge import parsers

    image = tmp_path / "page.png"
    image.write_bytes(b"not-a-real-png")
    site = tmp_path / "ocr-site"
    site.mkdir()
    warnings: list[str] = []

    def timeout(*args, **kwargs):
        raise parsers.subprocess.TimeoutExpired(cmd="ocr", timeout=10)

    monkeypatch.setattr(parsers.subprocess, "run", timeout)
    payload, code = parsers._run_ocr_worker(
        [{"number": 1, "image": str(image)}],
        ocr={
            "python_executable": sys.executable,
            "site_packages": str(site),
            "timeout_seconds": 10,
            "max_chars_per_page": 8000,
        },
        warnings=warnings,
    )
    assert payload is None
    assert code == "KNOWLEDGE_OCR_FAILED"
    assert any("time limit" in warning for warning in warnings)


def test_worker_identity_comparison_is_strict() -> None:
    from dft_workbench.plugins.knowledge.parsers import _identity_matches

    actual = {
        "engine": "rapidocr-onnxruntime",
        "engine_version": "1.3.25",
        "backend": "onnxruntime",
        "backend_version": "1.31.1",
        "config_sha256": "a" * 64,
        "models": [{"name": "m.onnx", "sha256": "b" * 64, "bytes": 10}],
    }
    expected = json.loads(json.dumps(actual))
    assert _identity_matches(actual, expected) is True
    changed = json.loads(json.dumps(expected))
    changed["models"][0]["sha256"] = "c" * 64
    assert _identity_matches(actual, changed) is False
    changed = json.loads(json.dumps(expected))
    changed["backend_version"] = "1.31.0"
    assert _identity_matches(actual, changed) is False
    assert _identity_matches(actual, {}) is False


def test_install_script_rejects_archive_path_escape() -> None:
    module_path = REPO_ROOT / "knowledge" / "scripts" / "install_ocr_site.py"
    spec = importlib.util.spec_from_file_location("install_ocr_site", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._safe_member("rapidocr_onnxruntime/models/a.onnx") is True
    for unsafe in ("../escape.py", "/absolute.py", "C:/drive.py", "a\\b.py", "a/../../b.py", ""):
        assert module._safe_member(unsafe) is False
    assert len(module.PACKAGES) == 9
    assert all(len(item["sha256"]) == 64 for item in module.PACKAGES)
    assert len(module.MODELS) == 3


def test_lock_is_thread_owned_and_requires_explicit_recovery(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, _ = corpus
    from dft_workbench.core.errors import WorkbenchError
    from dft_workbench.plugins.knowledge.store import LOCK_NAME, DataRoot

    data = DataRoot(env.output)
    seen: list[str] = []

    def other_thread() -> None:
        try:
            with data.writer_lock():
                seen.append("acquired")
        except WorkbenchError as exc:
            seen.append(exc.code)

    with data.writer_lock():
        thread = threading.Thread(target=other_thread)
        thread.start()
        thread.join()
    assert seen == ["KNOWLEDGE_INDEX_BUSY"]

    lock_path = data.locks_dir / LOCK_NAME
    lock_path.write_text(json.dumps({"pid": 1, "created_at": "2026-11-10T00:00:00+00:00"}), encoding="utf-8")
    old = time.time() - 7 * 3600
    os.utime(lock_path, (old, old))
    try:
        with data.writer_lock():
            raise AssertionError("an old lock must not be stolen automatically")
    except WorkbenchError as exc:
        assert exc.code == "KNOWLEDGE_INDEX_BUSY"
    released = data.force_unlock(reason="test recovery", older_than_seconds=3600)
    assert released["released"] is True
    assert not lock_path.exists()

    lock_path.write_text(json.dumps({"pid": 1}), encoding="utf-8")
    try:
        data.force_unlock(reason="too young", older_than_seconds=3600)
        raise AssertionError("a young lock must not be released")
    except WorkbenchError as exc:
        assert exc.code == "KNOWLEDGE_INDEX_BUSY"
    lock_path.unlink(missing_ok=True)


@pytest.mark.subprocess
def test_second_process_is_rejected_while_lock_is_held(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    env, _ = corpus
    from dft_workbench.plugins.knowledge.store import DataRoot

    data = DataRoot(env.output)
    with data.writer_lock():
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "dft_workbench",
                "--home",
                str(env.home),
                "--json",
                "knowledge",
                "rebuild",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            check=False,
        )
    assert completed.returncode == 2, completed.stdout[-500:] + completed.stderr[-500:]
    assert "KNOWLEDGE_INDEX_BUSY" in completed.stdout


def test_runtime_bench_records_search_response_identity_mismatch_and_audit_event(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )
    data_root = DataRoot(env.output)
    active_before = data_root.active_path.read_bytes()
    original_search = SearchService.search
    response_generation = "generation-runtime-intermediate"
    (env.root / "active-before.bin").write_bytes(active_before)
    body_canary = "SEARCH_RESPONSE_BODY_CANARY"

    def return_intermediate_response(self: SearchService, params: dict) -> ResultEnvelope:
        result = original_search(self, params)
        data = dict(result.data)
        data["generation_id"] = response_generation
        data["index_revision"] = 8
        data["hits"] = [{**hit, "snippet": body_canary} for hit in data["hits"]]
        return result.model_copy(update={"data": data})

    monkeypatch.setattr(SearchService, "search", return_intermediate_response)
    payload = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1).to_jsonable()
    envelope_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    (env.root / "runtime-result-envelope.json").write_bytes(envelope_bytes)

    assert payload["status"] == "error"
    error = payload["errors"][0]
    assert error["code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    event_id = error["details"]["event_id"]
    assert type(event_id) is str and event_id
    assert body_canary not in json.dumps(payload)
    report_paths = list((env.output / "knowledge" / "reports").glob("bench-*.json"))
    assert len(report_paths) == 1
    report_bytes = report_paths[0].read_bytes()
    report = json.loads(report_bytes)
    assert report["run_status"] == "failed"
    assert report["failure_phase"] == "quality"
    assert report["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert report["identity"]["index"]["generation_id"] != response_generation
    assert report["partial_quality"]["index_observations"] == [
        {"generation_id": response_generation, "index_revision": 8}
    ]
    assert "partial_latency" not in report
    observation = report["failure_observation"]
    assert observation["source"] == "search_response"
    assert observation["phase"] == "quality"
    assert observation["status"] == "mismatch"
    assert observation["comparison"] == "differs_from_initial_identity"
    assert observation["search_response_identity"] == {
        "generation_id": response_generation,
        "index_revision": 8,
    }
    assert observation["run_state"] is None
    assert observation["runtime_state_observation"] == "not_observed"
    assert body_canary.encode() not in report_bytes
    assert body_canary.encode() not in envelope_bytes
    active_after = data_root.active_path.read_bytes()
    assert active_after == active_before
    (env.root / "active-after.bin").write_bytes(active_after)

    audit_bytes = (env.home / "logs" / "workbench.jsonl").read_bytes()
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    assert audit_bytes and body_canary not in audit_text
    assert response_generation not in audit_text
    audit_records = [json.loads(line) for line in audit_text.splitlines()]
    assert any(
        record.get("command") == "knowledge.bench"
        and record.get("error_code") == ErrorCode.KNOWLEDGE_INDEX_BUSY
        and record.get("event_id") == event_id
        for record in audit_records
    )


@pytest.mark.parametrize("invalid_identity", ["bool", "missing", "wrong_type", "canary"])
def test_runtime_bench_fails_closed_on_invalid_latency_response_identity(
    invalid_identity: str,
    corpus: tuple[KnowledgeEnv, Workbench],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )
    data_root = DataRoot(env.output)
    active_before = data_root.active_path.read_bytes()
    original_search = SearchService.search
    calls = 0
    canary = "C:\\synthetic\\private\\TOKEN_CANARY BODY_CANARY\n"
    (env.root / "invalid-identity-case.txt").write_text(invalid_identity, encoding="ascii")
    (env.root / "active-before.bin").write_bytes(active_before)

    def return_invalid_latency_identity(self: SearchService, params: dict) -> ResultEnvelope:
        nonlocal calls
        calls += 1
        result = original_search(self, params)
        if calls == 1:  # keep the quality response valid
            return result
        data = dict(result.data)
        if invalid_identity == "bool":
            data["index_revision"] = True
        elif invalid_identity == "missing":
            data.pop("index_revision", None)
        elif invalid_identity == "wrong_type":
            data["generation_id"] = ["GENERATION_LIST_CANARY"]
            data["index_revision"] = "REVISION_TYPE_CANARY"
        else:
            data["generation_id"] = canary
        return result.model_copy(update={"data": data})

    monkeypatch.setattr(SearchService, "search", return_invalid_latency_identity)
    payload = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=2).to_jsonable()
    envelope_bytes = json.dumps(payload, ensure_ascii=True, sort_keys=True).encode("utf-8")
    (env.root / "runtime-result-envelope.json").write_bytes(envelope_bytes)

    assert calls == 3
    assert payload["status"] == "error"
    error = payload["errors"][0]
    assert error["code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    event_id = error["details"]["event_id"]
    assert type(event_id) is str and event_id
    report_path = next((env.output / "knowledge" / "reports").glob("bench-*.json"))
    report_bytes = report_path.read_bytes()
    report = json.loads(report_bytes)
    assert report["run_status"] == "failed"
    assert report["failure_phase"] == "latency"
    assert report["failure_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    initial_generation = report["identity"]["index"]["generation_id"]
    initial_revision = report["identity"]["index"]["index_revision"]
    assert type(initial_generation) is str
    assert type(initial_revision) is int
    assert report["partial_quality"]["index_observations"] == [
        {
            "generation_id": initial_generation,
            "index_revision": initial_revision,
        }
    ]
    partial_latency = report["partial_latency"]
    assert partial_latency["samples"] == 2
    assert partial_latency["index_observations"] == []
    assert "_invalid_index_observation_count" not in partial_latency
    observation = report["failure_observation"]
    assert observation["source"] == "search_response"
    assert observation["phase"] == "latency"
    assert observation["status"] == "unavailable"
    assert observation["comparison"] == "invalid_search_response_identity"
    assert observation["error_code"] == ErrorCode.KNOWLEDGE_INDEX_BUSY
    assert observation["search_response_identity"] == {"generation_id": None, "index_revision": None}
    assert observation["run_state"] is None
    assert observation["runtime_state_observation"] == "not_observed"
    active_after = data_root.active_path.read_bytes()
    (env.root / "active-after.bin").write_bytes(active_after)
    assert active_before == active_after

    for sensitive_value in (canary, "TOKEN_CANARY", "BODY_CANARY", "GENERATION_LIST_CANARY", "REVISION_TYPE_CANARY"):
        assert sensitive_value.encode("utf-8") not in envelope_bytes
        assert sensitive_value.encode("utf-8") not in report_bytes

    audit_bytes = (env.home / "logs" / "workbench.jsonl").read_bytes()
    audit_text = audit_bytes.decode("utf-8", errors="strict")
    assert audit_bytes
    assert all(value not in audit_text for value in ("TOKEN_CANARY", "BODY_CANARY", "REVISION_TYPE_CANARY"))
    audit_records = [json.loads(line) for line in audit_text.splitlines()]
    assert any(
        record.get("command") == "knowledge.bench"
        and record.get("error_code") == ErrorCode.KNOWLEDGE_INDEX_BUSY
        and record.get("event_id") == event_id
        for record in audit_records
    )


def test_runtime_bench_keeps_stable_expected_search_errors_in_quality_and_latency(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    (env.workspace / "bench-queries.toml").write_text(
        '[[queries]]\nid="a1"\nquery="ENCUT"\nexpect=["doc-encut"]\n', encoding="utf-8"
    )

    def expected_search_failure(self: SearchService, params: dict) -> ResultEnvelope:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "fixed synthetic failure")

    monkeypatch.setattr(SearchService, "search", expected_search_failure)
    payload = workbench.call("knowledge.bench", queries_path="bench-queries.toml", repeats=1).to_jsonable()

    assert payload["status"] == "ok"
    report_path = env.output / payload["data"]["report_path"]
    record = json.loads(report_path.read_bytes())
    assert record["run_status"] == "completed"
    assert record["quality"]["execution_errors"] == 1
    assert record["latency"]["execution_errors"] == 1
    assert "failure_observation" not in record


def test_default_pdf_python_requires_pymupdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_venv = tmp_path / ".venv-sumo"
    fake_python = fake_venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    fake_python.parent.mkdir(parents=True)
    fake_python.write_text("", encoding="utf-8")
    fake_module = tmp_path / "tests" / "pdf_fixtures.py"
    fake_module.parent.mkdir(parents=True)
    monkeypatch.setattr(pdf_fixtures, "__file__", str(fake_module))
    monkeypatch.setattr(pdf_fixtures, "has_pymupdf", lambda _path: False)
    assert pdf_fixtures.default_pdf_python() == ""
    monkeypatch.setattr(pdf_fixtures, "has_pymupdf", lambda path: path == str(fake_python))
    assert pdf_fixtures.default_pdf_python() == str(fake_python)
