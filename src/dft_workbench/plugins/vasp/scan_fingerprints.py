"""Opt-in exact byte comparison of the observed P0 files in a workspace scan."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError

P0_FILES = ("OUTCAR", "OSZICAR", "vasprun.xml", "INCAR", "KPOINTS", "POSCAR", "CONTCAR")
_OUTPUTS = ("OUTCAR", "OSZICAR", "vasprun.xml")
_NAMES = frozenset(name.casefold() for name in P0_FILES)
MAX_SCAN_BYTES = 512 * 1024 * 1024
BLOCK_BYTES = 1024 * 1024
SCHEME = "p0_sha256_v1"
type Identity = tuple[int, int, int, int]
type Snapshot = dict[str, tuple[Path, Identity]]


class _Skipped(Exception):
    """Only fixed reason codes may leave the scanner."""


@dataclass
class _Budget:
    remaining: int


def _identity(info: os.stat_result) -> Identity:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    ):
        raise _Skipped("unsafe_entry")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _snapshot(context: PluginContext, root: Path, workspace: str, record: dict) -> Snapshot:
    relative = record["calculation_path"]
    directory = context.workspaces.resolve(workspace, relative, must_be_dir=True, allow_root=True)
    if directory != root / relative:
        raise _Skipped("source_changed")
    with os.scandir(directory) as entries:
        observed = {entry.name for entry in entries if entry.name.casefold() in _NAMES}
    if observed != set(record["files_present"]):
        raise _Skipped("unexpected_entry")
    snapshot = {}
    for name in sorted(observed):
        # Never follow an alias of a P0 name, even when ordinary workspace
        # operations allow internal links. The byte scope is seven fixed names.
        path = directory / name
        before = _identity(path.lstat())
        guarded = context.workspaces.resolve(workspace, path.relative_to(root).as_posix(), must_be_file=True)
        if guarded != path or before[2] != record["file_sizes_bytes"][name]:
            raise _Skipped("source_changed")
        snapshot[name] = (guarded, before)
    return snapshot


def _hash_file(path: Path, expected: Identity, budget: _Budget) -> str:
    size = expected[2]
    digest = hashlib.sha256()
    with path.open("rb", buffering=0) as stream:
        if _identity(os.fstat(stream.fileno())) != expected:
            raise _Skipped("source_changed")
        remaining = size
        while remaining:
            block = stream.read(min(remaining, BLOCK_BYTES))
            if not block:
                raise _Skipped("source_changed")
            remaining -= len(block)
            budget.remaining -= len(block)
            digest.update(block)
        if _identity(os.fstat(stream.fileno())) != expected:
            raise _Skipped("source_changed")
    return digest.hexdigest()


def _hash_snapshot(snapshot: Snapshot, budget: _Budget) -> str:
    size = sum(identity[2] for _, identity in snapshot.values())
    if size > budget.remaining:
        raise _Skipped("budget_exceeded")
    table = [[name, identity[2], _hash_file(path, identity, budget)] for name, (path, identity) in snapshot.items()]
    encoded = json.dumps([SCHEME, table], separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def _reason(exc: Exception) -> str:
    if isinstance(exc, _Skipped):
        return exc.args[0]
    if isinstance(exc, WorkbenchError):
        if exc.code == ErrorCode.FILE_TOO_LARGE:
            return "size_limit"
        if exc.code in {ErrorCode.PATH_SYMLINK_DENIED, ErrorCode.PATH_OUTSIDE_WORKSPACE}:
            return "unsafe_entry"
    return "unreadable"


def fingerprint_scan(context: PluginContext, root: Path, workspace: str, records: list[dict]) -> dict:
    """Hash whole file sets in stable path order, then recheck before grouping."""
    budget = _Budget(MAX_SCAN_BYTES)
    pending = []
    for record in records:
        sizes = record["file_sizes_bytes"]
        result = {"status": "no_run_output", "sha256": None}
        record["p0_fingerprint"] = result
        if not any(sizes.get(name) for name in _OUTPUTS):
            if any(size is None for size in sizes.values()):
                result["status"] = "unreadable"
            continue
        try:
            snapshot = _snapshot(context, root, workspace, record)
            digest = _hash_snapshot(snapshot, budget)
        except (_Skipped, WorkbenchError, OSError) as exc:
            result["status"] = _reason(exc)
        else:
            pending.append((record, snapshot, digest))

    groups: dict[str, list[str]] = {}
    hashed = 0
    for record, snapshot, digest in pending:
        try:
            stable = snapshot == _snapshot(context, root, workspace, record)
        except (_Skipped, WorkbenchError, OSError):
            stable = False
        if not stable:
            record["p0_fingerprint"]["status"] = "source_changed"
            continue
        record["p0_fingerprint"] = {"status": "hashed", "sha256": digest}
        groups.setdefault(digest, []).append(record["calculation_path"])
        hashed += 1

    return {
        "scheme": SCHEME,
        "hashed": hashed,
        "skipped": len(records) - hashed,
        "bytes_read": MAX_SCAN_BYTES - budget.remaining,
        "byte_limit": MAX_SCAN_BYTES,
        "identical_p0_groups": [
            {"sha256": digest, "calculation_paths": paths} for digest, paths in groups.items() if len(paths) > 1
        ],
        "scope": "Only the listed P0 files were compared. Matching bytes do not establish physical equivalence.",
    }
