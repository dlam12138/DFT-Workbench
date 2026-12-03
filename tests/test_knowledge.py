from __future__ import annotations

import ctypes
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
from unittest.mock import Mock

import pdf_fixtures
import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.models import ResultEnvelope
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.plugins.knowledge.catalog import load_catalog
from dft_workbench.plugins.knowledge.chunking import Block, chunk_blocks
from dft_workbench.plugins.knowledge.mineru_worker import ENGINE_CONFIG, REQUIRED_MODEL_PATHS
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

VOCABULARY = """
schema_version = "1.0"
strategy_version = "cjk-seg-v1"

[[parameters]]
name = "ENCUT"
topic = "convergence"
aliases = ["cutoff energy"]
zh = ["截断能"]
summary = "Plane-wave cutoff."

[[parameters]]
name = "ISMEAR"
topic = "scf"
aliases = ["smearing method"]
zh = ["展宽"]
summary = "Occupation smearing."

[[terms]]
canonical = "fermi energy"
en = ["Fermi energy", "Fermi level"]
zh = ["费米能", "费米能级"]
"""


def _catalog(documents: str) -> str:
    return (
        """
schema_version = "1.0"
catalog_version = "test-1"

[collections.vasp-preparation]
title = "Test corpus"

[collections.example]
title = "Local test corpus"
access = "local_private"

[sources.vasp-wiki]
title = "Test Wiki"
kind = "official_manual"
collection = "vasp-preparation"

[sources.local]
title = "Local notes"
kind = "local_training"
collection = "example"
access = "local_private"
redistribution = "local_only"

"""
        + documents
    )


def _document(
    document_id: str,
    title: str,
    path: str,
    *,
    source: str = "vasp-wiki",
    topics: tuple[str, ...] = ("convergence",),
    parameters: tuple[str, ...] = (),
    version_status: str = "unknown",
    versions: tuple[str, ...] = (),
    extra: str = "",
) -> str:
    topics_value = "[" + ", ".join(f'"{value}"' for value in topics) + "]"
    params_value = "[" + ", ".join(f'"{value}"' for value in parameters) + "]"
    versions_value = "[" + ", ".join(f'"{value}"' for value in versions) + "]"
    return f"""
[[documents]]
id = "{document_id}"
source_id = "{source}"
title = "{title}"
local_path = "{path}"
topics = {topics_value}
parameters = {params_value}
version_status = "{version_status}"
versions = {versions_value}
{extra}
"""


class KnowledgeEnv:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.home = root / "home"
        self.workspace = root / "workspace"
        self.output = root / "output"
        self.docs = root / "workspace" / "docs"
        self.docs.mkdir(parents=True)
        self.output.mkdir(parents=True)

    def write_doc(self, name: str, text: str) -> str:
        (self.docs / name).write_text(text, encoding="utf-8")
        return f"docs/{name}"

    def configure(self, documents: str, options: dict | None = None) -> Config:
        catalog_dir = self.workspace / "catalog"
        catalog_dir.mkdir(parents=True, exist_ok=True)
        (catalog_dir / "sources.toml").write_text(_catalog(documents), encoding="utf-8")
        (catalog_dir / "vocabulary.toml").write_text(VOCABULARY, encoding="utf-8")
        registry = WorkspaceRegistry(Config.load(home=self.home))
        if "test" not in {item.workspace_id for item in registry.list()}:
            registry.add(name="test", path=self.workspace, workspace_id="test")
        config = Config.load(home=self.home)
        plugin_options = {
            "workspace_id": "test",
            "catalog_path": "catalog/sources.toml",
            "vocabulary_path": "catalog/vocabulary.toml",
            "fetch_delay_ms": 0,
            "fetch_timeout_seconds": 10,
            "pdf_python_executable": "",
        }
        plugin_options.update(options or {})
        config.raw.setdefault("plugins", {})["knowledge"] = plugin_options
        config.raw["security"]["output_root"] = str(self.output)
        config.set_enabled_plugins(["knowledge"])
        return config


@pytest.fixture
def knowledge_env(tmp_path: Path) -> KnowledgeEnv:
    return KnowledgeEnv(tmp_path)


@pytest.fixture
def corpus(knowledge_env: KnowledgeEnv) -> tuple[KnowledgeEnv, Workbench]:
    env = knowledge_env
    encut_path = env.write_doc(
        "encut.md",
        "# ENCUT\n\nENCUT defines the plane-wave energy cutoff.\n\n"
        "## Convergence\n\nThe convergence of the quantity of interest with respect to ENCUT must be checked.\n",
    )
    fold_path = env.write_doc(
        "gaas.md",
        "# GaAs 常规胞\n\nGaAs 常规胞的能带与原胞相比会出现折叠，不应误判为复制异常。\n\n"
        "## 费米能\n\n绘图使用静态 SCF 的费米能作为能量零点。\n",
    )
    smear_path = env.write_doc(
        "smear-unknown.md",
        "# Smearing\n\nSmearing method and SIGMA width change the total energy of a metal.\n",
    )
    old_path = env.write_doc(
        "smear-54.md",
        "# Smearing in VASP 5.4\n\nSmearing method notes that apply to VASP 5.4 only.\n",
    )
    documents = "".join(
        [
            _document("doc-encut", "ENCUT page", encut_path, parameters=("ENCUT",)),
            _document(
                "doc-gaas",
                "GaAs folding note",
                fold_path,
                source="local",
                topics=("bands", "dos"),
                version_status="verified",
                versions=("6.5.0",),
            ),
            _document("doc-smear-unknown", "Smearing notes", smear_path, parameters=("ISMEAR",)),
            _document(
                "doc-smear-54",
                "Smearing 5.4",
                old_path,
                parameters=("ISMEAR",),
                version_status="declared",
                versions=("5.4",),
            ),
        ]
    )
    env.configure(documents)
    workbench = Workbench.from_config(home=env.home)
    fetched = workbench.call("knowledge.fetch")
    assert fetched.status.value == "ok", fetched.to_jsonable()
    return env, workbench


def _data(result) -> dict:
    payload = result.to_jsonable()
    assert payload["status"] in {"ok", "partial", "unknown"}, payload
    return payload["data"]


def _code(result) -> str:
    payload = result.to_jsonable()
    assert payload["status"] in {"invalid", "error"}, payload
    return payload["errors"][0]["code"]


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


def _manifest(env: KnowledgeEnv, document_id: str) -> dict:
    paths = sorted((env.output / "knowledge" / "normalized" / document_id).glob("*/manifest.json"))
    assert paths, document_id
    candidates = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    return max(candidates, key=lambda item: item.get("fetched_at", ""))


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


# ------------------------------------------------------- MinerU adapter
#
# The optional MinerU backend is exercised end to end through its fixed worker,
# but against a restricted fake site: only ``mineru.parser.parse`` and
# ``pypdfium2`` exist, and every distribution identity comes from synthetic
# dist-info. No upstream package, model asset or network access is required.

MINERU_FAKE_VERSIONS = {
    "mineru": "4.2.3",
    "pypdfium2": "5.15.2",
    "docvortex": "0.6.26",
    "onnxruntime-directml": "1.24.4",
    "onnxruntime": "1.24.4",
    "onnxruntime-gpu": "1.24.4",
    "numpy": "2.2.0",
    "pillow": "11.0.0",
}

_FAKE_MINERU_PARSER = '''
import json
from pathlib import Path


def _plan(path):
    data = Path(path).read_bytes()
    _, _, body = data.partition(b"\\n")
    return json.loads(body.decode("utf-8"))


class _Result:
    def __init__(self, payload):
        self._payload = payload

    def to_dict(self, skip_defaults=True):
        return self._payload


def _blocks(items):
    blocks = []
    for item in items:
        if isinstance(item, str):
            blocks.append({"type": "text", "content": [{"type": "text", "content": item}]})
        else:
            blocks.append(item)
    return blocks


def _indexes(page_range, count):
    if not page_range:
        return list(range(count))
    indexes = []
    for part in page_range.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            low, high = part.split("-", 1)
            indexes.extend(range(int(low) - 1, int(high)))
        else:
            indexes.append(int(part) - 1)
    return indexes


def parse(path, *, tier="standard", ocr_mode="auto", image_analysis=True,
          page_range="", source_context=None, vlm_config=None):
    plan = _plan(path)
    pages = plan["pages"]
    if tier == "flash" and ocr_mode == "txt":
        key = "native"
        if plan.get("native_error"):
            raise RuntimeError(plan["native_error"])
    elif tier == "basic" and ocr_mode == "ocr":
        key = "ocr"
        if plan.get("ocr_error"):
            raise RuntimeError(plan["ocr_error"])
    else:
        raise RuntimeError("unexpected tier")
    return _Result({
        "schema": "docvortex.middle",
        "schema_version": "2.0",
        "pages": [
            {"page_idx": index, "blocks": _blocks(pages[index].get(key, []))}
            for index in _indexes(page_range, len(pages))
        ],
    })
'''

_FAKE_PYPDFIUM2 = '''
import json
from pathlib import Path


def _plan(path):
    data = Path(path).read_bytes()
    _, _, body = data.partition(b"\\n")
    return json.loads(body.decode("utf-8"))


class PdfDocument:
    def __init__(self, path, password=None, autoclose=False):
        self._plan = _plan(path)
        self._closed = False

    def __len__(self):
        return len(self._plan["pages"])

    def get_page_size(self, index):
        sizes = self._plan.get("page_sizes") or [[612, 792]] * len(self._plan["pages"])
        return tuple(sizes[index])

    def close(self):
        self._closed = True
'''


def _fake_pdf(plan: dict) -> bytes:
    return b"%PDF-1.7\n" + json.dumps(plan, ensure_ascii=False).encode("utf-8")


def _mineru_fake_site(root: Path) -> Path:
    site = root / "site"
    (site / "mineru").mkdir(parents=True)
    (site / "mineru" / "__init__.py").write_text("__version__ = '4.2.3'\n", encoding="utf-8")
    (site / "mineru" / "parser.py").write_text(_FAKE_MINERU_PARSER, encoding="utf-8")
    (site / "pypdfium2").mkdir()
    (site / "pypdfium2" / "__init__.py").write_text(_FAKE_PYPDFIUM2, encoding="utf-8")
    for name, version in MINERU_FAKE_VERSIONS.items():
        dist_info = site / f"{name.replace('-', '_')}-{version}.dist-info"
        dist_info.mkdir()
        (dist_info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
            encoding="utf-8",
        )
    return site


def _mineru_models(root: Path, *, corrupt: bool = False) -> tuple[Path, list[dict]]:
    repo = root / "MinerU-4_models_onnx"
    declared: dict[str, int] = {}
    models: list[dict] = []
    for index, relative in enumerate(REQUIRED_MODEL_PATHS):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = f"fake-mineru-model-{index:02d}\n".encode()
        path.write_bytes(payload)
        declared[relative] = len(payload)
        models.append(
            {
                "name": f"MinerU-4_models_onnx/{relative}",
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
        )
    (repo / ".mineru_files.json").write_text(
        json.dumps({"version": 1, "files": declared}, sort_keys=True), encoding="utf-8"
    )
    # Normal upstream cache growth outside the payload must not break readiness.
    (repo / ".cache" / "huggingface").mkdir(parents=True)
    (repo / ".cache" / "huggingface" / "blob").write_text("cache", encoding="utf-8")
    (root / ".locks").mkdir()
    (root / ".derived" / "ocr-rec").mkdir(parents=True)
    (root / ".derived" / "ocr-rec" / "cache.bin").write_bytes(b"derived")
    if corrupt:
        first = repo / REQUIRED_MODEL_PATHS[0]
        first.write_bytes(first.read_bytes() + b"tampered")
    models.sort(key=lambda item: item["name"])
    return root, models


def _mineru_manifest(models: list[dict], **overrides) -> dict:
    manifest = {
        "schema_version": "1.0",
        "engine": "mineru",
        "engine_version": "4.2.3",
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "dependencies": dict(MINERU_FAKE_VERSIONS),
        "config": dict(ENGINE_CONFIG),
        "models": models,
    }
    manifest.update(overrides)
    return manifest


def _mineru_workspace(
    tmp_path: Path,
    plan: dict,
    *,
    options: dict | None = None,
    corrupt_models: bool = False,
    manifest_overrides: dict | None = None,
) -> tuple[KnowledgeEnv, Workbench]:
    env = KnowledgeEnv(tmp_path / "mineru-env")
    site = _mineru_fake_site(tmp_path / "mineru-site")
    models, model_list = _mineru_models(tmp_path / "mineru-models", corrupt=corrupt_models)
    manifest = _mineru_manifest(model_list, **(manifest_overrides or {}))
    catalog = env.workspace / "catalog"
    catalog.mkdir(parents=True, exist_ok=True)
    (catalog / "mineru-model.json").write_text(json.dumps(manifest), encoding="utf-8")
    (env.docs / "paper.pdf").write_bytes(_fake_pdf(plan))
    env.configure(
        _document("doc-paper", "Paper", "docs/paper.pdf"),
        {
            "pdf_backend": "mineru",
            "pdf_python_executable": sys.executable,
            "mineru_site_packages": str(site),
            "mineru_model_dir": str(models),
            "mineru_model_manifest": "catalog/mineru-model.json",
            "ocr_enabled": True,
            "ocr_min_native_chars": 40,
            "ocr_max_pages": 12,
            "ocr_max_chars_per_page": 8000,
            "ocr_max_render_pixels": 40_000_000,
            "ocr_dpi": 200,
            "mineru_timeout_seconds": 120,
            **(options or {}),
        },
    )
    return env, Workbench.from_config(home=env.home)


def _two_page_plan() -> dict:
    page_one = (
        "ALPHAPAGEONE native text covers convergence checks, the plane-wave cutoff energy, "
        "and the smearing method used for the total energy series. "
    ) * 5
    return {
        "pages": [
            {"native": [page_one], "ocr": []},
            {
                "native": ["SHORTNATIVETWO"],
                "ocr": [
                    "BETAPAGETWO optical character recognition recovered this scanned sentence "
                    "about the silicon band gap and the total energy of the cell."
                ],
            },
        ],
        "page_sizes": [[612, 792], [612, 792]],
    }


def _short_scan_plan() -> dict:
    return {
        "pages": [
            {"native": [], "ocr": ["BETAPAGETWO scanned text recovered only by OCR."]},
        ],
        "page_sizes": [[612, 792]],
    }


def _fetch_document(payload: dict, document_id: str = "doc-paper") -> dict:
    return {item["document_id"]: item for item in payload["data"]["documents"]}[document_id]


def _normalized_dir(env: KnowledgeEnv, document_id: str, revision_id: str) -> Path:
    return env.output / "knowledge" / "normalized" / document_id / revision_id


def test_page_bound_chunking_keeps_short_second_page_separate() -> None:
    blocks = [
        Block(kind="paragraph", text="A" * 1300, page=1),
        Block(kind="paragraph", text="SHORT PAGE TWO", page=2),
    ]
    _, legacy = chunk_blocks(blocks)
    assert len(legacy) == 1
    assert legacy[0].page == 1
    assert "SHORT PAGE TWO" in legacy[0].text
    _, bounded = chunk_blocks(blocks, page_boundaries=True)
    assert len(bounded) == 2
    assert [chunk.page for chunk in bounded] == [1, 2]
    assert "SHORT PAGE TWO" in bounded[1].text


def test_mineru_two_page_native_and_ocr_keeps_page_numbers(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    result = _fetch_document(payload)
    assert result["status"] == "parsed", result
    manifest = _manifest(env, "doc-paper")
    assert manifest["extraction"]["backend"] == "mineru"
    pages = manifest["extraction"]["pages"]
    assert [page["page"] for page in pages] == [1, 2]
    assert [page["method"] for page in pages] == ["native", "native+ocr"]
    assert manifest["extraction"]["mineru"]["tier_native"] == "flash"
    assert manifest["extraction"]["mineru"]["ocr_mode_native"] == "txt"
    assert manifest["extraction"]["mineru"]["tier_ocr"] == "basic"
    assert manifest["extraction"]["mineru"]["ocr_mode_ocr"] == "ocr"
    assert manifest["extraction"]["mineru"]["ocr_ok"] is True
    pipeline = manifest["pipeline"]
    assert pipeline["policy"] == "mineru-1.0.0"
    assert pipeline["mineru"]["chunker"] == "page-bound-1.0.0"
    assert pipeline["mineru"]["page_boundaries"] is True
    assert pipeline["mineru"]["identity_status"] == "verified"
    assert pipeline["mineru"]["model_status"] == "verified"
    assert len(pipeline["mineru"]["models"]) == len(REQUIRED_MODEL_PATHS)
    assert pipeline["ocr_identity_status"] == "disabled"  # no legacy OCR on this branch

    directory = _normalized_dir(env, "doc-paper", manifest["revision_id"])
    document_text = (directory / "document.txt").read_text(encoding="utf-8")
    assert "ALPHAPAGEONE" in document_text
    assert "BETAPAGETWO" in document_text
    chunks = [
        json.loads(line)
        for line in (directory / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    page_two = [chunk for chunk in chunks if "BETAPAGETWO" in chunk["text"]]
    assert page_two and all(chunk["page"] == 2 for chunk in page_two)
    assert all("BETAPAGETWO" not in chunk["text"] for chunk in chunks if chunk["page"] != 2)

    search = _data(workbench.call("knowledge.search", query="BETAPAGETWO"))
    hit = next(item for item in search["hits"] if item["document_id"] == "doc-paper")
    assert hit["location"]["page"] == 2
    read = _data(
        workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    )
    assert read["location"]["page"] == 2
    assert "BETAPAGETWO" in read["text"]
    assert "ALPHAPAGEONE" not in read["text"]

    shared = _data(workbench.call("knowledge.search", query="total energy", limit=20))
    shared_hits = [hit for hit in shared["hits"] if hit["document_id"] == "doc-paper"]
    assert [hit["location"]["page"] for hit in sorted(shared_hits, key=lambda item: item["location"]["page"])] == [1, 2]
    by_page = {hit["location"]["page"]: hit for hit in shared_hits}
    assert set(by_page) == {1, 2}
    for page, marker in ((1, "ALPHAPAGEONE"), (2, "BETAPAGETWO")):
        hit = by_page[page]
        hit_has_ocr_warning = any("contains OCR text" in warning for warning in hit["warnings"])
        assert hit_has_ocr_warning is (page == 2)
        read = _data(
            workbench.call(
                "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
            )
        )
        assert read["location"]["page"] == page
        assert marker in read["text"]
        assert read["citation"]["document_id"] == "doc-paper"
        assert read["citation"]["revision_id"] == manifest["revision_id"]
        assert read["citation"]["content_sha256"] == manifest["content_sha256"]
        read_has_ocr_warning = any("contains OCR text" in warning for warning in read["warnings"])
        assert read_has_ocr_warning is (page == 2)
    assert any("OCR misreads formulas" in warning for warning in manifest["warnings"])


def test_mineru_status_reports_identity_and_limits(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    data = _data(workbench.call("knowledge.status"))
    backend = data["pdf_backend"]
    assert backend["backend"] == "mineru"
    mineru = backend["mineru"]
    assert mineru["enabled"] is True
    assert mineru["status"] == "verified"
    assert mineru["model_status"] == "verified"
    assert mineru["ocr_effective"] is True
    assert mineru["engine_version"] == "4.2.3"
    assert mineru["dependencies"]["mineru"] == "4.2.3"
    assert mineru["models"] == len(REQUIRED_MODEL_PATHS)
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    assert fetch["status"] == "ok", fetch
    manifest = _manifest(env, "doc-paper")
    assert mineru["model_bytes"] == sum(item["bytes"] for item in manifest["pipeline"]["mineru"]["models"])
    assert mineru["limits"]["pdf_max_pages"] == 400
    assert backend["ocr"]["engine"] == "mineru"
    assert backend["ocr"]["identity_status"] == "verified"


@pytest.mark.parametrize(
    "manifest_overrides",
    [{"engine_version": "4.2.2"}, {"dependencies": MINERU_FAKE_VERSIONS | {"docvortex": "0.6.25"}}],
)
def test_mineru_engine_manifest_mismatch_disables_backend(tmp_path: Path, manifest_overrides: dict) -> None:
    _, workbench = _mineru_workspace(tmp_path, _two_page_plan(), manifest_overrides=manifest_overrides)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "KNOWLEDGE_PDF_UNAVAILABLE"
    assert "4.2.2" not in json.dumps(payload)
    status = _data(workbench.call("knowledge.status"))
    assert status["pdf_backend"]["mineru"]["status"] == "unavailable"
    assert status["pdf_backend"]["mineru"]["enabled"] is True


def test_mineru_model_tamper_keeps_native_text_and_flags_ocr(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _two_page_plan(), corrupt_models=True)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    result = _fetch_document(payload)
    assert result["status"] == "parsed", result
    manifest = _manifest(env, "doc-paper")
    assert manifest["pipeline"]["mineru"]["model_status"] == "model_mismatch"
    assert manifest["extraction"]["pages"][1]["method"] == "native"
    assert "OCR was not available" in manifest["extraction"]["pages"][1]["reason"]
    assert any("do not match" in warning for warning in manifest["warnings"])
    text = (_normalized_dir(env, "doc-paper", manifest["revision_id"]) / "document.txt").read_text(
        encoding="utf-8"
    )
    assert "ALPHAPAGEONE" in text
    assert "BETAPAGETWO" not in text


def test_mineru_model_tamper_never_falls_back_to_legacy_ocr(tmp_path: Path) -> None:
    env, workbench = _mineru_workspace(tmp_path, _short_scan_plan(), corrupt_models=True)
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "KNOWLEDGE_OCR_MODEL_MISMATCH"
    assert "BETAPAGETWO" not in json.dumps(payload)


@pytest.mark.parametrize("with_native", [False, True], ids=["scanned", "mixed"])
@pytest.mark.parametrize(
    ("change", "error_code", "ocr_error"),
    [
        ("remove_directory", ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE, "model_missing"),
        ("remove_file", ErrorCode.KNOWLEDGE_OCR_UNAVAILABLE, "model_missing"),
        ("tamper_file", ErrorCode.KNOWLEDGE_OCR_MODEL_MISMATCH, "model_mismatch"),
    ],
)
def test_mineru_model_changes_after_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_native: bool,
    change: str,
    error_code: ErrorCode,
    ocr_error: str,
) -> None:
    from dft_workbench.plugins.knowledge import build

    plan = _two_page_plan() if with_native else _short_scan_plan()
    if with_native:
        plan["pages"][1]["native"] = []
    env, workbench = _mineru_workspace(tmp_path, plan)
    parse = build.parse_pdf_mineru

    def change_models_then_parse(path, **kwargs):
        assert kwargs["identity"]["status"] == "verified"
        assert kwargs["identity"]["ocr_effective"] is True
        model_dir = Path(kwargs["options"]["mineru_model_dir"])
        model = model_dir / "MinerU-4_models_onnx" / REQUIRED_MODEL_PATHS[0]
        if change == "remove_directory":
            model_dir.rename(model_dir.with_name("removed-models"))
        elif change == "remove_file":
            model.unlink()
        else:
            model.write_bytes(b"x" * model.stat().st_size)
        return parse(path, **kwargs)

    monkeypatch.setattr(build, "parse_pdf_mineru", change_models_then_parse)
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(fetch)
    if not with_native:
        assert result["status"] == "failed"
        assert result["error_code"] == error_code
        assert not list((env.output / "knowledge" / "normalized").rglob("manifest.json"))
        return

    assert result["status"] == "parsed", fetch
    manifest = _manifest(env, "doc-paper")
    extraction = manifest["extraction"]
    assert [page["method"] for page in extraction["pages"]] == ["native", "none"]
    assert extraction["mineru"]["ocr_error"] == ocr_error
    assert extraction["mineru"]["ocr_attempted"] is False
    assert any("native text was preserved" in warning for warning in manifest["warnings"])
    text = (_normalized_dir(env, "doc-paper", manifest["revision_id"]) / "document.txt").read_text("utf-8")
    assert "ALPHAPAGEONE" in text
    assert "BETAPAGETWO" not in text


@pytest.mark.parametrize("failure", ["CreateJobObjectW", "SetInformationJobObject"])
def test_mineru_job_setup_failure_is_unavailable_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failure: str
) -> None:
    from dft_workbench.plugins.knowledge import mineru

    env, workbench = _mineru_workspace(tmp_path, _two_page_plan())
    api = Mock()
    api.CreateJobObjectW.return_value = 123
    api.SetInformationJobObject.return_value = 1
    getattr(api, failure).return_value = 0
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=api))
    popen = Mock(side_effect=AssertionError("worker started without process containment"))
    monkeypatch.setattr(mineru.subprocess, "Popen", popen)

    status = _data(workbench.call("knowledge.status"))["pdf_backend"]["mineru"]
    assert status["status"] == "unavailable"
    assert status["error"] == "MinerU identity probe failed"
    fetch = workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(fetch)["error_code"] == ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE
    assert getattr(api, failure).call_count == 2
    if failure == "SetInformationJobObject":
        assert api.CloseHandle.call_count == 2
    else:
        api.SetInformationJobObject.assert_not_called()
        api.CloseHandle.assert_not_called()
    popen.assert_not_called()
    assert not list((env.output / "knowledge" / "staging" / "mineru").glob("job-*"))
    assert capsys.readouterr() == ("", "")


def test_mineru_fixed_render_dpi_controls_admission_and_revision(tmp_path: Path) -> None:
    plan = {
        "pages": _short_scan_plan()["pages"] * 2,
        "page_sizes": [[360, 360], [360, 361]],
    }
    revisions = []
    for legacy_dpi in (72, 600):
        env, workbench = _mineru_workspace(
            tmp_path / str(legacy_dpi),
            plan,
            options={"ocr_dpi": legacy_dpi, "ocr_max_render_pixels": 1_000_000},
        )
        status = _data(workbench.call("knowledge.status"))["pdf_backend"]
        assert status["ocr"]["limits"]["dpi"] == 200
        assert status["mineru"]["limits"]["ocr_dpi"] == 200
        fetch = workbench.call("knowledge.fetch").to_jsonable()
        assert fetch["status"] == "ok", fetch
        manifest = _manifest(env, "doc-paper")
        assert manifest["pipeline"]["ocr_dpi"] == 200
        assert manifest["pipeline"]["mineru"]["limits"]["ocr_dpi"] == 200
        revisions.append((manifest["pipeline"]["fingerprint"], manifest["revision_id"]))
        first, second = manifest["extraction"]["pages"]
        assert first["method"] == "ocr"
        assert second["method"] == "none"
        assert second["reason"] == "page exceeds the OCR pixel limit"
    assert revisions[0] == revisions[1]


def test_mineru_limits_are_visible_and_bounded(tmp_path: Path) -> None:
    page_env, page_workbench = _mineru_workspace(
        tmp_path / "page-limit", _two_page_plan(), options={"pdf_max_pages": 1}
    )
    payload = page_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(page_env, "doc-paper")
    assert [page["page"] for page in manifest["extraction"]["pages"]] == [1]
    assert manifest["extraction"]["mineru"]["page_count"] == 2
    assert any("Page limit reached" in warning for warning in manifest["warnings"])

    plan = {
        "pages": [
            {"native": ["ALPHAPAGESCANNED long native text for the first page only." * 2], "ocr": []},
            {"native": [], "ocr": ["BETAPAGETWO scanned text for the second page."]},
        ],
        "page_sizes": [[612, 792], [612, 792]],
    }
    ocr_env, ocr_workbench = _mineru_workspace(
        tmp_path / "ocr-page-limit", plan, options={"ocr_max_pages": 0}
    )
    payload = ocr_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(ocr_env, "doc-paper")
    assert manifest["extraction"]["pages"][1]["method"] == "none"
    assert "OCR page limit" in manifest["extraction"]["pages"][1]["reason"]
    assert any("OCR page limit" in warning for warning in manifest["warnings"])

    pixel_env, pixel_workbench = _mineru_workspace(
        tmp_path / "pixel-limit", plan, options={"ocr_max_render_pixels": 100_000}
    )
    payload = pixel_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(pixel_env, "doc-paper")
    assert "pixel limit" in manifest["extraction"]["pages"][1]["reason"]

    char_plan = {
        "pages": [{"native": ["ALPHACHARLIMIT " + "word " * 200], "ocr": []}],
        "page_sizes": [[612, 792]],
    }
    char_env, char_workbench = _mineru_workspace(
        tmp_path / "char-limit", char_plan, options={"ocr_max_chars_per_page": 100}
    )
    payload = char_workbench.call("knowledge.fetch").to_jsonable()
    assert _fetch_document(payload)["status"] == "parsed", payload
    manifest = _manifest(char_env, "doc-paper")
    assert manifest["extraction"]["pages"][0]["truncated"] is True
    text = (_normalized_dir(char_env, "doc-paper", manifest["revision_id"]) / "document.txt").read_text(
        encoding="utf-8"
    )
    assert len(text) <= 100


def test_mineru_errors_do_not_leak_upstream_exceptions(tmp_path: Path) -> None:
    secret = "SECRET_UPSTREAM_PATH_C:/private/model.onnx"
    env, workbench = _mineru_workspace(tmp_path / "native-error", _two_page_plan() | {"native_error": secret})
    payload = workbench.call("knowledge.fetch").to_jsonable()
    result = _fetch_document(payload)
    assert result["status"] == "failed"
    assert result["error_code"] == "KNOWLEDGE_PARSE_FAILED"
    assert secret not in json.dumps(payload)
    assert "Traceback" not in json.dumps(payload)

    ocr_plan = _two_page_plan()
    ocr_plan["ocr_error"] = secret
    ocr_plan["pages"][1]["native"] = []
    ocr_env, ocr_workbench = _mineru_workspace(tmp_path / "ocr-error", ocr_plan)
    payload = ocr_workbench.call("knowledge.fetch").to_jsonable()
    assert payload["status"] == "ok", payload
    manifest = _manifest(ocr_env, "doc-paper")
    assert manifest["extraction"]["pages"][1]["method"] == "none"
    assert manifest["extraction"]["mineru"]["ocr_error"] == "parse_failed"
    assert any("OCR pass failed" in warning for warning in manifest["warnings"])
    assert secret not in json.dumps(manifest)
    assert secret not in json.dumps(payload)


def test_mineru_does_not_change_legacy_non_pdf_status(tmp_path: Path) -> None:
    env = KnowledgeEnv(tmp_path / "native-status")
    path = env.write_doc("note.md", "# Note\n\nENCUT text for status.\n")
    env.configure(_document("doc-note", "Note", path), {"pdf_backend": "native"})
    workbench = Workbench.from_config(home=env.home)
    data = _data(workbench.call("knowledge.status"))
    assert data["pdf_backend"]["backend"] == "native"
    assert data["pdf_backend"]["mineru"]["enabled"] is False
    assert data["pdf_backend"]["mineru"]["status"] == "disabled"


def test_pipeline_change_creates_new_revision_without_rewriting_history(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("id.md", "# ENCUT\n\nENCUT convergence text for identity.\n")
    documents = _document("doc-id", "Identity", path, parameters=("ENCUT",))
    knowledge_env.configure(documents, {"ocr_enabled": False})
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch", force=True).status.value == "ok"
    first = _manifest(knowledge_env, "doc-id")
    first_hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    first_text = _data(
        workbench.call("knowledge.read", collection_id=first_hit["collection_id"], chunk_id=first_hit["chunk_id"])
    )["text"]

    # Changing a pipeline input (here: enabling OCR) must create a new revision,
    # not rewrite the text behind the existing chunk id.
    knowledge_env.configure(documents, {"ocr_enabled": True, "ocr_engine": "rapidocr"})
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch", document_ids=["doc-id"], force=True).status.value == "ok"
    manifests = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (knowledge_env.output / "knowledge" / "normalized" / "doc-id").glob("*/manifest.json")
    ]
    assert len(manifests) == 2
    second = next(item for item in manifests if item["revision_id"] != first["revision_id"])
    assert second["revision_id"] != first["revision_id"]
    assert second["content_sha256"] == first["content_sha256"]
    historical = _data(
        workbench.call("knowledge.read", collection_id=first_hit["collection_id"], chunk_id=first_hit["chunk_id"])
    )
    assert historical["stale"] is True
    assert historical["text"] == first_text
    assert historical["revision_id"] == first["revision_id"]


def test_mineru_backend_keeps_non_pdf_policy_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Selecting MinerU must not move Markdown/text revision identities.

    The legacy policy fingerprint includes the verified OCR identity. A service
    configured for MinerU must lazily resolve that same identity for every
    non-MinerU document instead of recording a synthetic "disabled" value, and
    it must never start the MinerU probe for them.
    """

    def build_env(root: Path, options: dict) -> tuple[KnowledgeEnv, Workbench]:
        env = KnowledgeEnv(root)
        path = env.write_doc("notes.md", "# ENCUT\n\nENCUT convergence notes for identity.\n")
        env.configure(_document("doc-notes", "Notes", path), options)
        return env, Workbench.from_config(home=env.home)

    shared = {"ocr_enabled": True, "ocr_engine": "rapidocr"}
    native_env, native_workbench = build_env(tmp_path / "native", dict(shared))
    mineru_env, mineru_workbench = build_env(
        tmp_path / "mineru",
        {**shared, "pdf_backend": "mineru", "mineru_model_dir": str(tmp_path / "missing-models")},
    )

    import dft_workbench.plugins.knowledge.services as knowledge_services

    def _unexpected(*args, **kwargs):
        raise AssertionError("a non-PDF document must not probe MinerU")

    monkeypatch.setattr(knowledge_services, "load_mineru_identity", _unexpected)

    native_payload = native_workbench.call("knowledge.fetch").to_jsonable()
    mineru_payload = mineru_workbench.call("knowledge.fetch").to_jsonable()
    assert native_payload["status"] == "ok", native_payload
    assert mineru_payload["status"] == "ok", mineru_payload
    native_manifest = _manifest(native_env, "doc-notes")
    mineru_manifest = _manifest(mineru_env, "doc-notes")
    assert mineru_manifest["revision_id"] == native_manifest["revision_id"]
    assert mineru_manifest["pipeline"] == native_manifest["pipeline"]
    assert native_manifest["pipeline"]["ocr_identity_status"] == "unavailable"
    assert native_manifest["pipeline"]["ocr_identity_sha"] == "unavailable"


def test_writer_lock_covers_fetch_and_tombstone(corpus: tuple[KnowledgeEnv, Workbench]) -> None:
    _, workbench = corpus
    from dft_workbench.plugins.knowledge.store import DataRoot

    data_root = DataRoot(workbench.config.security.output_root)
    with data_root.writer_lock():
        fetch = workbench.call("knowledge.fetch", document_ids=["doc-encut"]).to_jsonable()
        tombstone = workbench.call("knowledge.tombstone", document_id="doc-encut", reason="lock test").to_jsonable()
    assert fetch["status"] == "error"
    assert fetch["errors"][0]["code"] == "KNOWLEDGE_INDEX_BUSY"
    assert tombstone["status"] == "error"
    assert tombstone["errors"][0]["code"] == "KNOWLEDGE_INDEX_BUSY"


def test_withdrawn_catalog_entry_is_excluded_and_reports_tombstone(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("old.md", "# Wrong note\n\nX-point copy anomaly explanation that was corrected.\n")
    documents = _document("doc-old", "Old note", path)
    knowledge_env.configure(documents)
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    hit = _data(workbench.call("knowledge.search", query="anomaly"))["hits"][0]

    withdrawn = _document(
        "doc-old",
        "Old note",
        path,
        extra='withdrawn = true\nwithdrawn_reason = "corrected by the reviewed report"\nsuperseded_by = "doc-new"',
    )
    knowledge_env.configure(withdrawn)
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.rebuild").status.value == "ok"
    assert _data(workbench.call("knowledge.search", query="anomaly"))["hits"] == []
    failure = workbench.call(
        "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
    ).to_jsonable()
    assert failure["status"] == "error"
    assert failure["errors"][0]["code"] == "KNOWLEDGE_REVISION_UNAVAILABLE"
    assert failure["errors"][0]["details"]["status"] == "tombstoned"
    assert "corrected" in failure["errors"][0]["details"]["reason"]
    sources = _data(workbench.call("knowledge.sources"))
    item = next(entry for entry in sources["documents"] if entry["document_id"] == "doc-old")
    assert item["withdrawn"] is True
    assert item["superseded_by"] == "doc-new"


def test_catalog_metadata_change_forces_normalized_reload_without_rewriting(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("catalog-meta.md", "# Parsed heading\n\nENCUT metadata migration text.\n")
    knowledge_env.configure(
        _document(
            "doc-meta", "Initial catalog title", path, parameters=("ENCUT",),
            version_status="declared", versions=("6.4",),
        )
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    original_hit = _data(workbench.call("knowledge.search", query="metadata migration"))["hits"][0]
    original_snapshot = _normalized_snapshot(knowledge_env, "doc-meta", original_hit["revision_id"])

    updated = _document(
        "doc-meta",
        "Current directory title",
        path,
        topics=("troubleshooting",),
        parameters=("ENCUT", "ISMEAR"),
        version_status="verified",
        versions=("6.5.0",),
        extra=(
            'collection = "example"\n'
            'kind = "verified_case"\n'
            'access = "local_private"\n'
            'redistribution = "local_only"\n'
            'version_evidence = "Reviewed against VASP 6.5.0."\n'
            'reviewed_at = "2026-11-12"'
        ),
    )
    knowledge_env.configure(updated)
    workbench = Workbench.from_config(home=knowledge_env.home)
    rebuilt = workbench.call("knowledge.rebuild", incremental=True).to_jsonable()
    assert rebuilt["status"] == "ok", rebuilt
    assert rebuilt["data"]["reused_revisions"] == 0
    assert _normalized_snapshot(knowledge_env, "doc-meta", original_hit["revision_id"]) == original_snapshot

    hits = _data(
        workbench.call(
            "knowledge.search",
            query="metadata migration",
            collection_id="example",
            source_type="verified_case",
        )
    )["hits"]
    assert len(hits) == 1
    assert hits[0]["title"] == "Current directory title"
    assert hits[0]["access"] == "local_private"
    assert hits[0]["redistribution"] == "local_only"
    read = _data(
        workbench.call(
            "knowledge.read",
            collection_id="example",
            chunk_id=hits[0]["chunk_id"],
        )
    )
    assert read["title"] == "Current directory title"
    assert read["access"] == "local_private"
    assert _data(
        workbench.call("knowledge.search", query="metadata migration", target_version="6.5")
    )["hits"] == []

    from dft_workbench.plugins.knowledge.store import DataRoot, open_read_only

    data_root = DataRoot(knowledge_env.output)
    active = data_root.read_active()
    connection = open_read_only(data_root.resolve(active["db_relative_path"], must_exist=True))
    try:
        document = connection.execute(
            "SELECT title, collection_id, access, redistribution FROM documents WHERE document_id = ?",
            ("doc-meta",),
        ).fetchone()
        revision = connection.execute(
            "SELECT title, collection_id, source_type, version_status, versions, version_evidence, topics, "
            "reviewed_at FROM revisions WHERE revision_id = ?",
            (original_hit["revision_id"],),
        ).fetchone()
    finally:
        connection.close()
    assert tuple(document) == ("Current directory title", "example", "local_private", "local_only")
    assert revision["title"] == "Current directory title"
    assert revision["collection_id"] == "example"
    assert revision["source_type"] == "verified_case"
    assert revision["version_status"] == "verified"
    assert json.loads(revision["versions"]) == ["6.5.0"]
    assert revision["version_evidence"] == "Reviewed against VASP 6.5.0."
    assert json.loads(revision["topics"]) == ["troubleshooting"]
    assert revision["reviewed_at"] == "2026-11-12"


def test_live_catalog_classification_and_unknown_applicability_preserve_old_citation(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("review.md", "# Fixture\n\nAUDITKEYWORD in a source passage.\n")
    other = knowledge_env.write_doc("another.md", "# Fixture\n\nAUDITKEYWORD in another passage.\n")
    other_document = _document("doc-other", "Control", other)
    knowledge_env.configure(
        _document("doc-review", "Reviewed note", path, version_status="verified", versions=("6.5.0",)) + other_document
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    query = "AUDITKEYWORD"
    original = _data(workbench.call("knowledge.search", query=query, source_type="official_manual"))
    hit = next(item for item in original["hits"] if item["document_id"] == "doc-review")
    cursor = _data(workbench.call("knowledge.search", query=query, limit=1))["next_cursor"]
    assert cursor
    read_args = {"chunk_id": hit["chunk_id"], "collection_id": hit["collection_id"]}
    read_before = _data(workbench.call("knowledge.read", **read_args))

    changed_document = _document("doc-review", "Reclassified note", path, extra='kind = "verified_case"')
    knowledge_env.configure(changed_document + other_document)
    result = workbench.call("knowledge.search", query=query, source_type="verified_case", target_version="6.5.0")
    assert result.status.value == "partial"
    assert result.warnings
    (updated,) = result.data["hits"]
    assert updated["chunk_id"] == hit["chunk_id"]
    assert updated["source_type"] == "official_manual"
    assert updated["catalog_metadata"]["source_type"] == "verified_case"
    assert updated["applies_to"]["status"] == "verified"
    assert updated["catalog_metadata"]["applies_to"]["status"] == updated["effective_version_status"] == "unknown"
    old_filter = _data(workbench.call("knowledge.search", query=query, source_type="official_manual"))
    assert {item["document_id"] for item in old_filter["hits"]} == {"doc-other"}
    assert workbench.call("knowledge.search", query=query, limit=1, cursor=cursor).errors[0].code == "KNOWLEDGE_QUERY_INVALID"
    assert _data(workbench.call("knowledge.read", **read_args))["citation"] == read_before["citation"]

    knowledge_env.configure(changed_document + 'withdrawn = true\nwithdrawn_reason = "pending review"\n' + other_document)
    assert _data(workbench.call("knowledge.search", query=query, source_type="verified_case"))["hits"] == []
    denied = workbench.call("knowledge.read", **read_args)
    assert denied.errors[0].code == "KNOWLEDGE_REVISION_UNAVAILABLE"
    assert denied.errors[0].details["status"] == "tombstoned"


def test_catalog_withdrawal_denies_live_search_and_historical_read(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("withdraw-live.md", "# ENCUT\n\nWithdraw live source passage.\n")
    knowledge_env.configure(_document("doc-live", "Live catalog entry", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    hit = _data(workbench.call("knowledge.search", query="withdraw live"))["hits"][0]

    knowledge_env.configure(
        _document(
            "doc-live",
            "Live catalog entry",
            path,
            extra='withdrawn = true\nwithdrawn_reason = "withdrawn pending review"',
        )
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert _data(workbench.call("knowledge.search", query="withdraw live"))["hits"] == []
    denied = workbench.call(
        "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
    ).to_jsonable()
    assert denied["errors"][0]["code"] == "KNOWLEDGE_REVISION_UNAVAILABLE"
    assert denied["errors"][0]["details"]["status"] == "tombstoned"
    assert "withdrawn pending review" in denied["errors"][0]["details"]["reason"]


@pytest.mark.parametrize("original_status,original_versions", [("declared", ("6.4",)), ("unknown", ())])
def test_target_version_respects_both_revision_and_current_catalog(
    knowledge_env: KnowledgeEnv, original_status: str, original_versions: tuple[str, ...]
) -> None:
    path = knowledge_env.write_doc("version-source.md", "# ENCUT\n\nVERSIONBOUNDARY source passage.\n")
    knowledge_env.configure(
        _document("doc-version", "Version source", path, version_status=original_status, versions=original_versions)
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    knowledge_env.configure(
        _document("doc-version", "Version source", path, version_status="verified", versions=("6.5",))
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    for rebuild in (False, True):
        if rebuild:
            assert workbench.call("knowledge.rebuild", incremental=True).status.value == "ok"
        result = workbench.call("knowledge.search", query="VERSIONBOUNDARY", target_version="6.5").to_jsonable()
        hits = result["data"]["hits"]
        if original_status == "declared":
            assert hits == []
        else:
            assert result["status"] == "partial"
            assert len(hits) == 1
            assert hits[0]["applies_to"]["status"] == "unknown"
            assert hits[0]["catalog_metadata"]["applies_to"]["status"] == "verified"
        assert all(hit["applies_to"]["compatible"] for hit in hits)
    # The snapshot being unknown does not bypass a current catalog restriction.
    knowledge_env.configure(
        _document("doc-version", "Version source", path, version_status="declared", versions=("6.4",))
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert _data(workbench.call("knowledge.search", query="VERSIONBOUNDARY", target_version="6.5"))["hits"] == []


def test_catalog_source_change_preserves_original_revision_citation(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("original.md", "# ENCUT\n\nCITATIONPROOF original source.\n")
    knowledge_env.configure(_document("doc-citation", "Original title", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    first_hit = _data(workbench.call("knowledge.search", query="CITATIONPROOF"))["hits"][0]
    first_read = _data(workbench.call("knowledge.read", collection_id="vasp-preparation", chunk_id=first_hit["chunk_id"]))
    snapshot = _normalized_snapshot(knowledge_env, "doc-citation", first_hit["revision_id"])
    new_path = knowledge_env.write_doc("replacement.md", "# ENCUT\n\nUnfetched replacement source.\n")
    knowledge_env.configure(
        _document(
            "doc-citation", "Current title", new_path, source="local",
            version_status="verified", versions=("6.5.0",),
            extra='collection = "vasp-preparation"\nurl = "https://example.invalid/new-source"\n'
            'reviewed_at = "2026-11-12"\nversion_evidence = "Current catalog declaration"',
        )
    )
    workbench = Workbench.from_config(home=knowledge_env.home)
    # Both live overlays and a rebuilt index must keep the captured citation.
    for rebuild in (False, True):
        if rebuild:
            assert workbench.call("knowledge.rebuild", incremental=True).status.value == "ok"
        hit = _data(workbench.call("knowledge.search", query="CITATIONPROOF"))["hits"][0]
        read = _data(workbench.call("knowledge.read", collection_id="vasp-preparation", chunk_id=hit["chunk_id"]))
        assert hit["location"] == first_hit["location"]
        assert read["location"] == first_read["location"]
        assert read["citation"] == first_read["citation"]
        assert read["applies_to"] == first_read["applies_to"]
        assert read["applies_to"]["status"] == "unknown"
        assert read["catalog_metadata"]["source_id"] == "local"
        assert read["catalog_metadata"]["applies_to"]["status"] == "verified"
        assert read["source_id"] == "vasp-wiki"
        assert read["source_type"] == "official_manual"
        assert hit["source_type"] == "official_manual"
        assert _normalized_snapshot(knowledge_env, "doc-citation", hit["revision_id"]) == snapshot


@pytest.mark.parametrize("state_name", ["tombstones.json", "current.json"])
@pytest.mark.parametrize("state_content", [None, "{broken"])
def test_invalid_state_path_is_not_treated_as_missing(
    corpus: tuple[KnowledgeEnv, Workbench], state_name: str, state_content: str | None
) -> None:
    env, workbench = corpus
    from dft_workbench.plugins.knowledge.store import DataRoot

    data = DataRoot(env.output)
    hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    state_path = data.locks_dir / state_name
    state_path.unlink(missing_ok=True)
    if state_content is None:
        state_path.mkdir()
    else:
        state_path.write_text(state_content, encoding="utf-8")
    active = data.read_active()
    result = workbench.call("knowledge.rebuild", incremental=True).to_jsonable()
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == "KNOWLEDGE_SCHEMA_INVALID"
    assert data.read_active() == active
    if state_name == "tombstones.json":
        result = workbench.call("knowledge.search", query="ENCUT").to_jsonable()
        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "KNOWLEDGE_SCHEMA_INVALID"
        result = workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]).to_jsonable()
        assert result["status"] == "error"
        assert result["errors"][0]["code"] == "KNOWLEDGE_SCHEMA_INVALID"


def test_restore_release_failure_keeps_document_denied_after_candidate_publish(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    env, workbench = corpus
    from dft_workbench.plugins.knowledge.store import DataRoot

    hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    assert workbench.call("knowledge.tombstone", document_id="doc-encut", reason="release failure").status.value == "ok"
    data = DataRoot(env.output)
    previous = data.read_active()
    original_write = DataRoot.write_tombstones

    def fail_release(self, tombstones):
        if "doc-encut" not in tombstones:
            raise WorkbenchError("KNOWLEDGE_SCHEMA_INVALID", "injected deny release failure")
        return original_write(self, tombstones)

    monkeypatch.setattr(DataRoot, "write_tombstones", fail_release)
    result = workbench.call("knowledge.tombstone", document_id="doc-encut", reason="restore", restore=True).to_jsonable()
    assert result["status"] == "error"
    assert result["errors"][0]["details"]["deny_state"] == "tombstoned"
    assert data.read_active()["generation_id"] != previous["generation_id"]
    assert "doc-encut" in data.read_tombstones()
    assert not any(hit["document_id"] == "doc-encut" for hit in _data(workbench.call("knowledge.search", query="ENCUT"))["hits"])
    result = workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]).to_jsonable()
    assert result["errors"][0]["details"]["status"] == "tombstoned"


def test_tombstone_and_restore_rebuild_failures_keep_document_denied(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dft_workbench.plugins.knowledge.build import Builder

    _, workbench = corpus
    hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]

    def fail_rebuild(self, **kwargs):
        raise WorkbenchError("KNOWLEDGE_INDEX_UNAVAILABLE", "injected rebuild failure")

    monkeypatch.setattr(Builder, "rebuild", fail_rebuild)
    withdrawn = workbench.call("knowledge.tombstone", document_id="doc-encut", reason="withdraw test").to_jsonable()
    assert withdrawn["status"] == "error"
    assert withdrawn["errors"][0]["details"]["deny_state"] == "tombstoned"
    assert "persisted tombstone keeps the document denied" in withdrawn["errors"][0]["message"]
    assert all(item["document_id"] != "doc-encut" for item in _data(workbench.call("knowledge.search", query="ENCUT"))["hits"])
    denied = workbench.call(
        "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
    ).to_jsonable()
    assert denied["errors"][0]["details"]["status"] == "tombstoned"

    restored = workbench.call(
        "knowledge.tombstone", document_id="doc-encut", reason="restore test", restore=True
    ).to_jsonable()
    assert restored["status"] == "error"
    assert restored["errors"][0]["details"]["deny_state"] == "tombstoned"
    assert all(item["document_id"] != "doc-encut" for item in _data(workbench.call("knowledge.search", query="ENCUT"))["hits"])


def test_restore_publish_failure_keeps_persisted_denial(
    corpus: tuple[KnowledgeEnv, Workbench], monkeypatch: pytest.MonkeyPatch
) -> None:
    from dft_workbench.plugins.knowledge.store import DataRoot

    env, workbench = corpus
    hit = _data(workbench.call("knowledge.search", query="ENCUT"))["hits"][0]
    assert workbench.call("knowledge.tombstone", document_id="doc-encut", reason="publish test").status.value == "ok"
    data_root = DataRoot(env.output)
    published_before = data_root.read_active()

    def fail_publish(self, payload):
        raise WorkbenchError("KNOWLEDGE_SCHEMA_INVALID", "injected publish failure")

    monkeypatch.setattr(DataRoot, "publish", fail_publish)
    restored = workbench.call(
        "knowledge.tombstone", document_id="doc-encut", reason="restore test", restore=True
    ).to_jsonable()
    assert restored["status"] == "error"
    assert restored["errors"][0]["details"]["deny_state"] == "tombstoned"
    assert data_root.read_active() == published_before
    assert data_root.read_tombstones()["doc-encut"] == "publish test"
    assert all(item["document_id"] != "doc-encut" for item in _data(workbench.call("knowledge.search", query="ENCUT"))["hits"])
    denied = workbench.call(
        "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
    ).to_jsonable()
    assert denied["errors"][0]["details"]["status"] == "tombstoned"


def test_historical_generation_fallback_obeys_tombstone_overlay(
    knowledge_env: KnowledgeEnv,
) -> None:
    import shutil
    import sqlite3

    from dft_workbench.plugins.knowledge.store import DataRoot, utc_now

    path = knowledge_env.write_doc("fallback.md", "# ENCUT\n\nHistorical fallback passage.\n")
    knowledge_env.configure(_document("doc-fallback", "Fallback", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    hit = _data(workbench.call("knowledge.search", query="historical fallback"))["hits"][0]
    data_root = DataRoot(knowledge_env.output)
    active = data_root.read_active()
    active_db = data_root.resolve(active["db_relative_path"], must_exist=True)
    fallback_id = "gen_99999999T235959_fallback"
    fallback_dir = data_root.generation_path(fallback_id)
    fallback_dir.mkdir(parents=True)
    fallback_db = fallback_dir / "knowledge.sqlite"
    shutil.copy2(active_db, fallback_db)
    connection = sqlite3.connect(fallback_db)
    try:
        connection.execute("DELETE FROM chunks WHERE chunk_id = ?", (hit["chunk_id"],))
        connection.commit()
    finally:
        connection.close()
    fallback_pointer = dict(active)
    fallback_pointer.update(
        {
            "generation_id": fallback_id,
            "index_revision": int(active["index_revision"]) + 1,
            "published_at": utc_now(),
            "db_relative_path": data_root.relative(fallback_db),
        }
    )
    data_root.publish(fallback_pointer)
    assert _data(
        workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    )["text"]

    data_root.write_tombstones({"doc-fallback": "withdrawn after publication"})
    denied = workbench.call(
        "knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"]
    ).to_jsonable()
    assert denied["errors"][0]["details"]["status"] == "tombstoned"
    assert denied["errors"][0]["details"]["reason"] == "withdrawn after publication"


def test_a_b_a_observation_selects_returned_revision_and_preserves_snapshots(
    knowledge_env: KnowledgeEnv,
) -> None:
    path = knowledge_env.write_doc("source-cycle.md", "# ENCUT\n\nALPHASIGNAL is the original guidance.\n")
    knowledge_env.configure(_document("doc-cycle", "Cycle source", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    alpha_hit = _data(workbench.call("knowledge.search", query="ALPHASIGNAL"))["hits"][0]
    state_path = knowledge_env.output / "knowledge" / "state" / "current.json"
    assert json.loads(state_path.read_text(encoding="utf-8"))["documents"]["doc-cycle"]["revision_id"] == alpha_hit[
        "revision_id"
    ]
    alpha_snapshot = _normalized_snapshot(knowledge_env, "doc-cycle", alpha_hit["revision_id"])

    (knowledge_env.docs / "source-cycle.md").unlink()
    failed = workbench.call("knowledge.fetch", document_ids=["doc-cycle"]).to_jsonable()
    assert failed["data"]["documents"][0]["status"] == "failed"
    assert json.loads(state_path.read_text(encoding="utf-8"))["documents"]["doc-cycle"]["revision_id"] == alpha_hit[
        "revision_id"
    ]

    (knowledge_env.docs / "source-cycle.md").write_text(
        "# ENCUT\n\nBETASIGNAL is the replacement guidance.\n", encoding="utf-8"
    )
    assert workbench.call("knowledge.fetch", document_ids=["doc-cycle"]).status.value == "ok"
    beta_hit = _data(workbench.call("knowledge.search", query="BETASIGNAL"))["hits"][0]
    beta_snapshot = _normalized_snapshot(knowledge_env, "doc-cycle", beta_hit["revision_id"])
    assert _data(workbench.call("knowledge.search", query="ALPHASIGNAL"))["hits"] == []
    alpha_read = _data(
        workbench.call("knowledge.read", collection_id=alpha_hit["collection_id"], chunk_id=alpha_hit["chunk_id"])
    )
    assert alpha_read["stale"] is True

    (knowledge_env.docs / "source-cycle.md").write_text(
        "# ENCUT\n\nALPHASIGNAL is the original guidance.\n", encoding="utf-8"
    )
    returned = workbench.call("knowledge.fetch", document_ids=["doc-cycle"]).to_jsonable()
    assert returned["data"]["documents"][0]["status"] == "unchanged"
    assert json.loads(state_path.read_text(encoding="utf-8"))["documents"]["doc-cycle"]["revision_id"] == alpha_hit[
        "revision_id"
    ]
    assert _data(workbench.call("knowledge.search", query="ALPHASIGNAL"))["hits"][0]["revision_id"] == alpha_hit[
        "revision_id"
    ]
    beta_read = _data(
        workbench.call("knowledge.read", collection_id=beta_hit["collection_id"], chunk_id=beta_hit["chunk_id"])
    )
    assert beta_read["stale"] is True
    assert _normalized_snapshot(knowledge_env, "doc-cycle", alpha_hit["revision_id"]) == alpha_snapshot
    assert _normalized_snapshot(knowledge_env, "doc-cycle", beta_hit["revision_id"]) == beta_snapshot


def test_missing_current_state_uses_legacy_fetched_at_order(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("legacy-order.md", "# ENCUT\n\nLEGACYALPHA first observation.\n")
    knowledge_env.configure(_document("doc-legacy", "Legacy order", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    (knowledge_env.docs / "legacy-order.md").write_text(
        "# ENCUT\n\nLEGACYBETA later observation.\n", encoding="utf-8"
    )
    assert workbench.call("knowledge.fetch", document_ids=["doc-legacy"]).status.value == "ok"
    current_state = knowledge_env.output / "knowledge" / "state" / "current.json"
    current_state.unlink()

    rebuilt = workbench.call("knowledge.rebuild", incremental=True)
    assert rebuilt.status.value == "ok"
    assert not current_state.exists()
    assert _data(workbench.call("knowledge.search", query="LEGACYBETA"))["hits"]
    assert _data(workbench.call("knowledge.search", query="LEGACYALPHA"))["hits"] == []


def test_corrupt_current_state_fails_rebuild_without_changing_active_pointer(knowledge_env: KnowledgeEnv) -> None:
    path = knowledge_env.write_doc("state-corrupt.md", "# ENCUT\n\nState integrity fixture.\n")
    knowledge_env.configure(_document("doc-state", "State integrity", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    from dft_workbench.plugins.knowledge.store import DataRoot

    data_root = DataRoot(knowledge_env.output)
    active_before = data_root.read_active()
    current_state = knowledge_env.output / "knowledge" / "state" / "current.json"
    current_state.write_text("{broken", encoding="utf-8")
    result = workbench.call("knowledge.rebuild", incremental=True).to_jsonable()
    assert result["status"] == "error"
    assert result["errors"][0]["code"] == "KNOWLEDGE_SCHEMA_INVALID"
    assert data_root.read_active() == active_before


def test_failed_current_state_write_cannot_promote_manifest_in_legacy_or_mixed_fetch(
    knowledge_env: KnowledgeEnv,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dft_workbench.plugins.knowledge.store import DataRoot

    path = knowledge_env.write_doc("legacy-source.md", "# ENCUT\n\nLEGACYGOOD remains current.\n")
    knowledge_env.configure(_document("doc-legacy", "Legacy source", path))
    workbench = Workbench.from_config(home=knowledge_env.home)
    assert workbench.call("knowledge.fetch").status.value == "ok"
    legacy_hit = _data(workbench.call("knowledge.search", query="LEGACYGOOD"))["hits"][0]
    current_state = knowledge_env.output / "knowledge" / "state" / "current.json"
    current_state.unlink()

    (knowledge_env.docs / "legacy-source.md").write_text(
        "# ENCUT\n\nLEGACYFAILED must not become current.\n", encoding="utf-8"
    )
    original_write_state = DataRoot._write_state_json

    def fail_changed_current(self, state_path, payload, message):
        document = payload.get("documents", {}).get("doc-legacy")
        if state_path == self.current_state_path and document and document["revision_id"] != legacy_hit["revision_id"]:
            raise WorkbenchError("KNOWLEDGE_SCHEMA_INVALID", "injected current state write failure")
        return original_write_state(self, state_path, payload, message)

    monkeypatch.setattr(DataRoot, "_write_state_json", fail_changed_current)
    failed = workbench.call("knowledge.fetch", document_ids=["doc-legacy"]).to_jsonable()
    assert failed["data"]["documents"][0]["status"] == "failed"
    assert json.loads(current_state.read_text(encoding="utf-8"))["documents"]["doc-legacy"]["revision_id"] == legacy_hit[
        "revision_id"
    ]
    assert len(list((knowledge_env.output / "knowledge" / "normalized" / "doc-legacy").glob("*/manifest.json"))) == 2

    rebuilt = workbench.call("knowledge.rebuild", incremental=True)
    assert rebuilt.status.value == "ok"
    assert _data(workbench.call("knowledge.search", query="LEGACYGOOD"))["hits"][0]["revision_id"] == legacy_hit[
        "revision_id"
    ]
    assert _data(workbench.call("knowledge.search", query="LEGACYFAILED"))["hits"] == []

    (knowledge_env.docs / "legacy-source.md").write_text(
        "# ENCUT\n\nLEGACYGOOD remains current.\n", encoding="utf-8"
    )
    new_path = knowledge_env.write_doc("new-source.md", "# ENCUT\n\nNEWFAILED must stay unpublished.\n")
    knowledge_env.configure(
        _document("doc-legacy", "Legacy source", path)
        + _document("doc-new", "New source", new_path)
    )

    def fail_new_document(self, state_path, payload, message):
        if state_path == self.current_state_path and "doc-new" in payload.get("documents", {}):
            raise WorkbenchError("KNOWLEDGE_SCHEMA_INVALID", "injected new-document state failure")
        return original_write_state(self, state_path, payload, message)

    monkeypatch.setattr(DataRoot, "_write_state_json", fail_new_document)
    mixed = workbench.call("knowledge.fetch", document_ids=["doc-legacy", "doc-new"]).to_jsonable()
    assert mixed["status"] == "ok"
    statuses = {item["document_id"]: item["status"] for item in mixed["data"]["documents"]}
    assert statuses == {"doc-legacy": "unchanged", "doc-new": "failed"}
    assert mixed["data"]["generation"] is not None
    assert _data(workbench.call("knowledge.search", query="NEWFAILED"))["hits"] == []
    orphan = _manifest(knowledge_env, "doc-new")
    orphan_snapshot = _normalized_snapshot(knowledge_env, "doc-new", orphan["revision_id"])
    # The complete, unselected revision can be committed on retry without
    # rewriting any immutable snapshot or requiring manual cleanup.
    monkeypatch.setattr(DataRoot, "_write_state_json", original_write_state)
    retried = workbench.call("knowledge.fetch", document_ids=["doc-new"]).to_jsonable()
    assert retried["data"]["documents"][0]["status"] == "unchanged"
    assert _data(workbench.call("knowledge.search", query="NEWFAILED"))["hits"][0]["revision_id"] == orphan[
        "revision_id"
    ]
    assert _normalized_snapshot(knowledge_env, "doc-new", orphan["revision_id"]) == orphan_snapshot


# --------------------------------------------------------------- immutability and limits


def _normalized_snapshot(env: KnowledgeEnv, document_id: str, revision_id: str) -> dict:
    base = env.output / "knowledge" / "normalized" / document_id / revision_id
    snapshot = {}
    for name in ("document.txt", "chunks.jsonl", "manifest.json"):
        path = base / name
        snapshot[name] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    return snapshot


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


@requires_pdf
def test_blank_pdf_is_reported_not_indexed(tmp_path: Path) -> None:
    env, workbench = _pdf_workspace(
        tmp_path, ("blank.pdf",), {"pdf_python_executable": PDF_PYTHON, "ocr_enabled": False}
    )
    payload = workbench.call("knowledge.fetch").to_jsonable()
    document = payload["data"]["documents"][0]
    assert document["status"] == "failed"
    assert document["error_code"] == "KNOWLEDGE_OCR_UNAVAILABLE"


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
