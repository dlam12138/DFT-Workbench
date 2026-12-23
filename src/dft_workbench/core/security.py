"""Workspace path containment and file-access guards."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import re
import stat
import sys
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
_SEP_RE = re.compile(r"[\\/]+")
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
_KERNEL32: ctypes.WinDLL | None = None


def _get_kernel32() -> ctypes.WinDLL | None:
    global _KERNEL32
    if _KERNEL32 is None and os.name == "nt":
        try:
            _KERNEL32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        except AttributeError:
            return None
    return _KERNEL32


def _windows_long_path(path: Path) -> Path:
    """Expand 8.3 short names for existing paths; otherwise return the input."""
    if os.name != "nt":
        return path
    text = str(path)
    if "~" not in text or not path.exists():
        return path
    try:
        kernel32 = _get_kernel32()
        if kernel32 is None:
            return path
        buffer = ctypes.create_unicode_buffer(32_768)
        length = kernel32.GetLongPathNameW(text, buffer, len(buffer))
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


def _strip_extended_normcase(normalized: str) -> str:
    if os.name == "nt":
        if normalized.casefold().startswith("\\\\?\\unc\\"):
            normalized = "\\\\" + normalized[8:]
        elif normalized.startswith("\\\\?\\"):
            normalized = normalized[4:]
    return os.path.normcase(normalized)


def _norm(path: Path | str) -> str:
    return _strip_extended_normcase(os.path.realpath(str(path)))


def is_within(root: Path | str, candidate: Path | str) -> bool:
    root_text = _norm(root)
    candidate_text = _norm(candidate)
    try:
        common = os.path.commonpath([root_text, candidate_text])
    except ValueError:
        return False
    return common == root_text


def _is_within_resolved(root_canonical: Path, resolved_canonical: Path) -> bool:
    root_text = _strip_extended_normcase(str(root_canonical))
    candidate_text = _strip_extended_normcase(str(resolved_canonical))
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
    parts = _SEP_RE.split(raw)
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Relative paths must not contain empty, '.' or '..' components.")
    for part in parts:
        _check_component(part)
    return Path(*parts)


def _is_link_or_junction(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt" and (getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
        return bool(path.is_symlink() or getattr(path, "is_junction", lambda: False)())
    return False


def _check_symlink_chain(root: Path, candidate: Path) -> None:
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Path is outside the workspace.") from None
    current = root
    for part in relative.parts:
        current = current / part
        if _is_link_or_junction(current):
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
    try:
        root_stat = root_canonical.stat()
    except OSError:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace root is unavailable.") from None
    if not stat.S_ISDIR(root_stat.st_mode):
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace root is unavailable.")
    if not follow_symlinks and _is_link_or_junction(root_canonical):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The workspace root is a link.")
    relative_path = safe_relative_path(relative, allow_root=allow_root)
    candidate = root_canonical / relative_path
    if not follow_symlinks:
        _check_symlink_chain(root_canonical, candidate)
    resolved = canonical_path(candidate)
    if not _is_within_resolved(root_canonical, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Path escapes the registered workspace.")
    try:
        resolved_stat = resolved.stat()
    except OSError:
        if must_exist:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Requested file does not exist.") from None
        return resolved
    if must_be_dir and not stat.S_ISDIR(resolved_stat.st_mode):
        raise WorkbenchError(ErrorCode.PATH_NOT_DIRECTORY, "Requested path is not a directory.")
    if must_be_file and not stat.S_ISREG(resolved_stat.st_mode):
        raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Requested path is not a regular file.")
    if stat.S_ISREG(resolved_stat.st_mode) and max_file_size_bytes is not None:
        if resolved_stat.st_size > max_file_size_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Requested file exceeds the configured size limit.")
    return resolved


def resolve_output_path(output_root: Path, relative: str, *, overwrite: bool = False) -> Path:
    root = canonical_path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    relative_path = safe_relative_path(relative)
    candidate = root / relative_path
    resolved = canonical_path(candidate)
    if not _is_within_resolved(root, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output path escapes the configured output root.")
    try:
        resolved_stat = resolved.stat()
    except OSError:
        resolved_stat = None
    if resolved_stat is not None:
        if not overwrite:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Output file already exists and overwrite is disabled.")
        if not stat.S_ISREG(resolved_stat.st_mode):
            raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Output path exists and is not a regular file.")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if not _is_within_resolved(root, canonical_path(resolved.parent)):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output directory escapes the configured output root.")
    return resolved


def is_os_root_alias(path: Path) -> bool:
    """Allow macOS top-level /tmp, /var, and /etc links to /private/* as ancestors only."""
    if sys.platform != "darwin":
        return False
    if path not in {Path("/tmp"), Path("/var"), Path("/etc")}:
        return False
    try:
        return path.is_symlink() and path.resolve() == Path("/private") / path.name
    except OSError:
        return False


def rename_directory_no_replace(source: Path, destination: Path) -> None:
    """Publish one directory atomically without replacing an existing file or directory."""
    if sys.platform == "win32":
        os.rename(source, destination)
        return
    if sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise OSError(errno.ENOSYS, "renameat2 is unavailable")
        renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        renameat2.restype = ctypes.c_int
        ctypes.set_errno(0)
        rc = renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    elif sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        renamex_np = getattr(libc, "renamex_np", None)
        if renamex_np is None:
            raise OSError(errno.ENOSYS, "renamex_np is unavailable")
        renamex_np.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        renamex_np.restype = ctypes.c_int
        ctypes.set_errno(0)
        rc = renamex_np(os.fsencode(source), os.fsencode(destination), 0x00000004)
    else:
        raise OSError(errno.ENOSYS, "No-replace directory rename is unavailable on this platform.")
    if rc != 0:
        err = ctypes.get_errno()
        if err in {errno.EEXIST, errno.ENOTEMPTY}:
            raise FileExistsError(err, os.strerror(err), str(destination))
        raise OSError(err, os.strerror(err), str(source), None, str(destination))


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(chunk_size):
                digest.update(chunk)
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read the requested file.") from None
    return digest.hexdigest()
