"""Use a single workspace-guarded PWSCF output, verifying every byte."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.security import safe_relative_path

_MAX_BYTES = 64 * 1024 * 1024
_MAX_LINES = 2_000_000
_MAX_LINE = 16 * 1024


def invalid(reason: str, message: str) -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, message, details={"reason": reason})


def _changed() -> WorkbenchError:
    return invalid("source_changed", "The PWSCF output changed while being read. Retry with a stable archive.")


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    if not stat.S_ISREG(info.st_mode):
        raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Expected one regular PWSCF output file.")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


class Output:
    def __init__(self, file: BinaryIO, size: int):
        self._file = file
        self._size = size
        self._digest = hashlib.sha256()
        self.byte_count = 0
        self.line_number = 0

    def line(self) -> str | None:
        raw = self._file.readline(_MAX_LINE + 1)
        if not raw:
            return None
        self.line_number += 1
        self.byte_count += len(raw)
        if self.byte_count > self._size:
            raise _changed()
        if self.line_number > _MAX_LINES or len(raw) > _MAX_LINE:
            raise invalid("record_limit", "PWSCF output exceeds the line count or line size limit.")
        if b"\0" in raw:
            raise invalid("binary_output", "A plain text PWSCF output is required.")
        self._digest.update(raw)
        if self.line_number == 1:
            raw = raw.removeprefix(b"\xef\xbb\xbf")
        # Non-ASCII bytes in paths and titles must not cause a decode failure
        # or turn into valid characters of a number or marker.
        return raw.decode("ascii", errors="replace").strip()

    def required(self) -> str:
        line = self.line()
        if line is None:
            raise invalid("truncated_block", "PWSCF output ends inside a force or stress block.")
        return line

    def digest(self) -> str:
        if self.byte_count != self._size:
            raise _changed()
        return self._digest.hexdigest()


def _path(context: PluginContext, params: dict) -> tuple[Path, str]:
    registry = context.workspaces
    workspace = params["workspace_id"]
    folder = safe_relative_path(params["calculation_path"], allow_root=True)
    requested = (folder / params["source"]).as_posix()
    path = registry.resolve(workspace, requested, must_be_file=True)
    if path.name.casefold() != params["source"].casefold():
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Resolved file must retain the selected PWSCF output name.")
    return path, path.relative_to(registry.get(workspace).root).as_posix()


def read_output[T](context: PluginContext, params: dict, parse: Callable[[Output], T]) -> tuple[T, dict]:
    path, relative = _path(context, params)
    try:
        before = _identity(path.stat())
        if before[2] > min(_MAX_BYTES, context.config.security.max_file_size_bytes):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "PWSCF output exceeds the permitted size.")
        cache = context.temporary_storage
        selection = (params["workspace_id"], relative, params.get("target_pressure_kbar"))
        cached = cache.get("pwscf")
        if cached and cached["selection"] == selection:
            if before != cached["stat"]:
                raise _changed()
            return cached["run"], cached["identity"]
        with path.open("rb") as stream:
            if _identity(os.fstat(stream.fileno())) != before:
                raise _changed()
            reader = Output(stream, before[2])
            parsed = parse(reader)
            digest = reader.digest()
            if _identity(os.fstat(stream.fileno())) != before:
                raise _changed()
        if _identity(path.stat()) != before or (path, relative) != _path(context, params):
            raise _changed()
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read the PWSCF output.") from None
    identity = {"role": "pwscf_stdout", "relative_path": relative, "size_bytes": before[2], "sha256": digest}
    cache["pwscf"] = {"selection": selection, "stat": before, "run": parsed, "identity": identity}
    return parsed, identity
