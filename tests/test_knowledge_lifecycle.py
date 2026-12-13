"""Tests for catalog lifecycle, tombstones, restore, and current-state invariants."""

from __future__ import annotations

import json

import pytest
from knowledge_fixtures import (
    KnowledgeEnv,
    _data,
    _document,
    _manifest,
    _normalized_snapshot,
    corpus,
    knowledge_env,
)

from dft_workbench import Workbench
from dft_workbench.core.errors import WorkbenchError

__all__ = ["corpus", "knowledge_env"]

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
    assert _data(workbench.call("knowledge.verify"))["ok"]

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
