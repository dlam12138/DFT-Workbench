"""Shared corpus, catalog, and snapshot helpers for knowledge plugin tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry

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


def _manifest(env: KnowledgeEnv, document_id: str) -> dict:
    paths = sorted((env.output / "knowledge" / "normalized" / document_id).glob("*/manifest.json"))
    assert paths, document_id
    candidates = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    return max(candidates, key=lambda item: item.get("fetched_at", ""))


def _normalized_snapshot(env: KnowledgeEnv, document_id: str, revision_id: str) -> dict:
    base = env.output / "knowledge" / "normalized" / document_id / revision_id
    snapshot = {}
    for name in ("document.txt", "chunks.jsonl", "manifest.json"):
        path = base / name
        snapshot[name] = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    return snapshot
