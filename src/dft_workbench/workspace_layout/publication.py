"""Publish and verify files under pinned directory handles or POSIX descriptors."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from ..core.config import require_supported_platform
from ..core.errors import ErrorCode, WorkbenchError
from .paths import _reject_link_chain, _validate_output_path

_COPY_CHUNK_SIZE = 1024 * 1024

if os.name == "nt":
    from ctypes import wintypes

    _FILE_LIST_DIRECTORY = 0x00000001
    _DELETE = 0x00010000
    _FILE_READ_ATTRIBUTES = 0x00000080
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _FILE_SHARE_DELETE = 0x00000004
    _OPEN_EXISTING = 3
    _FILE_DISPOSITION_INFO_CLASS = 4
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

    class _FileTime(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FileTime),
            ("ftLastAccessTime", _FileTime),
            ("ftLastWriteTime", _FileTime),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    class _FileDispositionInfo(ctypes.Structure):
        _fields_ = [("DeleteFile", ctypes.c_ubyte)]

    def _windows_file_api() -> Any:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        kernel32.CreateFileW.restype = wintypes.HANDLE
        kernel32.GetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_ByHandleFileInformation),
        ]
        kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
        kernel32.SetFileInformationByHandle.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        return kernel32

    def _temporary_file_windows_identity(file_descriptor: int) -> tuple[int, int, int]:
        import msvcrt

        handle = wintypes.HANDLE(msvcrt.get_osfhandle(file_descriptor))
        information = _ByHandleFileInformation()
        if not _windows_file_api().GetFileInformationByHandle(handle, ctypes.byref(information)):
            raise OSError(ctypes.get_last_error(), "Could not inspect a temporary collection file.")
        return (
            information.dwVolumeSerialNumber,
            information.nFileIndexHigh,
            information.nFileIndexLow,
        )


def _temporary_file_identity(file_descriptor: int) -> tuple[int, int, int | None]:
    if os.name == "nt":
        return _temporary_file_windows_identity(file_descriptor)
    info = os.fstat(file_descriptor)
    return info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)


def _preflight_existing_file(
    path: Path,
    expected_size: int | None,
    expected_sha256: str | None,
    *,
    allowed_root: Path,
) -> tuple[int, int, int] | None:
    _validate_output_path(path, allowed_root)
    if not path.exists():
        return None
    identity = _read_verified_file(
        path,
        allowed_root=allowed_root,
        expected_size=expected_size,
        expected_sha256=expected_sha256,
    )
    _validate_output_path(path, allowed_root)
    try:
        current = os.stat(path, follow_symlinks=False)
    except OSError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed after verification.") from None
    if not stat.S_ISREG(current.st_mode) or _file_identity(current) != identity:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed after verification.")
    return identity


@contextmanager
def _pin_directory_chain(root: Path, directory: Path) -> Iterator[None]:
    """Hold Windows handles or POSIX directory descriptors across publication."""
    require_supported_platform()
    root_text = os.path.abspath(os.fspath(root))
    directory_text = os.path.abspath(os.fspath(directory))
    try:
        common = os.path.commonpath((root_text, directory_text))
    except ValueError:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection directory is outside output_root.") from None
    if os.path.normcase(common) != os.path.normcase(root_text):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection directory is outside output_root.")

    relative = os.path.relpath(directory_text, root_text)
    parts = () if relative == os.curdir else Path(relative).parts
    if any(part in {"", ".", ".."} for part in parts):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "A collection directory is outside output_root.")
    directories = [Path(root_text)]
    for part in parts:
        directories.append(directories[-1] / part)

    if os.name == "nt":
        kernel32 = _windows_file_api()
        invalid_handle = ctypes.c_void_p(-1).value
        handles: list[int] = []
        try:
            for path in directories:
                handle = kernel32.CreateFileW(
                    str(path),
                    # FILE_LIST_DIRECTORY is required for the directory rename share check.
                    _FILE_LIST_DIRECTORY,
                    # Deliberately omit FILE_SHARE_DELETE while publication is in progress.
                    _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                    None,
                    _OPEN_EXISTING,
                    _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                    None,
                )
                if handle is None or handle == invalid_handle:
                    raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not secure a collection directory.")
                handles.append(handle)
                information = _ByHandleFileInformation()
                if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
                    raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not inspect a collection directory.")
                attributes = information.dwFileAttributes
                if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                    raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Collection directories must not be links.")
                if not attributes & _FILE_ATTRIBUTE_DIRECTORY:
                    raise WorkbenchError(ErrorCode.PATH_INVALID, "A collection path component is not a directory.")
            yield
        finally:
            for handle in reversed(handles):
                kernel32.CloseHandle(handle)
        return

    def _posix_dir_open_error(exc: OSError, target: Path | str, *, dir_fd: int | None = None) -> WorkbenchError:
        if exc.errno == errno.ELOOP:
            return WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Collection directories must not be links.")
        if exc.errno == errno.ENOTDIR:
            try:
                info = (
                    os.stat(target, follow_symlinks=False)
                    if dir_fd is None
                    else os.stat(target, dir_fd=dir_fd, follow_symlinks=False)
                )
            except OSError:
                info = None
            if info is not None and stat.S_ISLNK(info.st_mode):
                return WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Collection directories must not be links.")
            return WorkbenchError(ErrorCode.PATH_INVALID, "A collection path component is not a directory.")
        return WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not secure a collection directory.")

    _reject_link_chain(Path(root_text))
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fds: list[tuple[Path, int, tuple[int, int]]] = []
    try:
        root_path = Path(root_text)
        try:
            root_fd = os.open(root_path, dir_flags)
        except OSError as exc:
            raise _posix_dir_open_error(exc, root_path) from None
        root_stat = os.fstat(root_fd)
        if not stat.S_ISDIR(root_stat.st_mode):
            os.close(root_fd)
            raise WorkbenchError(ErrorCode.PATH_INVALID, "A collection path component is not a directory.")
        fds.append((root_path, root_fd, (root_stat.st_dev, root_stat.st_ino)))
        current_path = root_path
        for part in parts:
            parent_fd = fds[-1][1]
            current_path = current_path / part
            try:
                fd = os.open(part, dir_flags, dir_fd=parent_fd)
            except OSError as exc:
                raise _posix_dir_open_error(exc, part, dir_fd=parent_fd) from None
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode):
                os.close(fd)
                raise WorkbenchError(ErrorCode.PATH_INVALID, "A collection path component is not a directory.")
            fds.append((current_path, fd, (info.st_dev, info.st_ino)))
        yield
        for pinned_path, _fd, expected_id in fds:
            try:
                after = os.stat(pinned_path, follow_symlinks=False)
            except OSError:
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection directory changed during publication.") from None
            if stat.S_ISLNK(after.st_mode) or not stat.S_ISDIR(after.st_mode) or (after.st_dev, after.st_ino) != expected_id:
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection directory changed during publication.")
    finally:
        for _path, fd, _expected_id in reversed(fds):
            try:
                os.close(fd)
            except OSError:
                pass


if os.name == "nt":

    def _mark_file_for_deletion(kernel32: Any, handle: int) -> None:
        disposition = _FileDispositionInfo(1)
        kernel32.SetFileInformationByHandle(
            handle,
            _FILE_DISPOSITION_INFO_CLASS,
            ctypes.byref(disposition),
            ctypes.sizeof(disposition),
        )


def _remove_owned_temp_file(path: Path, expected_identity: tuple[int, int, int | None] | None) -> None:
    if expected_identity is None:
        return
    if os.name == "nt":
        try:
            kernel32 = _windows_file_api()
            handle = kernel32.CreateFileW(
                str(path),
                _DELETE | _FILE_READ_ATTRIBUTES,
                _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
                None,
                _OPEN_EXISTING,
                _FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
        except OSError:
            return
        invalid_handle = ctypes.c_void_p(-1).value
        if handle is None or handle == invalid_handle:
            return
        try:
            information = _ByHandleFileInformation()
            if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
                return
            attributes = information.dwFileAttributes
            if attributes & (_FILE_ATTRIBUTE_DIRECTORY | _FILE_ATTRIBUTE_REPARSE_POINT):
                return
            identity = (
                information.dwVolumeSerialNumber,
                information.nFileIndexHigh,
                information.nFileIndexLow,
            )
            if identity == expected_identity:
                _mark_file_for_deletion(kernel32, handle)
        except OSError:
            pass
        finally:
            kernel32.CloseHandle(handle)
        return

    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        _reject_link_chain(path.parent)
        parent_fd = os.open(path.parent, dir_flags)
    except (OSError, WorkbenchError):
        return
    try:
        info = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return
        identity = (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None))
        if identity == expected_identity:
            os.unlink(path.name, dir_fd=parent_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(parent_fd)
        except OSError:
            pass


def _publish_copy_no_replace(
    source: Path,
    destination: Path,
    *,
    expected_size: int,
    expected_sha256: str,
    allowed_root: Path,
) -> None:
    temporary: Path | None = None
    temporary_identity: tuple[int, int] | None = None
    temporary_file_identity: tuple[int, int, int | None] | None = None
    try:
        with _pin_directory_chain(allowed_root, destination.parent):
            try:
                existing_identity = _preflight_existing_file(
                    destination,
                    expected_size,
                    expected_sha256,
                    allowed_root=allowed_root,
                )
                if existing_identity is not None:
                    return
                _validate_output_path(destination.parent, allowed_root)
                _reject_link_chain(source)
                source_path_stat = os.stat(source, follow_symlinks=False)
                if not stat.S_ISREG(source_path_stat.st_mode):
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "A source file is not a regular file.")
                with source.open("rb") as source_handle:
                    source_open_stat = os.fstat(source_handle.fileno())
                    if _file_identity(source_open_stat) != _file_identity(source_path_stat):
                        raise WorkbenchError(
                            ErrorCode.COMPUTE_RESULT_INVALID,
                            "A source file changed while it was being collected.",
                        )
                    _validate_output_path(destination.parent, allowed_root)
                    with tempfile.NamedTemporaryFile(
                        mode="wb", dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False
                    ) as target_handle:
                        temporary = Path(target_handle.name)
                        temporary_file_identity = _temporary_file_identity(target_handle.fileno())
                        temporary_stat = os.fstat(target_handle.fileno())
                        if not stat.S_ISREG(temporary_stat.st_mode):
                            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file is invalid.")
                        temporary_identity = (temporary_stat.st_dev, temporary_stat.st_ino)
                        _validate_output_path(destination.parent, allowed_root)
                        _validate_output_path(temporary, allowed_root)
                        digest = hashlib.sha256()
                        written = 0
                        while True:
                            remaining = expected_size - written
                            chunk = source_handle.read(min(_COPY_CHUNK_SIZE, remaining + 1))
                            if not chunk:
                                break
                            if written + len(chunk) > expected_size:
                                raise WorkbenchError(
                                    ErrorCode.COMPUTE_RESULT_INVALID,
                                    "A source file grew beyond its verified size while it was being collected.",
                                )
                            _validate_output_path(temporary, allowed_root)
                            _validate_output_path(destination.parent, allowed_root)
                            if target_handle.write(chunk) != len(chunk):
                                raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write a collection file.")
                            digest.update(chunk)
                            written += len(chunk)
                        source_final_stat = os.fstat(source_handle.fileno())
                        if _file_identity(source_final_stat) != _file_identity(source_open_stat):
                            raise WorkbenchError(
                                ErrorCode.COMPUTE_RESULT_INVALID,
                                "A source file changed while it was being collected.",
                            )
                        _validate_output_path(temporary, allowed_root)
                        _validate_output_path(destination.parent, allowed_root)
                        if written != expected_size or digest.hexdigest() != expected_sha256:
                            raise WorkbenchError(
                                ErrorCode.COMPUTE_RESULT_INVALID,
                                "A source file changed while it was being collected.",
                            )
                        target_handle.flush()
                        os.fsync(target_handle.fileno())
                        temporary_final = os.fstat(target_handle.fileno())
                        if (
                            (temporary_final.st_dev, temporary_final.st_ino) != temporary_identity
                            or temporary_final.st_size != expected_size
                        ):
                            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file changed.")
                _validate_output_path(temporary, allowed_root)
                _validate_output_path(destination.parent, allowed_root)
                _link_temp_no_replace(
                    temporary,
                    destination,
                    expected_size,
                    expected_sha256,
                    allowed_root=allowed_root,
                    expected_temporary_identity=temporary_identity,
                    expected_temporary_windows_identity=temporary_file_identity,
                )
            finally:
                if temporary is not None:
                    _remove_owned_temp_file(temporary, temporary_file_identity)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not publish a collection file.") from None


def _publish_bytes_no_replace(destination: Path, data: bytes, *, allowed_root: Path) -> None:
    digest = hashlib.sha256(data).hexdigest()
    temporary: Path | None = None
    temporary_identity: tuple[int, int] | None = None
    temporary_file_identity: tuple[int, int, int | None] | None = None
    try:
        with _pin_directory_chain(allowed_root, destination.parent):
            try:
                existing_identity = _preflight_existing_file(destination, len(data), digest, allowed_root=allowed_root)
                if existing_identity is not None:
                    return
                _validate_output_path(destination.parent, allowed_root)
                with tempfile.NamedTemporaryFile(
                    mode="wb", dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp", delete=False
                ) as handle:
                    temporary = Path(handle.name)
                    temporary_file_identity = _temporary_file_identity(handle.fileno())
                    temporary_stat = os.fstat(handle.fileno())
                    if not stat.S_ISREG(temporary_stat.st_mode):
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file is invalid.")
                    temporary_identity = (temporary_stat.st_dev, temporary_stat.st_ino)
                    _validate_output_path(destination.parent, allowed_root)
                    _validate_output_path(temporary, allowed_root)
                    if handle.write(data) != len(data):
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not write a collection manifest.")
                    _validate_output_path(temporary, allowed_root)
                    _validate_output_path(destination.parent, allowed_root)
                    handle.flush()
                    os.fsync(handle.fileno())
                    temporary_final = os.fstat(handle.fileno())
                    if (
                        (temporary_final.st_dev, temporary_final.st_ino) != temporary_identity
                        or temporary_final.st_size != len(data)
                    ):
                        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file changed.")
                _validate_output_path(temporary, allowed_root)
                _validate_output_path(destination.parent, allowed_root)
                _link_temp_no_replace(
                    temporary,
                    destination,
                    len(data),
                    digest,
                    allowed_root=allowed_root,
                    expected_temporary_identity=temporary_identity,
                    expected_temporary_windows_identity=temporary_file_identity,
                )
            finally:
                if temporary is not None:
                    _remove_owned_temp_file(temporary, temporary_file_identity)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not publish a collection manifest.") from None


def _link_temp_no_replace(
    temporary: Path,
    destination: Path,
    expected_size: int,
    expected_sha256: str,
    *,
    allowed_root: Path,
    expected_temporary_identity: tuple[int, int] | None = None,
    expected_temporary_windows_identity: tuple[int, int, int | None],
) -> None:
    with ExitStack() as stack:
        pinned: set[str] = set()
        for directory in (temporary.parent, destination.parent):
            key = os.path.normcase(os.path.abspath(directory))
            if key not in pinned:
                stack.enter_context(_pin_directory_chain(allowed_root, directory))
                pinned.add(key)

        _validate_output_path(temporary, allowed_root)
        _validate_output_path(destination.parent, allowed_root)
        temporary_stat = os.stat(temporary, follow_symlinks=False)
        temporary_key = (temporary_stat.st_dev, temporary_stat.st_ino)
        if (
            not stat.S_ISREG(temporary_stat.st_mode)
            or temporary_stat.st_size != expected_size
            or (expected_temporary_identity is not None and temporary_key != expected_temporary_identity)
        ):
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "A temporary collection file is invalid.")
        try:
            _validate_output_path(temporary, allowed_root)
            _validate_output_path(destination.parent, allowed_root)
            os.link(temporary, destination)
        except FileExistsError:
            existing_identity = _preflight_existing_file(
                destination,
                expected_size,
                expected_sha256,
                allowed_root=allowed_root,
            )
            if existing_identity is None:
                raise WorkbenchError(
                    ErrorCode.OUTPUT_EXISTS,
                    "A collection destination changed during publication.",
                ) from None
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "No-replace collection publication is unavailable.") from None
        else:
            try:
                _validate_output_path(destination, allowed_root)
                _validate_output_path(temporary, allowed_root)
                published_stat = _read_verified_file(
                    destination,
                    allowed_root=allowed_root,
                    expected_size=expected_size,
                    expected_sha256=expected_sha256,
                )
                if published_stat != _file_identity(temporary_stat):
                    raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed during publication.")
            except WorkbenchError:
                _unlink_published_file_if_same(destination, expected_temporary_windows_identity)
                raise


def _file_identity(file_stat: os.stat_result) -> tuple[int, int, int]:
    return file_stat.st_dev, file_stat.st_ino, file_stat.st_size


def _unlink_published_file_if_same(path: Path, expected_identity: tuple[int, int, int | None]) -> None:
    _remove_owned_temp_file(path, expected_identity)


def _read_verified_file(
    path: Path,
    *,
    allowed_root: Path,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    max_bytes: int | None = None,
    include_bytes: bool = False,
) -> tuple[bytes, int, str] | tuple[int, int, int]:
    """Read and validate one stable regular-file handle under output_root."""
    try:
        _validate_output_path(path, allowed_root)
        path_before = os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(path_before.st_mode):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination is not a regular file.")
        if expected_size is not None and path_before.st_size != expected_size:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A different file already exists at a collection destination.")
        if max_bytes is not None and path_before.st_size > max_bytes:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An existing collection manifest is too large.")
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or _file_identity(opened) != _file_identity(path_before):
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed while being opened.")
            while True:
                remaining = expected_size - size if expected_size is not None else None
                read_size = min(_COPY_CHUNK_SIZE, remaining + 1) if remaining is not None else _COPY_CHUNK_SIZE
                chunk = handle.read(read_size)
                if not chunk:
                    break
                size += len(chunk)
                if (expected_size is not None and size > expected_size) or (max_bytes is not None and size > max_bytes):
                    raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination changed while being read.")
                digest.update(chunk)
                if include_bytes:
                    chunks.append(chunk)
            opened_after = os.fstat(handle.fileno())
        _validate_output_path(path, allowed_root)
        path_after = os.stat(path, follow_symlinks=False)
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A collection destination is unavailable or changed.") from None
    actual_digest = digest.hexdigest()
    if (
        _file_identity(opened) != _file_identity(opened_after)
        or _file_identity(opened_after) != _file_identity(path_after)
        or size != opened_after.st_size
        or (expected_size is not None and size != expected_size)
        or (expected_sha256 is not None and actual_digest != expected_sha256)
    ):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A different file exists at a collection destination.")
    if include_bytes:
        return b"".join(chunks), size, actual_digest
    return _file_identity(opened_after)
