"""Check collection and layout paths against the local output boundary."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError
from ..core.security import canonical_path, is_os_root_alias, is_within


def _absolute_path(value: Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace roots must be absolute paths without traversal.")
    _reject_link_chain(path)
    return canonical_path(path)


def _configured_output_root(config: Config) -> Path:
    security = config.raw.get("security", {})
    raw = security.get("output_root", "") if isinstance(security, dict) else ""
    if not isinstance(raw, str) or not raw.strip():
        return canonical_path(config.security.output_root)
    raw_path = Path(os.path.expandvars(os.path.expanduser(raw.strip())))
    if not raw_path.is_absolute():
        raw_path = config.home / raw_path
    _reject_link_chain(raw_path)
    return canonical_path(raw_path)


def _same_path(left: Path, right: Path) -> bool:
    return os.path.normcase(str(canonical_path(left))) == os.path.normcase(str(canonical_path(right)))


def _paths_overlap(left: Path, right: Path) -> bool:
    return is_within(left, right) or is_within(right, left)


def _reject_registered_workspace_overlap(
    candidate_paths: tuple[Path, ...] | list[Path], registered_roots: Any
) -> None:
    for registered_root in registered_roots:
        root = Path(registered_root)
        if any(_paths_overlap(root, candidate) for candidate in candidate_paths):
            raise WorkbenchError(
                ErrorCode.WORKSPACE_INVALID,
                "Derived workspace paths must not overlap a registered source workspace.",
            )


def _path_chain_within(path: Path, root: Path) -> list[Path]:
    canonical_root = canonical_path(root)
    current = canonical_path(path)
    if not is_within(canonical_root, current):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection path is outside output_root.")
    chain = [current]
    while not _same_path(current, canonical_root):
        parent = current.parent
        if _same_path(parent, current):
            raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection path is outside output_root.")
        current = parent
        chain.append(current)
    return chain


def _validate_output_path(path: Path, allowed_root: Path) -> Path:
    _reject_link_chain(allowed_root)
    _reject_link_chain(path)
    root = canonical_path(allowed_root)
    resolved = canonical_path(path)
    if not is_within(root, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection path is outside output_root.")
    return resolved


def _reject_link_chain(path: Path) -> None:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = candidate.absolute()
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        if part in {"", "."}:
            continue
        current = current / part
        if current != candidate and is_os_root_alias(current):
            continue
        try:
            if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Workspace paths must not use links or junctions.")
        except OSError:
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Workspace paths must not use links or junctions.") from None


def _ensure_directory(path: Path, *, allowed_root: Path | None = None) -> None:
    candidate = Path(path)
    canonical_root = canonical_path(allowed_root) if allowed_root is not None else None
    if allowed_root is not None:
        _validate_output_path(candidate, allowed_root)
    else:
        _reject_link_chain(candidate)
    missing: list[Path] = []
    current = candidate
    while not current.exists():
        if current.parent == current:
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace directory path is unavailable.")
        missing.append(current)
        current = current.parent
        if canonical_root is not None and is_within(canonical_root, current):
            _validate_output_path(current, allowed_root)
        else:
            _reject_link_chain(current)
    if canonical_root is not None and is_within(canonical_root, current):
        _validate_output_path(current, allowed_root)
    else:
        _reject_link_chain(current)
    if not current.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace directory path is not a directory.")
    for directory in reversed(missing):
        parent = directory.parent
        if canonical_root is not None and is_within(canonical_root, directory):
            if _same_path(directory, canonical_root):
                _reject_link_chain(parent)
            else:
                _validate_output_path(parent, allowed_root)
            _validate_output_path(directory, allowed_root)
        else:
            _reject_link_chain(parent)
            _reject_link_chain(directory)
        try:
            directory.mkdir()
        except FileExistsError:
            pass
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create a workspace directory.") from None
        if canonical_root is not None and is_within(canonical_root, directory):
            _validate_output_path(directory, allowed_root)
        else:
            _reject_link_chain(directory)
        if not directory.is_dir():
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace directory path is not a directory.")


def _require_directory(path: Path, *, allowed_root: Path | None = None) -> None:
    if allowed_root is not None:
        _validate_output_path(path, allowed_root)
    else:
        _reject_link_chain(path)
    if not path.exists() or not path.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A configured workspace directory is unavailable.")
