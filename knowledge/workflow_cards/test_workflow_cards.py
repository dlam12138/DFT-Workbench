"""Run explicitly from a checkout. The examples are outside the distribution."""

import json
import shutil
import socket
import stat
import sys
import tomllib
from pathlib import Path

import evaluate as example
import pytest


def test_examples_offline_and_repeatable(tmp_path, monkeypatch, capsys):
    def reject_network(*args, **kwargs):
        pytest.fail("No network operations are permitted in the example")

    monkeypatch.setattr(socket, "getaddrinfo", reject_network)
    monkeypatch.setattr(socket.socket, "connect", reject_network)
    home = tmp_path / "untouched"
    monkeypatch.setenv("DFTW_HOME", str(home))
    monkeypatch.setenv("DFTW_CONFIG", str(home / "config.toml"))
    first, summary = example.evaluate(tmp_path, query="NELM", target_version="6.5.0")
    printed = capsys.readouterr().out
    assert "partial" in printed and "cards/stopping.md" in printed and "ck_" in printed
    second, replay = example.evaluate(tmp_path)
    assert first != second and first.is_relative_to(tmp_path / "output" / "workflow-cards")
    assert not home.exists()
    assert not list(tmp_path.rglob("config.toml"))
    assert summary["corpus"]["generation_id"] != replay["corpus"]["generation_id"]
    for field in ("ranking", "overall", "languages", "citations", "inputs_sha256", "query_set"):
        assert summary[field] == replay[field]
    assert summary["metric_version"] == "2.0"
    assert summary["query_set"]["bytes_sha256"] == "94102019fe32200fc78eaff210e7c9007d67a5fa811c0709f4bf3e3e54e2f89c"
    assert summary["query_set"]["labels_sha256"] == "80e06f004ac2f01b49a7b86c12f8c76df3065513ded8216c74627e948c7788c3"
    assert summary["verified"] == 12
    assert len(summary["citations"]) == 36
    assert len({c["document_id"] for c in summary["citations"].values()}) == 12
    assert len(summary["ranking"]) == 66 and summary["latency"]["samples"] == 198
    assert not summary["synthetic"]
    assert sum(r["status"] == "partial" for r in summary["ranking"]) == 6
    assert set(summary["languages"]) == {"en", "zh"}
    assert summary["overall"]["group_denominators"] == {"answerable": 54, "no_answer": 8, "unlabelled": 4}
    for scores in summary["languages"].values():
        assert scores["group_denominators"] == {"answerable": 27, "no_answer": 4, "unlabelled": 2}
        assert scores["execution_errors"] == scores["version_violations"] == scores["forbidden_hits"] == 0
    assert not summary["misses"] and not summary["false_positives"]
    full = json.loads((first / summary["bench_report"]).read_bytes())
    rows = full["quality"]["details"]
    assert summary["misses"] == [r["id"] for r in rows if r["hit"] is False]
    assert summary["false_positives"] == [r["id"] for r in rows if r["group"] == "no_answer" and r["returned"]]
    raw = (first / "summary.json").read_text(encoding="utf-8")
    assert json.loads(raw) == summary
    assert all(r["query"] not in raw for r in rows)
    assert '"text":' not in raw and '"snippet":' not in raw


def test_only_local_markdown_sources_have_labels():
    files = example.snapshot(example.PACK)
    catalog = tomllib.loads(files["catalog.toml"].decode())
    assert list(catalog["collections"]) == ["workflows"]
    assert list(catalog["sources"]) == ["workbench-cards"]
    source = catalog["sources"]["workbench-cards"]
    assert source["kind"] == "knowledge_card" and source["access"] == "local"
    assert "url" not in source
    docs = catalog["documents"]
    assert len(docs) == 12
    assert {d["local_path"] for d in docs} == {k for k in files if k.endswith(".md")}
    for doc in docs:
        assert doc["id"] == "workflow-" + Path(doc["local_path"]).stem
        assert doc["source_id"] == "workbench-cards" and doc["ingest"] == "fetch"
        assert doc["version_status"] == "unknown" and not doc.get("versions") and "url" not in doc
    cases = tomllib.loads(files["queries.toml"].decode())["queries"]
    assert {doc for case in cases for doc in case.get("expect", [])} == {d["id"] for d in docs}


@pytest.mark.parametrize("name", ["catalog.toml", "queries.toml", "vocabulary.toml", "cards/edges.md"])
def test_refuse_modified_inputs_before_output_or_ingest(tmp_path, name):
    folder = tmp_path / "sample"
    for item in example.INPUTS:
        file = folder / item
        file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(example.PACK / item, file)
    file = folder / name
    file.write_bytes(file.read_bytes() + b'\nurl = "https://example.invalid/"\n')
    with pytest.raises(example.CheckFailed, match="checkout"):
        example.evaluate(tmp_path, pack=folder)
    assert not (tmp_path / "output").exists()


def test_reject_junction_before_output(tmp_path, monkeypatch):
    from types import SimpleNamespace

    original = Path.lstat

    def reparse(path):
        if path == tmp_path / "output":
            return SimpleNamespace(
                st_mode=stat.S_IFDIR,
                st_file_attributes=getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400),
            )
        return original(path)

    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(example.CheckFailed, match="links"):
        example.evaluate(tmp_path)
    assert not (tmp_path / "output" / "workflow-cards").exists()


def test_reject_unsupported_platform_before_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "freebsd14")
    with pytest.raises(example.WorkbenchError) as exc:
        example.evaluate(tmp_path, pack=tmp_path / "missing")
    assert exc.value.code == "PLATFORM_UNSUPPORTED"
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("flag", [["--query", " "], ["--target-version", "6.5"], ["--query", "a" * 513]])
def test_bad_query_before_creating_a_run(monkeypatch, flag):
    monkeypatch.setattr(sys, "argv", ["evaluate.py", *flag])
    monkeypatch.setattr(example, "evaluate", lambda **kwargs: pytest.fail("unexpected ingestion"))
    with pytest.raises(SystemExit) as exc:
        example.main()
    assert exc.value.code == 2


@pytest.mark.parametrize("broken", ["stale", "revision", "text", "hash", "location"])
def test_detect_citation_drift_before_benchmark(tmp_path, monkeypatch, broken):
    real_call = example.call

    def changed(work, name, **params):
        assert name != "bench"
        result = real_call(work, name, **params)
        if name == "read":
            data = result["data"]
            if broken == "stale":
                data["stale"] = True
            elif broken == "revision":
                data["citation"]["revision_id"] = "rv_" + "1" * 24
            elif broken == "text":
                data["text"] = "do not print this"
            elif broken == "hash":
                data["citation"]["content_sha256"] = "f" * 64
            else:
                data["location"]["char_start"] += 1
        return result

    monkeypatch.setattr(example, "call", changed)
    with pytest.raises(example.CheckFailed, match="public citation"):
        example.evaluate(tmp_path)
    assert not list(tmp_path.rglob("summary.json"))
