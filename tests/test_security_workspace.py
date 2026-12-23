from __future__ import annotations

import errno
import os
import subprocess
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import tomli_w

import dft_workbench.core.workspace as workspace_module
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.security import (
    is_os_root_alias,
    is_within,
    rename_directory_no_replace,
    resolve_output_path,
    resolve_within,
    safe_relative_path,
)
from dft_workbench.core.workspace import Workspace, WorkspaceRegistry
from dft_workbench.workspace_layout import collect_slurm_run, init_user_workspace


def test_workspace_registration_and_resolution(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "OUTCAR").write_text("test", encoding="utf-8")
    registry = WorkspaceRegistry(config)
    info = registry.add(name="catalyst", path=root, workspace_id="catalyst")
    assert info.workspace_id == "catalyst"
    assert registry.resolve("catalyst", "OUTCAR", must_be_file=True).name == "OUTCAR"
    assert registry.list(include_roots=True)[0].root == str(root.resolve())


def test_read_only_snapshot_does_not_load_or_modify_the_persistent_registry(
    config: Config, tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    persistent = WorkspaceRegistry(config)
    persistent.add(name="Persistent", path=root, workspace_id="persistent")
    original = persistent.path.read_bytes()
    record = Workspace("temporary", "Temporary", root, "2026-12-02T00:00:00+00:00")
    snapshot = WorkspaceRegistry(config, snapshot=(record,))

    assert [workspace.workspace_id for workspace in snapshot.list()] == ["temporary"]
    with pytest.raises(WorkbenchError, match="read-only"):
        snapshot.remove("temporary")
    with pytest.raises(WorkbenchError, match="read-only"):
        snapshot.add(name="Second", path=root)
    assert snapshot.get("temporary") == record
    assert persistent.path.read_bytes() == original


@pytest.mark.parametrize("relative", ["../secret", "a/../../secret", "/etc/passwd", "C:/Windows/win.ini"])
def test_unsafe_relative_paths_rejected(relative: str) -> None:
    with pytest.raises(WorkbenchError) as caught:
        safe_relative_path(relative)
    assert caught.value.code == ErrorCode.PATH_INVALID


def test_file_size_limit(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "big").write_bytes(b"x" * 2048)
    with pytest.raises(WorkbenchError) as caught:
        resolve_within(root, "big", max_file_size_bytes=1024)
    assert caught.value.code == ErrorCode.FILE_TOO_LARGE


def test_output_guard_refuses_overwrite(config: Config, tmp_path: Path) -> None:
    out = tmp_path / "output"
    out.mkdir()
    (out / "data.csv").write_text("x", encoding="utf-8")
    with pytest.raises(WorkbenchError) as caught:
        resolve_output_path(out, "data.csv")
    assert caught.value.code == ErrorCode.OUTPUT_EXISTS


def test_within_guard_normalizes_extended_windows_path_prefix(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows extended paths are only supported on Windows.")
    root = tmp_path / "output"
    nested = root / "nested"
    nested.mkdir(parents=True)
    extended_root = Path(f"\\\\?\\{root}")
    extended_target = Path(f"\\\\?\\{nested / 'new.csv'}")
    assert is_within(root, extended_target)
    assert is_within(extended_root, nested / "new.csv")


def test_workspace_rejects_relative_path(config: Config) -> None:
    registry = WorkspaceRegistry(config)
    with pytest.raises(WorkbenchError) as caught:
        registry.add(name="relative", path="somewhere")
    assert caught.value.code == ErrorCode.WORKSPACE_INVALID


@pytest.mark.subprocess
def test_symlink_escape_rejected(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret").write_text("x", encoding="utf-8")
    link = root / "link"
    if os.name == "nt":
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            pytest.skip("junction creation is unavailable on this host")
    else:
        os.symlink(outside, link, target_is_directory=True)
    with pytest.raises(WorkbenchError) as caught:
        resolve_within(root, "link/secret")
    assert caught.value.code == ErrorCode.PATH_SYMLINK_DENIED


def _config_with_output_root(tmp_path: Path, output_root: Path, *, allowed_roots: list[Path] | None = None) -> Config:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    config_path = home / "config.toml"
    payload = {"security": {"output_root": str(output_root).replace("\\", "/")}}
    if allowed_roots is not None:
        payload["security"]["allowed_roots"] = [str(path).replace("\\", "/") for path in allowed_roots]
    config_path.write_text(tomli_w.dumps(payload), encoding="utf-8")
    return Config.load(home=home, config_path=config_path)


def test_user_workspace_rejects_inbox_inside_or_containing_output_root(tmp_path: Path) -> None:
    output_root = tmp_path / "output"
    inside_config = _config_with_output_root(tmp_path / "inside", output_root)
    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(inside_config, workspace_id="inside", inbox_root=output_root)
    assert caught.value.code == ErrorCode.PATH_OUTSIDE_WORKSPACE

    root = tmp_path / "contains"
    inbox_path = root / "contains" / "inbox"
    output_config = _config_with_output_root(tmp_path / "outer", inbox_path / "derived-output")
    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(output_config, workspace_id="contains", inbox_root=root)
    assert caught.value.code == ErrorCode.PATH_OUTSIDE_WORKSPACE


@pytest.mark.parametrize("task_name", ["..", "../escape", "bad/name", r"bad\name", "CON", "LPT1.txt", "trailing."])
def test_collect_slurm_rejects_unsafe_task_names(config: Config, task_name: str) -> None:
    with pytest.raises(WorkbenchError) as caught:
        collect_slurm_run(
            config,
            workspace_id="workspace",
            task_name=task_name,
            run_id="0123456789abcdef0123456789abcdef",
        )
    assert caught.value.code == ErrorCode.PATH_INVALID


@pytest.mark.subprocess
def test_user_workspace_rejects_link_like_inbox_root(config: Config, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    junction = tmp_path / "inbox-junction"
    if os.name == "nt":
        created = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
            capture_output=True,
            text=True,
            check=False,
        )
        if created.returncode != 0:
            pytest.skip("junction creation is unavailable on this host")
    else:
        os.symlink(outside, junction, target_is_directory=True)
    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(config, workspace_id="linked", inbox_root=junction)
    assert caught.value.code == ErrorCode.PATH_SYMLINK_DENIED


def test_user_workspace_checks_allowed_roots(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    config = _config_with_output_root(tmp_path, tmp_path / "output", allowed_roots=[allowed])
    with pytest.raises(WorkbenchError) as caught:
        init_user_workspace(config, workspace_id="denied", inbox_root=tmp_path / "elsewhere")
    assert caught.value.code == ErrorCode.PATH_OUTSIDE_WORKSPACE


def test_concurrent_user_workspace_registration_keeps_all_records(config: Config, tmp_path: Path) -> None:
    inbox_root = tmp_path / "inboxes"
    workspace_ids = ["race_a", "race_b", "same"] + ["same"] * 6

    def initialize(workspace_id: str) -> dict:
        return init_user_workspace(config, workspace_id=workspace_id, inbox_root=inbox_root)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(initialize, workspace_ids))

    assert {item["workspace_id"] for item in results} == {"race_a", "race_b", "same"}
    registered = {item.workspace_id for item in WorkspaceRegistry(config).list()}
    assert registered == {"race_a", "race_b", "same"}
    layout = tomllib.loads((config.home / "workspace_layouts.toml").read_text(encoding="utf-8"))
    assert set(layout["workspaces"]) == registered


def test_workspace_registry_lock_fails_immediately_on_noncontention_oserror(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps: list[float] = []

    if os.name == "nt":
        import msvcrt

        def fail_lock(_fd: int, _mode: int, _count: int) -> None:
            raise OSError(errno.EINVAL, "invalid lock request")

        monkeypatch.setattr(msvcrt, "locking", fail_lock)
    else:
        import fcntl

        def fail_flock(_fd: int, _operation: int) -> None:
            raise OSError(errno.EINVAL, "invalid lock request")

        monkeypatch.setattr(fcntl, "flock", fail_flock)

    monkeypatch.setattr(workspace_module.time, "sleep", sleeps.append)

    with pytest.raises(WorkbenchError) as caught:
        with workspace_module.workspace_registry_lock(config.home):
            pytest.fail("The registry lock unexpectedly succeeded.")

    assert caught.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert sleeps == []


def test_workspace_registry_lock_times_out_on_lock_contention(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = 0
    monkeypatch.setattr(workspace_module, "WORKSPACE_REGISTRY_LOCK_TIMEOUT_SECONDS", 0.01)

    if os.name == "nt":
        import msvcrt

        def contend(_fd: int, _mode: int, _count: int) -> None:
            nonlocal attempts
            attempts += 1
            raise OSError(errno.EACCES, "lock is held")

        monkeypatch.setattr(msvcrt, "locking", contend)
    else:
        import fcntl

        def contend_flock(_fd: int, _operation: int) -> None:
            nonlocal attempts
            attempts += 1
            raise OSError(errno.EAGAIN, "lock is held")

        monkeypatch.setattr(fcntl, "flock", contend_flock)

    started = time.monotonic()

    with pytest.raises(WorkbenchError) as caught:
        with workspace_module.workspace_registry_lock(config.home):
            pytest.fail("The registry lock unexpectedly succeeded.")

    assert caught.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert attempts >= 1
    assert time.monotonic() - started < 1


def test_workspace_registry_lock_timeout_includes_same_process_thread_wait(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_module, "WORKSPACE_REGISTRY_LOCK_TIMEOUT_SECONDS", 0.05)
    held = threading.Event()
    release = threading.Event()

    def hold_registry_lock() -> None:
        with workspace_module.workspace_registry_lock(config.home):
            held.set()
            if not release.wait(timeout=2):
                raise AssertionError("Timed out waiting for the test to release the registry lock.")

    def wait_for_registry_lock() -> None:
        with workspace_module.workspace_registry_lock(config.home):
            return

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(hold_registry_lock)
        assert held.wait(timeout=1)
        started = time.monotonic()
        waiter = pool.submit(wait_for_registry_lock)
        try:
            with pytest.raises(WorkbenchError) as caught:
                waiter.result(timeout=1)
        finally:
            release.set()
        holder.result(timeout=1)

    assert caught.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert time.monotonic() - started < 0.5


def test_rename_directory_no_replace_refuses_existing_empty_directory(tmp_path: Path) -> None:
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    (source / "payload.txt").write_text("published", encoding="utf-8")
    destination.mkdir()

    with pytest.raises(FileExistsError):
        rename_directory_no_replace(source, destination)
    assert source.is_dir()
    assert (source / "payload.txt").is_file()
    assert list(destination.iterdir()) == []


def test_is_os_root_alias_behavior(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_os_root_alias(tmp_path) is False
    monkeypatch.setattr("dft_workbench.core.security.sys.platform", "linux")
    assert is_os_root_alias(Path("/tmp")) is False
