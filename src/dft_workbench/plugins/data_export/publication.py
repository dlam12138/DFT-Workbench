"""Strict, recoverable publication for Data Export artifacts."""

from __future__ import annotations

import csv
import errno
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import DatasetColumn, Status
from ...core.security import canonical_path
from .dataset_format import (
    SERIES_COLUMNS,
    compare_rows,
    normalize_series,
    parse_data_bytes,
    serialize_data,
    validate_columns,
    validate_rows,
)
from .electronic import (
    ELECTRONIC_COLUMNS,
    validate_electronic_semantics,
)
from .extxyz import (
    EXTXYZ_COLUMNS,
    EXTXYZ_DATASET_KIND,
    EXTXYZ_FORMAT,
    ExtxyzEvidenceV2,
    ExtxyzFrame,
    compare_extxyz_frames,
    parse_extxyz_bytes,
    serialize_extxyz,
    validate_extxyz_semantics,
)
from .manifest import (
    DatasetManifestV2,
    SourceRecord,
    ValidationOutcome,
    build_manifest_v2,
    validate_manifest_file,
    validate_source_records,
    verify_v2_pair,
)
from .output_paths import guard_parent, preflight_targets
from .table_columns import MAX_BYTES, MAX_MANIFEST, MAX_ROWS, TABLE_COLUMNS
from .table_validation import validate_table


@dataclass(frozen=True)
class PublicationOutcome:
    operation_id: str
    data_relative_path: str
    manifest_relative_path: str
    data_sha256: str
    manifest_sha256: str
    manifest: dict[str, Any]
    row_count: int
    cleanup_outcome: str
    residuals: list[dict[str, Any]]


@dataclass
class _OwnedObject:
    path: Path
    relative_path: str
    device: int
    inode: int
    birth_ns: int | None
    size_bytes: int
    sha256: str | None
    directory: bool = False

    @classmethod
    def capture_open_file(
        cls,
        root: Path,
        path: Path,
        handle: Any,
        *,
        digest: str | None = None,
    ) -> _OwnedObject:
        info = os.fstat(handle.fileno())
        if not info.st_ino or not stat.S_ISREG(info.st_mode):
            raise OSError("open file identity unavailable")
        return cls(
            path,
            path.relative_to(root).as_posix(),
            info.st_dev,
            info.st_ino,
            getattr(info, "st_birthtime_ns", None),
            info.st_size,
            digest,
            False,
        )

    @classmethod
    def capture(
        cls,
        root: Path,
        path: Path,
        *,
        digest: str | None = None,
        directory: bool = False,
        relative_path: str | None = None,
    ) -> _OwnedObject:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not info.st_ino:
            raise OSError("object identity unavailable")
        if directory and not stat.S_ISDIR(info.st_mode):
            raise OSError("not a directory")
        if not directory and not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        return cls(
            path,
            relative_path if relative_path is not None else path.relative_to(root).as_posix(),
            info.st_dev,
            info.st_ino,
            getattr(info, "st_birthtime_ns", None),
            info.st_size if not directory else 0,
            digest,
            directory,
        )

    def identity(self) -> tuple[int, int, int | None]:
        return self.device, self.inode, self.birth_ns

    def matches(self) -> bool:
        try:
            before = self.path.lstat()
            if stat.S_ISLNK(before.st_mode):
                return False
            if (before.st_dev, before.st_ino, getattr(before, "st_birthtime_ns", None)) != self.identity():
                return False
            if self.directory:
                return stat.S_ISDIR(before.st_mode)
            if not stat.S_ISREG(before.st_mode) or before.st_size != self.size_bytes:
                return False
            if self.sha256 is not None and _hash_file(self.path) != self.sha256:
                return False
            after = self.path.lstat()
            return (
                (after.st_dev, after.st_ino, getattr(after, "st_birthtime_ns", None)) == self.identity()
                and after.st_size == self.size_bytes
            )
        except OSError:
            return False

    def journal_value(self) -> dict[str, Any]:
        return {
            "path": self.relative_path,
            "device": self.device,
            "inode": self.inode,
            "birth_ns": self.birth_ns,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "directory": self.directory,
        }


@dataclass
class _Operation:
    output_root: Path
    operation_id: str
    data_relative_path: str
    manifest_relative_path: str
    data_path: Path
    manifest_path: Path
    stage_dir: Path
    journal_path: Path
    stage_dir_record: _OwnedObject | None = None
    journal_record: _OwnedObject | None = None
    data_stage_record: _OwnedObject | None = None
    manifest_stage_record: _OwnedObject | None = None
    data_published: bool = False
    manifest_published: bool = False
    phase: str = "preflight"
    publication_state: str = "staging"
    journal_hasher: Any = None


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _write_all(handle: Any, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = handle.write(view)
        if type(written) is not int or written <= 0:
            raise OSError(errno.ENOSPC, "short write")
        view = view[written:]


def _flush_stage(handle: Any) -> None:
    handle.flush()


def _fsync_stage(handle: Any) -> None:
    os.fsync(handle.fileno())


def _close_stage(handle: Any) -> None:
    handle.close()


def _close_journal(handle: Any) -> None:
    handle.close()


def _flush_journal(handle: Any) -> None:
    handle.flush()


def _fsync_journal(handle: Any) -> None:
    os.fsync(handle.fileno())


def _finish_open_file_record(record: _OwnedObject, handle: Any, content: bytes) -> None:
    info = os.fstat(handle.fileno())
    identity = (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None))
    if identity != record.identity() or not stat.S_ISREG(info.st_mode) or info.st_size != len(content):
        raise OSError("created file handle changed or has an incomplete size")
    record.size_bytes = info.st_size
    record.sha256 = _hash_bytes(content)


def _write_created_file(
    root: Path,
    path: Path,
    content: bytes,
    *,
    close_file: Callable[[Any], None],
    flush_file: Callable[[Any], None],
    fsync_file: Callable[[Any], None],
    failure_message: str,
) -> _OwnedObject:
    handle = None
    failed = False
    record: _OwnedObject | None = None
    try:
        handle = path.open("xb")
        record = _OwnedObject.capture_open_file(root, path, handle)
        _write_all(handle, content)
        flush_file(handle)
        fsync_file(handle)
        _finish_open_file_record(record, handle, content)
    except Exception:
        failed = True
    if handle is not None:
        try:
            close_file(handle)
        except Exception:
            failed = True
    if failed or record is None or not record.matches():
        raise OSError(failure_message) from None
    return record


def _write_stage_file(root: Path, path: Path, content: bytes) -> _OwnedObject:
    return _write_created_file(
        root,
        path,
        content,
        close_file=_close_stage,
        flush_file=_flush_stage,
        fsync_file=_fsync_stage,
        failure_message="staged file write, close, or identity verification failed",
    )


def _write_initial_journal(root: Path, path: Path, content: bytes) -> _OwnedObject:
    return _write_created_file(
        root,
        path,
        content,
        close_file=_close_journal,
        flush_file=_flush_journal,
        fsync_file=_fsync_journal,
        failure_message="recovery file write, close, or identity verification failed",
    )


def _journal_payload(operation: _Operation, phase: str, state: str, objects: list[_OwnedObject]) -> bytes:
    payload = {
        "operation_id": operation.operation_id,
        "phase": phase,
        "publication_state": state,
        "data_path": operation.data_relative_path,
        "manifest_path": operation.manifest_relative_path,
        "owned_objects": [item.journal_value() for item in objects],
    }
    return (json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _append_journal(operation: _Operation, phase: str, state: str, objects: list[_OwnedObject]) -> None:
    record = operation.journal_record
    if record is None or not record.matches():
        raise OSError("recovery identity unavailable")
    fd = os.open(operation.journal_path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0))
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)) != record.identity():
            raise OSError("recovery identity changed")
        view = memoryview(payload := _journal_payload(operation, phase, state, objects))
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.ENOSPC, "short recovery write")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    if operation.journal_hasher is not None:
        operation.journal_hasher.update(payload)
        record.sha256 = operation.journal_hasher.hexdigest()
    else:
        record.sha256 = _hash_file(operation.journal_path)
    record.size_bytes = operation.journal_path.stat().st_size
    if not record.matches():
        raise OSError("recovery content changed")


def _same_identity(record: _OwnedObject, path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return (
        not stat.S_ISLNK(info.st_mode)
        and (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)) == record.identity()
    )


def _link_no_replace(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError as link_error:
        try:
            target.lstat()
        except OSError:
            raise link_error from None
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target)) from None


def _residuals(operation: _Operation) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    try:
        paths = list(operation.stage_dir.iterdir())
    except OSError:
        paths = []
    for path in paths:
        item: dict[str, Any] = {"path": path.relative_to(operation.output_root).as_posix()}
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                item["size_bytes"] = info.st_size
                item["sha256"] = _hash_file(path)
            else:
                item["kind"] = "directory" if stat.S_ISDIR(info.st_mode) else "other"
        except OSError:
            item["kind"] = "unreadable"
        result.append(item)
    for published, path, relative in (
        (operation.data_published, operation.data_path, operation.data_relative_path),
        (operation.manifest_published, operation.manifest_path, operation.manifest_relative_path),
    ):
        if published and os.path.lexists(path):
            item = {"path": relative}
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    item["size_bytes"] = info.st_size
                    item["sha256"] = _hash_file(path)
            except OSError:
                item["kind"] = "unreadable"
            result.append(item)
    return result


def _remove_owned(item: _OwnedObject | None) -> bool:
    if item is None:
        return True
    if not item.matches():
        return False
    try:
        item.path.rmdir() if item.directory else item.path.unlink()
        return True
    except OSError:
        return False


def _cleanup_staging(operation: _Operation, *, keep_recovery: bool) -> tuple[str, list[dict[str, Any]]]:
    manifest_ok = _remove_owned(operation.manifest_stage_record)
    data_ok = _remove_owned(operation.data_stage_record)
    if not (manifest_ok and data_ok):
        return "retained_unverified_stage", _residuals(operation)
    if keep_recovery:
        return "recovery_retained", _residuals(operation)
    try:
        entries = set(operation.stage_dir.iterdir())
    except OSError:
        return "retained_unreadable_stage", _residuals(operation)
    if operation.journal_path not in entries or entries != {operation.journal_path}:
        return "retained_unknown_stage_objects", _residuals(operation)
    if not _remove_owned(operation.journal_record):
        return "retained_recovery_record", _residuals(operation)
    if not _remove_owned(operation.stage_dir_record):
        return "retained_stage_directory", _residuals(operation)
    return "cleaned", []


def _failure(
    operation: _Operation,
    code: ErrorCode | str,
    message: str,
    *,
    phase: str,
    state: str,
) -> WorkbenchError:
    operation.phase = phase
    operation.publication_state = state
    owned = [
        item for item in (operation.data_stage_record, operation.manifest_stage_record)
        if item is not None
    ]
    if operation.journal_record is not None and operation.stage_dir.exists():
        try:
            _append_journal(operation, phase, state, owned)
        except Exception:
            pass
    cleanup, residuals = _cleanup_staging(
        operation,
        keep_recovery=operation.data_published or operation.manifest_published,
    )
    return WorkbenchError(
        code,
        message,
        details={
            "operation_id": operation.operation_id,
            "phase": phase,
            "publication_state": state,
            "residuals": residuals,
            "cleanup_outcome": cleanup,
        },
    )


def _readback(
    path: Path,
    fmt: str,
    series_name: str,
    columns: tuple[DatasetColumn, ...],
) -> tuple[list[dict[str, Any]], bytes]:
    try:
        data = path.read_bytes()
        return parse_data_bytes(data, fmt, series_name, columns), data
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError, csv.Error):
        raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "The export file could not be verified.") from None


def _validate_unoccupied_targets(operation: _Operation) -> None:
    guard_parent(operation.output_root, operation.data_relative_path, operation.data_path)
    guard_parent(operation.output_root, operation.manifest_relative_path, operation.manifest_path)
    for path in (operation.data_path, operation.manifest_path):
        if os.path.lexists(path):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Output paths through links are not accepted.")
            if not stat.S_ISREG(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Output target is not a regular file.")
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target already exists.")


def publish_dataset(
    *,
    output_root: Path,
    data_relative_path: str,
    fmt: str,
    series_name: str,
    rows: list[dict[str, Any]],
    columns: tuple[DatasetColumn, ...],
    status: Status,
    sources: list[SourceRecord],
    assumptions: list[str],
    warnings: list[str],
    workbench_version: str,
    recheck_sources: Callable[[], None],
    analysis: dict[str, Any] | None = None,
    max_file_size_bytes: int | None = None,
) -> PublicationOutcome:
    operation_id = secrets.token_hex(16)
    table = series_name in TABLE_COLUMNS
    if fmt not in {"csv", "json"} or (
        series_name not in SERIES_COLUMNS and series_name not in ELECTRONIC_COLUMNS and not table
    ):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The export format or series is invalid.")
    try:
        normalized_rows = validate_rows(series_name, rows)
    except (TypeError, ValueError, OverflowError):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows are invalid.") from None
    if status not in {Status.OK, Status.PARTIAL}:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series status is invalid.")
    if not validate_columns([item.model_dump(mode="json") for item in columns], series_name):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The export column schema is invalid.")
    electronic = series_name in ELECTRONIC_COLUMNS
    bounded = electronic or table
    if bounded:
        if type(analysis) is not dict:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Required export metadata is missing.")
        if len(normalized_rows) > MAX_ROWS:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The export exceeds the row limit.", details={"reason": "record_limit"})
        try:
            if table:
                if status.value != analysis.get("scientific_status"):
                    raise ValueError
                validate_table(series_name, normalized_rows, analysis, [s.model_dump() for s in sources], warnings)
            else:
                normalized_rows = validate_electronic_semantics(
                    series_name, normalized_rows, analysis, already_validated=True
                )
        except (TypeError, ValueError, OverflowError, IndexError, KeyError, ArithmeticError):
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID, "Export rows do not match the selected dataset metadata.",
                details={"reason": "table_semantics_invalid"} if table else {},
            ) from None
    elif analysis is not None:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "P0 export cannot carry electronic analysis metadata.")
    if any(type(item) is not str or len(item) > 4000 for item in assumptions + warnings):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Export assumptions or warnings are invalid.")

    prepared_data: bytes | None = None
    if bounded:
        try:
            prepared_data = serialize_data(fmt, series_name, columns, normalized_rows)
        except (TypeError, ValueError, OverflowError, csv.Error):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Data could not be serialized.") from None
        data_limit = min(MAX_BYTES, max_file_size_bytes or MAX_BYTES)
        if len(prepared_data) > data_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The data exceeds its file-size limit.")
        try:
            analysis_bytes = json.dumps(analysis, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, OverflowError):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The dataset metadata is malformed.") from None
        if len(analysis_bytes) > min(MAX_MANIFEST, max_file_size_bytes or MAX_MANIFEST):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset metadata exceeds its size limit.")

    try:
        data_path, data_relative, manifest_relative, manifest_path = preflight_targets(output_root, data_relative_path)
    except WorkbenchError as exc:
        raise WorkbenchError(
            exc.code,
            exc.message,
            details={
                "operation_id": operation_id,
                "phase": "target_preflight",
                "publication_state": "staging",
                "residuals": [],
                "cleanup_outcome": "not_started",
            },
        ) from None
    root = canonical_path(output_root)
    operation = _Operation(
        root,
        operation_id,
        data_relative,
        manifest_relative,
        data_path,
        manifest_path,
        root / f".dftw-export-{operation_id}",
        root / f".dftw-export-{operation_id}" / "recovery.jsonl",
    )
    try:
        operation.phase = "stage_directory"
        operation.stage_dir.mkdir(exist_ok=False)
        operation.stage_dir_record = _OwnedObject.capture(root, operation.stage_dir, directory=True)
        operation.phase = "recovery_record"
        if operation.stage_dir_record is None:
            raise OSError("staging directory identity unavailable")
        initial = {
            "operation_id": operation_id,
            "phase": "staging",
            "publication_state": "staging",
            "data_path": operation.data_relative_path,
            "manifest_path": operation.manifest_relative_path,
            "owned_objects": [operation.stage_dir_record.journal_value()],
        }
        initial_bytes = (json.dumps(initial, separators=(",", ":")) + "\n").encode("ascii")
        operation.journal_record = _write_initial_journal(root, operation.journal_path, initial_bytes)
        operation.journal_hasher = hashlib.sha256(initial_bytes)
        _append_journal(operation, "preflight_complete", "staging", [])
    except Exception:
        raise _failure(
            operation,
            ErrorCode.CONFIG_WRITE_FAILED,
            "Could not create the publication staging record.",
            phase=operation.phase,
            state="staging",
        ) from None

    stage_data = operation.stage_dir / "data.stage"
    stage_manifest = operation.stage_dir / "manifest.stage"
    data_bytes = b""
    manifest_payload: dict[str, Any] = {}
    try:
        operation.phase = "stage_data_write"
        data_bytes = prepared_data if prepared_data is not None else serialize_data(fmt, series_name, columns, normalized_rows)
        if max_file_size_bytes is not None and len(data_bytes) > max_file_size_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Export data exceeds its file-size limit.")
        operation.data_stage_record = _write_stage_file(root, stage_data, data_bytes)
        _append_journal(operation, "stage_data_written", "staging", [operation.data_stage_record])
        operation.phase = "stage_data_readback"
        stage_rows, stage_bytes = _readback(stage_data, fmt, series_name, columns)
        if stage_bytes != data_bytes or not compare_rows(normalized_rows, stage_rows):
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged read-back differs.")
        operation.phase = "stage_manifest_write"
        manifest_payload = build_manifest_v2(
            operation_id=operation_id,
            workbench_version=workbench_version,
            series_name=series_name,
            fmt=fmt,
            status=status,
            columns=columns,
            sources=sources,
            assumptions=assumptions,
            warnings=warnings,
            data_relative_path=operation.data_relative_path,
            data_bytes=data_bytes,
            row_count=len(normalized_rows),
            analysis=analysis,
            data_sha256=operation.data_stage_record.sha256 if operation.data_stage_record else None,
        )
        manifest_bytes = (json.dumps(manifest_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        manifest_limit = max_file_size_bytes
        if bounded:
            manifest_limit = min(MAX_MANIFEST, max_file_size_bytes or MAX_MANIFEST)
        if manifest_limit is not None and len(manifest_bytes) > manifest_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The export manifest exceeds its size limit.")
        operation.manifest_stage_record = _write_stage_file(root, stage_manifest, manifest_bytes)
        _append_journal(
            operation,
            "staged_verified",
            "staged_verified",
            [operation.data_stage_record, operation.manifest_stage_record],
        )
        operation.phase = "stage_manifest_readback"
        parsed = DatasetManifestV2.model_validate(json.loads(stage_manifest.read_text(encoding="utf-8")))
        if parsed.model_dump(mode="json", exclude_none=True) != manifest_payload or parsed.operation_id != operation_id:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "Staged manifest read-back differs.")
    except WorkbenchError as exc:
        code = exc.code
        if "readback" in operation.phase:
            code = ErrorCode.EXPORT_VERIFICATION_FAILED
        elif operation.phase == "stage_manifest_write" and exc.code not in {
            ErrorCode.EXPORT_MANIFEST_INVALID, ErrorCode.FILE_TOO_LARGE,
        }:
            code = ErrorCode.CONFIG_WRITE_FAILED
        raise _failure(
            operation,
            code,
            "The staged export could not be verified or prepared.",
            phase=operation.phase,
            state="staging",
        ) from None
    except Exception:
        code = ErrorCode.EXPORT_VERIFICATION_FAILED if "readback" in operation.phase else ErrorCode.CONFIG_WRITE_FAILED
        raise _failure(
            operation,
            code,
            "The staged export could not be verified or prepared.",
            phase=operation.phase,
            state="staging",
        ) from None

    operation.publication_state = "staged_verified"
    final_data_record: _OwnedObject | None = None
    try:
        operation.phase = "source_recheck"
        recheck_sources()
        operation.phase = "target_recheck"
        _validate_unoccupied_targets(operation)
        if operation.data_stage_record is None or not operation.data_stage_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged data identity changed.")
        operation.phase = "data_publish"
        if operation.data_stage_record.device != operation.data_path.parent.stat().st_dev:
            raise OSError("cross-volume data publication")
        try:
            _link_no_replace(stage_data, data_path)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target was claimed by another operation.") from None
        operation.data_published = True
        operation.publication_state = "data_only"
        _append_journal(operation, "data_published", "data_only", [operation.data_stage_record])
        final_data_record = _OwnedObject.capture(
            root,
            data_path,
            digest=operation.data_stage_record.sha256,
            relative_path=operation.data_relative_path,
        )
        if final_data_record.identity() != operation.data_stage_record.identity() or not final_data_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Published data identity changed.")
        operation.phase = "final_data_readback"
        final_bytes = data_path.read_bytes()
        if (
            hashlib.sha256(final_bytes).hexdigest() != operation.data_stage_record.sha256
            or len(final_bytes) != operation.data_stage_record.size_bytes
        ):
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Published data differs from staging.")

        operation.phase = "manifest_publish"
        if operation.manifest_stage_record is None or not operation.manifest_stage_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged manifest identity changed.")
        guard_parent(root, operation.manifest_relative_path, manifest_path)
        if os.path.lexists(manifest_path):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "The manifest target was claimed by another operation.")
        if operation.manifest_stage_record.device != manifest_path.parent.stat().st_dev:
            raise OSError("cross-volume manifest publication")
        try:
            _link_no_replace(stage_manifest, manifest_path)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "The manifest target was claimed by another operation.") from None
        operation.manifest_published = True
        operation.publication_state = "committed"
        _append_journal(
            operation,
            "manifest_committed",
            "committed",
            [operation.data_stage_record, operation.manifest_stage_record],
        )

        operation.phase = "final_pair_verification"
        manifest_raw = manifest_path.read_bytes()
        final_manifest = DatasetManifestV2.model_validate(json.loads(manifest_raw.decode("utf-8")))
        pair_ok, _pair = verify_v2_pair(
            root, manifest_relative, final_manifest, max_file_size_bytes=max_file_size_bytes,
        )
        final_manifest_record = _OwnedObject.capture(
            root,
            manifest_path,
            digest=_hash_bytes(manifest_raw),
            relative_path=operation.manifest_relative_path,
        )
        if (
            final_manifest.operation_id != operation_id
            or final_data_record is None
            or not final_data_record.matches()
            or not _same_identity(final_data_record, data_path)
            or not final_manifest_record.matches()
            or operation.manifest_stage_record is None
            or final_manifest_record.identity() != operation.manifest_stage_record.identity()
            or final_manifest_record.sha256 != operation.manifest_stage_record.sha256
            or not pair_ok
        ):
            operation.publication_state = "committed_unverified"
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "The committed export pair could not be verified.")
        _append_journal(
            operation,
            "verified",
            "committed",
            [operation.data_stage_record, operation.manifest_stage_record],
        )
    except WorkbenchError as exc:
        code = exc.code
        if operation.phase in {"final_data_readback", "final_pair_verification"}:
            code = ErrorCode.EXPORT_VERIFICATION_FAILED
        state = "committed_unverified" if operation.manifest_published else operation.publication_state
        raise _failure(
            operation,
            code,
            "The export publication did not complete verification.",
            phase=operation.phase,
            state=state,
        ) from None
    except Exception:
        code = ErrorCode.EXPORT_VERIFICATION_FAILED if operation.phase in {"final_data_readback", "final_pair_verification"} else ErrorCode.CONFIG_WRITE_FAILED
        state = "committed_unverified" if operation.manifest_published else operation.publication_state
        raise _failure(
            operation,
            code,
            "The export publication did not complete verification.",
            phase=operation.phase,
            state=state,
        ) from None

    cleanup, residuals = _cleanup_staging(operation, keep_recovery=False)
    return PublicationOutcome(
        operation_id=operation_id,
        data_relative_path=operation.data_relative_path,
        manifest_relative_path=operation.manifest_relative_path,
        data_sha256=operation.data_stage_record.sha256 or "",
        manifest_sha256=operation.manifest_stage_record.sha256 or "",
        manifest=manifest_payload,
        row_count=len(normalized_rows),
        cleanup_outcome=cleanup,
        residuals=residuals,
    )


def publish_extxyz(
    *,
    output_root: Path,
    data_relative_path: str,
    frames: list[ExtxyzFrame],
    evidence: ExtxyzEvidenceV2,
    status: Status,
    sources: list[SourceRecord],
    assumptions: list[str],
    warnings: list[str],
    workbench_version: str,
    recheck_sources: Callable[[], None],
    max_file_size_bytes: int | None = None,
) -> PublicationOutcome:
    """Publish a validated Extended XYZ dataset with ADR 0012 manifest-last no-replace semantics."""
    operation_id = secrets.token_hex(16)
    if not frames or status not in {Status.OK, Status.PARTIAL} or status.value != evidence.scientific_status:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The extxyz export frames or status are invalid.")
    if any(type(item) is not str or len(item) > 4000 for item in assumptions + warnings):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Export assumptions or warnings are invalid.")
    try:
        data_bytes = serialize_extxyz(frames, evidence.selection)
        evidence_payload = evidence.model_dump(mode="json")
        evidence_bytes = json.dumps(
            evidence_payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "extxyz data could not be serialized.") from None
    data_limit = min(MAX_BYTES, max_file_size_bytes or MAX_BYTES)
    if len(data_bytes) > data_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The extxyz data exceeds its file-size limit.")
    manifest_limit = min(MAX_MANIFEST, max_file_size_bytes or MAX_MANIFEST)
    if len(evidence_bytes) > manifest_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The extxyz manifest metadata exceeds its size limit.")

    try:
        data_path, data_relative, manifest_relative, manifest_path = preflight_targets(output_root, data_relative_path)
    except WorkbenchError as exc:
        raise WorkbenchError(
            exc.code,
            exc.message,
            details={
                "operation_id": operation_id,
                "phase": "target_preflight",
                "publication_state": "staging",
                "residuals": [],
                "cleanup_outcome": "not_started",
            },
        ) from None

    root = canonical_path(output_root)
    operation = _Operation(
        root,
        operation_id,
        data_relative,
        manifest_relative,
        data_path,
        manifest_path,
        root / f".dftw-export-{operation_id}",
        root / f".dftw-export-{operation_id}" / "recovery.jsonl",
    )
    try:
        operation.phase = "stage_directory"
        operation.stage_dir.mkdir(exist_ok=False)
        operation.stage_dir_record = _OwnedObject.capture(root, operation.stage_dir, directory=True)
        operation.phase = "recovery_record"
        initial = {
            "operation_id": operation_id,
            "phase": "staging",
            "publication_state": "staging",
            "data_path": operation.data_relative_path,
            "manifest_path": operation.manifest_relative_path,
            "owned_objects": [operation.stage_dir_record.journal_value()],
        }
        initial_bytes = (json.dumps(initial, separators=(",", ":")) + "\n").encode("ascii")
        operation.journal_record = _write_initial_journal(root, operation.journal_path, initial_bytes)
        operation.journal_hasher = hashlib.sha256(initial_bytes)
        _append_journal(operation, "preflight_complete", "staging", [])
    except Exception:
        raise _failure(
            operation,
            ErrorCode.CONFIG_WRITE_FAILED,
            "Could not create the publication staging record.",
            phase=operation.phase,
            state="staging",
        ) from None

    stage_data = operation.stage_dir / "data.stage"
    stage_manifest = operation.stage_dir / "manifest.stage"
    manifest_payload: dict[str, Any] = {}
    try:
        operation.phase = "stage_data_write"
        operation.data_stage_record = _write_stage_file(root, stage_data, data_bytes)
        _append_journal(operation, "stage_data_written", "staging", [operation.data_stage_record])
        operation.phase = "stage_data_readback"
        stage_bytes = stage_data.read_bytes()
        reparsed = parse_extxyz_bytes(stage_bytes, evidence)
        validate_extxyz_semantics(reparsed, evidence)
        if stage_bytes != data_bytes or not compare_extxyz_frames(frames, reparsed):
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged extxyz read-back differs.")
        operation.phase = "stage_manifest_write"
        manifest_payload = build_manifest_v2(
            operation_id=operation_id,
            workbench_version=workbench_version,
            series_name=EXTXYZ_DATASET_KIND,
            fmt=EXTXYZ_FORMAT,
            status=status,
            columns=EXTXYZ_COLUMNS,
            sources=sources,
            assumptions=assumptions,
            warnings=warnings,
            data_relative_path=operation.data_relative_path,
            data_bytes=data_bytes,
            row_count=len(frames),
            analysis=evidence_payload,
            data_sha256=operation.data_stage_record.sha256 if operation.data_stage_record else None,
        )
        manifest_bytes = (
            json.dumps(manifest_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        ).encode("utf-8")
        if len(manifest_bytes) > manifest_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The extxyz export manifest exceeds its size limit.")
        operation.manifest_stage_record = _write_stage_file(root, stage_manifest, manifest_bytes)
        _append_journal(
            operation,
            "staged_verified",
            "staged_verified",
            [operation.data_stage_record, operation.manifest_stage_record],
        )
        operation.phase = "stage_manifest_readback"
        parsed = DatasetManifestV2.model_validate(json.loads(stage_manifest.read_text(encoding="utf-8")))
        if parsed.model_dump(mode="json", exclude_none=True) != manifest_payload or parsed.operation_id != operation_id:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "Staged manifest read-back differs.")
    except WorkbenchError as exc:
        code = exc.code
        if "readback" in operation.phase:
            code = ErrorCode.EXPORT_VERIFICATION_FAILED
        elif operation.phase == "stage_manifest_write" and exc.code not in {
            ErrorCode.EXPORT_MANIFEST_INVALID, ErrorCode.FILE_TOO_LARGE,
        }:
            code = ErrorCode.CONFIG_WRITE_FAILED
        raise _failure(
            operation,
            code,
            "The staged extxyz export could not be verified or prepared.",
            phase=operation.phase,
            state="staging",
        ) from None
    except Exception:
        code = ErrorCode.EXPORT_VERIFICATION_FAILED if "readback" in operation.phase else ErrorCode.CONFIG_WRITE_FAILED
        raise _failure(
            operation,
            code,
            "The staged extxyz export could not be verified or prepared.",
            phase=operation.phase,
            state="staging",
        ) from None

    operation.publication_state = "staged_verified"
    final_data_record: _OwnedObject | None = None
    try:
        operation.phase = "source_recheck"
        recheck_sources()
        operation.phase = "target_recheck"
        _validate_unoccupied_targets(operation)
        if operation.data_stage_record is None or not operation.data_stage_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged data identity changed.")
        operation.phase = "data_publish"
        if operation.data_stage_record.device != operation.data_path.parent.stat().st_dev:
            raise OSError("cross-volume data publication")
        try:
            _link_no_replace(stage_data, data_path)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target was claimed by another operation.") from None
        operation.data_published = True
        operation.publication_state = "data_only"
        _append_journal(operation, "data_published", "data_only", [operation.data_stage_record])
        final_data_record = _OwnedObject.capture(
            root,
            data_path,
            digest=operation.data_stage_record.sha256,
            relative_path=operation.data_relative_path,
        )
        if final_data_record.identity() != operation.data_stage_record.identity() or not final_data_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Published data identity changed.")
        operation.phase = "final_data_readback"
        final_bytes = data_path.read_bytes()
        if (
            hashlib.sha256(final_bytes).hexdigest() != operation.data_stage_record.sha256
            or len(final_bytes) != operation.data_stage_record.size_bytes
        ):
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Published data differs from staging.")

        operation.phase = "manifest_publish"
        if operation.manifest_stage_record is None or not operation.manifest_stage_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged manifest identity changed.")
        guard_parent(root, operation.manifest_relative_path, manifest_path)
        if os.path.lexists(manifest_path):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "The manifest target was claimed by another operation.")
        if operation.manifest_stage_record.device != manifest_path.parent.stat().st_dev:
            raise OSError("cross-volume manifest publication")
        try:
            _link_no_replace(stage_manifest, manifest_path)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "The manifest target was claimed by another operation.") from None
        operation.manifest_published = True
        operation.publication_state = "committed"
        _append_journal(
            operation,
            "manifest_committed",
            "committed",
            [operation.data_stage_record, operation.manifest_stage_record],
        )

        operation.phase = "final_pair_verification"
        manifest_raw = manifest_path.read_bytes()
        final_manifest = DatasetManifestV2.model_validate(json.loads(manifest_raw.decode("utf-8")))
        pair_ok, _pair = verify_v2_pair(
            root, manifest_relative, final_manifest, max_file_size_bytes=max_file_size_bytes,
        )
        final_manifest_record = _OwnedObject.capture(
            root,
            manifest_path,
            digest=_hash_bytes(manifest_raw),
            relative_path=operation.manifest_relative_path,
        )
        if (
            final_manifest.operation_id != operation_id
            or final_data_record is None
            or not final_data_record.matches()
            or not _same_identity(final_data_record, data_path)
            or not final_manifest_record.matches()
            or operation.manifest_stage_record is None
            or final_manifest_record.identity() != operation.manifest_stage_record.identity()
            or final_manifest_record.sha256 != operation.manifest_stage_record.sha256
            or not pair_ok
        ):
            operation.publication_state = "committed_unverified"
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "The committed extxyz pair could not be verified.")
        _append_journal(
            operation,
            "verified",
            "committed",
            [operation.data_stage_record, operation.manifest_stage_record],
        )
    except WorkbenchError as exc:
        code = exc.code
        if operation.phase in {"final_data_readback", "final_pair_verification"}:
            code = ErrorCode.EXPORT_VERIFICATION_FAILED
        state = "committed_unverified" if operation.manifest_published else operation.publication_state
        raise _failure(
            operation,
            code,
            "The extxyz publication did not complete verification.",
            phase=operation.phase,
            state=state,
        ) from None
    except Exception:
        code = ErrorCode.EXPORT_VERIFICATION_FAILED if operation.phase in {"final_data_readback", "final_pair_verification"} else ErrorCode.CONFIG_WRITE_FAILED
        state = "committed_unverified" if operation.manifest_published else operation.publication_state
        raise _failure(
            operation,
            code,
            "The extxyz publication did not complete verification.",
            phase=operation.phase,
            state=state,
        ) from None

    cleanup, residuals = _cleanup_staging(operation, keep_recovery=False)
    return PublicationOutcome(
        operation_id=operation_id,
        data_relative_path=operation.data_relative_path,
        manifest_relative_path=operation.manifest_relative_path,
        data_sha256=operation.data_stage_record.sha256 or "",
        manifest_sha256=operation.manifest_stage_record.sha256 or "",
        manifest=manifest_payload,
        row_count=len(frames),
        cleanup_outcome=cleanup,
        residuals=residuals,
    )


__all__ = [
    "DatasetManifestV2",
    "PublicationOutcome",
    "SERIES_COLUMNS",
    "SourceRecord",
    "ValidationOutcome",
    "normalize_series",
    "parse_data_bytes",
    "publish_dataset",
    "publish_extxyz",
    "validate_manifest_file",
    "validate_rows",
    "validate_source_records",
]
