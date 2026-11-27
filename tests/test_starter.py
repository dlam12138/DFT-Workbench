from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import dft_workbench.starter as starter_module
from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import WorkbenchError
from dft_workbench.interfaces.cli import main
from dft_workbench.plugins.knowledge.catalog import load_catalog
from dft_workbench.starter import RESOURCE_PATHS, initialize_starter, load_resources


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_offline_starter_fetch_and_citation_readback(tmp_path: Path, monkeypatch) -> None:
    import socket

    def deny_network(*args, **kwargs):
        raise AssertionError("starter must remain offline")

    monkeypatch.setattr(socket, "create_connection", deny_network)
    home = tmp_path / "home"
    assert initialize_starter(home)["fetched"] is False
    assert not (home / "output/knowledge").exists()
    config = Config.load(home=home, config_path=home / "config.toml")
    assert config.enabled_plugins == ("knowledge",)
    resources = load_resources()
    manifest = json.loads((home / "output/starter/manifest.json").read_text())
    assert set(resources) == set(RESOURCE_PATHS)
    for entry in manifest["files"]:
        content = (home / "output/starter" / entry["path"]).read_bytes()
        assert content == resources[entry["path"]]
        assert entry["sha256"] == hashlib.sha256(content).hexdigest()
    catalog = load_catalog(home / "output/starter/catalog/starter.toml")
    assert len(catalog.documents) == 6
    assert all(d.kind == "knowledge_card" and d.version_status == "unknown" and not d.url for d in catalog.documents.values())
    workbench = Workbench(config)
    assert workbench.doctor()["ok"]
    tool_names = {t["name"] for t in workbench.list_tools()}
    assert len(tool_names) == 3
    assert tool_names == {"core_echo", "knowledge_search", "knowledge_read"}
    fetched = workbench.call("knowledge.fetch", rebuild=True)
    assert fetched.status.value == "ok", fetched.to_jsonable()
    search = workbench.call("knowledge.search", query="ENCUT", limit=3)
    assert search.status.value == "ok", search.to_jsonable()
    assert search.data["hits"]
    hit = search.data["hits"][0]
    read = workbench.call("knowledge.read", collection_id=hit["collection_id"], chunk_id=hit["chunk_id"])
    assert read.status.value == "ok", read.to_jsonable()
    assert read.data["chunk_id"] == hit["chunk_id"]


@pytest.mark.parametrize("existing", ["config.toml", "workspaces.toml", "output/starter/keep.txt", "unrelated.txt"])
def test_nonempty_home_is_unchanged(tmp_path: Path, existing: str) -> None:
    home = tmp_path / "home"
    file = home / existing
    file.parent.mkdir(parents=True)
    file.write_text("preserve")
    before = _tree(home)
    with pytest.raises(WorkbenchError, match="new or empty") as error:
        initialize_starter(home)
    assert error.value.code == "OUTPUT_EXISTS"
    assert _tree(home) == before


def test_repeated_init_refuses_without_changes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    initialize_starter(home)
    before = _tree(home)
    with pytest.raises(WorkbenchError):
        initialize_starter(home)
    assert _tree(home) == before


def test_config_failure_rolls_back_and_retry_succeeds(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    original = starter_module._commit_new

    def fail(path, content, owned):
        if path.name == "config.toml":
            raise OSError("injected")
        return original(path, content, owned)

    monkeypatch.setattr(starter_module, "_commit_new", fail)
    with pytest.raises(WorkbenchError) as error:
        initialize_starter(home)
    assert error.value.code == "CONFIG_WRITE_FAILED"
    assert list(home.iterdir()) == []
    monkeypatch.setattr(starter_module, "_commit_new", original)
    assert initialize_starter(home)["ok"]


def test_cli_requires_home_and_refuses_config_override(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("DFTW_CONFIG", str(tmp_path / "live.toml"))
    assert main(["--home", str(home), "starter", "init"]) == 2
    assert not home.exists()
    monkeypatch.delenv("DFTW_CONFIG")
    assert main(["starter", "init"]) == 2
    assert main(["--home", str(home), "--config", str(home / "config.toml"), "starter", "init"]) == 2
    assert not home.exists()


def test_broken_link_home_is_rejected(tmp_path: Path) -> None:
    home = tmp_path / "home"
    try:
        home.symlink_to(tmp_path / "missing", target_is_directory=True)
    except OSError:
        pytest.skip("Host does not allow symlink creation")
    with pytest.raises(WorkbenchError) as error:
        initialize_starter(home)
    assert error.value.code == "PATH_SYMLINK_DENIED"
    assert home.is_symlink()


def test_incomplete_packaged_resources_never_fall_back_to_source(tmp_path: Path, monkeypatch) -> None:
    package = tmp_path / "package"
    partial = package / "_starter_resources/topics"
    partial.mkdir(parents=True)
    (partial / "bands.md").write_text("packaged-only")
    monkeypatch.setattr(starter_module.resources, "files", lambda name: package)
    with pytest.raises(WorkbenchError) as error:
        load_resources()
    assert error.value.code == "FILE_UNREADABLE"


def test_installed_layout_without_resources_cannot_use_source_fallback(tmp_path: Path, monkeypatch) -> None:
    package = tmp_path / "site-packages/dft_workbench"
    package.mkdir(parents=True)
    monkeypatch.setattr(starter_module.resources, "files", lambda name: package)
    monkeypatch.setattr(starter_module, "__file__", str(package / "starter.py"))
    with pytest.raises(WorkbenchError) as error:
        load_resources()
    assert error.value.code == "FILE_UNREADABLE"


@pytest.mark.parametrize("filename", ["config.toml", "workspaces.toml"])
def test_atomic_commit_refuses_foreign_file_created_after_preflight(tmp_path: Path, monkeypatch, filename: str) -> None:
    home = tmp_path / "home"
    original = starter_module.os.link

    def race(source, destination):
        if Path(destination).name == filename:
            Path(destination).write_bytes(b"foreign management file")
        return original(source, destination)

    monkeypatch.setattr(starter_module.os, "link", race)
    with pytest.raises(WorkbenchError) as error:
        initialize_starter(home)
    assert error.value.code == "OUTPUT_EXISTS"
    assert _tree(home) == {filename: b"foreign management file"}


def test_foreign_registry_temporary_file_is_never_overwritten(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    original = starter_module._commit_new

    def race(path, content, owned):
        if path.name == "workspaces.toml":
            (home / "workspaces.tmp").write_bytes(b"foreign temporary file")
        return original(path, content, owned)

    monkeypatch.setattr(starter_module, "_commit_new", race)
    with pytest.raises(WorkbenchError) as error:
        initialize_starter(home)
    assert error.value.code == "OUTPUT_EXISTS"
    assert _tree(home) == {"workspaces.tmp": b"foreign temporary file"}


@pytest.mark.parametrize("relative", ["workspaces.toml", "output/starter/topics/bands.md", ".starter-init.lock"])
def test_rollback_preserves_foreign_replacement(tmp_path: Path, monkeypatch, relative: str) -> None:
    home = tmp_path / "home"
    original = starter_module._commit_new

    def race(path, content, owned):
        if path.name == "config.toml":
            external = home / "external-file"
            external.write_bytes(b"foreign replacement")
            external.replace(home / relative)
            raise OSError("injected config commit failure")
        return original(path, content, owned)

    monkeypatch.setattr(starter_module, "_commit_new", race)
    with pytest.raises(WorkbenchError) as error:
        initialize_starter(home)
    assert error.value.code == "CONFIG_WRITE_FAILED"
    assert _tree(home) == {str(Path(relative)): b"foreign replacement"}


def test_foreign_registry_replacement_cannot_report_success(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    original = starter_module._commit_new

    def race(path, content, owned):
        if path.name == "config.toml":
            external = home / "external-file"
            external.write_bytes(b"foreign registry")
            external.replace(home / "workspaces.toml")
        return original(path, content, owned)

    monkeypatch.setattr(starter_module, "_commit_new", race)
    with pytest.raises(WorkbenchError) as error:
        initialize_starter(home)
    assert error.value.code == "OUTPUT_EXISTS"
    assert _tree(home) == {"workspaces.toml": b"foreign registry"}
