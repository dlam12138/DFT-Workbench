"""Workspace path containment and file-access guards."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
from pathlib import Path, PureWindowsPath

from .errors import ErrorCode, WorkbenchError

_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def _windows_long_path(path: Path) -> Path:
    """Expand 8.3 short names for existing paths; otherwise return the input."""
    if not path.exists():
        return path
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        buffer = ctypes.create_unicode_buffer(32_768)
        length = kernel32.GetLongPathNameW(str(path), buffer, len(buffer))
        if 0 < length < len(buffer):
            return Path(buffer.value)
    except (AttributeError, OSError, ValueError):
        pass
    return path


def canonical_path(path: Path | str) -> Path:
    path = Path(path).expanduser()
    if not path.is_absolute():
        path = path.absolute()
    path = _windows_long_path(path)
    try:
        return path.resolve(strict=False)
    except OSError:
        return path.absolute()


def _norm(path: Path | str) -> str:
    normalized = os.path.realpath(str(path))
    if os.name == "nt":
        if normalized.casefold().startswith("\\\\?\\unc\\"):
            normalized = "\\\\" + normalized[8:]
        elif normalized.startswith("\\\\?\\"):
            normalized = normalized[4:]
    return os.path.normcase(normalized)


def is_within(root: Path | str, candidate: Path | str) -> bool:
    root_text = _norm(root)
    candidate_text = _norm(candidate)
    try:
        common = os.path.commonpath([root_text, candidate_text])
    except ValueError:
        return False
    return common == root_text


def _check_component(component: str) -> None:
    if component in {"", ".", ".."}:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Relative paths must not contain empty, '.' or '..' components.")
    if "\x00" in component:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Path contains a NUL character.")
    if ":" in component:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Path components must not contain a drive separator.")
    stem = component.split(".", 1)[0].casefold()
    if stem in _WINDOWS_RESERVED:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Path contains a reserved Windows device name.")


def safe_relative_path(value: str, *, allow_root: bool = False) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise WorkbenchError(ErrorCode.PATH_INVALID, "A non-empty relative path is required.")
    raw = value.strip()
    if "\x00" in raw:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Path contains a NUL character.")
    if allow_root and raw == ".":
        return Path()
    win = PureWindowsPath(raw)
    if win.drive or raw.startswith(("/", "\\")):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Absolute paths are not accepted.")
    parts = re.split(r"[\\/]+", raw)
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Relative paths must not contain empty, '.' or '..' components.")
    for part in parts:
        _check_component(part)
    return Path(*parts)


def _check_symlink_chain(root: Path, candidate: Path) -> None:
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Path is outside the workspace.") from None
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Symbolic links and junctions are not accepted.")


def resolve_within(
    root: Path,
    relative: str,
    *,
    must_exist: bool = True,
    must_be_dir: bool = False,
    must_be_file: bool = False,
    follow_symlinks: bool = False,
    max_file_size_bytes: int | None = None,
    allow_root: bool = False,
) -> Path:
    root_canonical = canonical_path(root)
    if not root_canonical.exists() or not root_canonical.is_dir():
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace root is unavailable.")
    if not follow_symlinks and (root_canonical.is_symlink() or getattr(root_canonical, "is_junction", lambda: False)()):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The workspace root is a link.")
    relative_path = safe_relative_path(relative, allow_root=allow_root)
    candidate = root_canonical / relative_path
    if not follow_symlinks:
        _check_symlink_chain(root_canonical, candidate)
    resolved = canonical_path(candidate)
    if not is_within(root_canonical, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Path escapes the registered workspace.")
    if must_exist and not resolved.exists():
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Requested file does not exist.")
    if must_be_dir and resolved.exists() and not resolved.is_dir():
        raise WorkbenchError(ErrorCode.PATH_NOT_DIRECTORY, "Requested path is not a directory.")
    if must_be_file and resolved.exists() and not resolved.is_file():
        raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Requested path is not a regular file.")
    if resolved.exists() and resolved.is_file() and max_file_size_bytes is not None:
        try:
            size = resolved.stat().st_size
        except OSError:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not stat the requested file.") from None
        if size > max_file_size_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Requested file exceeds the configured size limit.")
    return resolved


def resolve_output_path(output_root: Path, relative: str, *, overwrite: bool = False) -> Path:
    root = canonical_path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    relative_path = safe_relative_path(relative)
    candidate = root / relative_path
    resolved = canonical_path(candidate)
    if not is_within(root, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output path escapes the configured output root.")
    if resolved.exists() and not overwrite:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Output file already exists and overwrite is disabled.")
    if resolved.exists() and not resolved.is_file():
        raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Output path exists and is not a regular file.")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if not is_within(root, canonical_path(resolved.parent)):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output directory escapes the configured output root.")
    return resolved


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(chunk_size):
                digest.update(chunk)
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read the requested file.") from None
    return digest.hexdigest()
