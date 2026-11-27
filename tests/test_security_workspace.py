from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.security import is_within, resolve_output_path, resolve_within, safe_relative_path
from dft_workbench.core.workspace import WorkspaceRegistry


def test_workspace_registration_and_resolution(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "OUTCAR").write_text("test", encoding="utf-8")
    registry = WorkspaceRegistry(config)
    info = registry.add(name="catalyst", path=root, workspace_id="catalyst")
    assert info.workspace_id == "catalyst"
    assert registry.resolve("catalyst", "OUTCAR", must_be_file=True).name == "OUTCAR"
    assert registry.list(include_roots=True)[0].root == str(root.resolve())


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


def test_symlink_escape_rejected(config: Config, tmp_path: Path) -> None:
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret").write_text("x", encoding="utf-8")
    link = root / "link"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
        capture_output=True,
        text=True,
        check=False,
    )
    if created.returncode != 0:
        pytest.skip("junction creation is unavailable on this host")
    with pytest.raises(WorkbenchError) as caught:
        resolve_within(root, "link/secret")
    assert caught.value.code == ErrorCode.PATH_SYMLINK_DENIED
