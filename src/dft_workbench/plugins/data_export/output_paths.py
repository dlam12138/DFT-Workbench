"""Preflight and recheck of dataset publication targets."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from ...core.security import canonical_path, is_os_root_alias, is_within, resolve_output_path, safe_relative_path

_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _windows_component(component: str) -> None:
    if component.endswith((".", " ")) or any(char in component for char in '<>:"|?*'):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path has a Windows alias component.")
    if component.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path uses a reserved Windows name.")


def _validate_relative_output(value: str) -> Path:
    if type(value) is not str or not value or len(value) > 512 or value != value.strip():
        raise WorkbenchError(ErrorCode.PATH_INVALID, "A valid relative output path is required.")
    raw_parts = re.split(r"[\\/]", value)
    if any(not part for part in raw_parts):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path components are invalid.")
    for part in raw_parts:
        _windows_component(part)
    try:
        return safe_relative_path(value)
    except WorkbenchError:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path is invalid.") from None


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _reject_root_links(root: Path) -> None:
    current = root.absolute()
    for item in (current, *current.parents):
        if item != current and is_os_root_alias(item):
            continue
        if _is_link(item):
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The output root contains a linked path.")


def _reject_link_chain(root: Path, relative: Path) -> None:
    if _is_link(root):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The output root is a link.")
    current = root
    for part in relative.parts:
        current = current / part
        if _is_link(current):
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Output paths through links are not accepted.")


def _check_case_alias(root: Path, relative: Path) -> None:
    current = root
    for part in relative.parts:
        if current.is_dir():
            try:
                matches = [entry for entry in current.iterdir() if entry.name.casefold() == part.casefold()]
            except OSError:
                raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect the output directory.") from None
            if matches and all(entry.name != part for entry in matches):
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An equivalent output path already exists.")
        current /= part


def _candidate(root: Path, relative: Path) -> Path:
    _reject_link_chain(root, relative)
    _check_case_alias(root, relative)
    target = resolve_output_path(root, relative.as_posix(), overwrite=True)
    if not is_within(root, target) or not is_within(root, target.parent):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output path escapes the configured output root.")
    _reject_link_chain(root, relative)
    return target


def preflight_targets(output_root: Path, data_relative: str) -> tuple[Path, str, str, Path]:
    _reject_root_links(output_root)
    root = canonical_path(output_root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not prepare the output root.") from None
    if not root.is_dir() or _is_link(root):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The output root is unavailable or linked.")
    data_parts = _validate_relative_output(data_relative)
    manifest_parts = _validate_relative_output(f"{data_parts.as_posix()}.manifest.json")
    data_target = None
    manifest_target = None
    data_error = None
    manifest_error = None
    try:
        data_target = _candidate(root, data_parts)
    except WorkbenchError as exc:
        data_error = exc
    try:
        manifest_target = _candidate(root, manifest_parts)
    except WorkbenchError as exc:
        manifest_error = exc
    if data_error is not None:
        raise data_error
    if manifest_error is not None:
        raise manifest_error
    assert data_target is not None and manifest_target is not None
    if str(data_target).casefold() == str(manifest_target).casefold():
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Data and manifest paths collide.")
    occupied: list[Path] = []
    for target in (data_target, manifest_target):
        if os.path.lexists(target):
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Output paths through links are not accepted.")
            if not stat.S_ISREG(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Output target is not a regular file.")
            occupied.append(target)
    if occupied:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target already exists.")
    return data_target, data_parts.as_posix(), manifest_parts.as_posix(), manifest_target


def guard_parent(root: Path, relative: str, target: Path) -> None:
    parts = _validate_relative_output(relative)
    _reject_link_chain(root, parts.parent)
    if not is_within(root, target.parent) or canonical_path(target.parent) != target.parent:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output parent changed during publication.")
