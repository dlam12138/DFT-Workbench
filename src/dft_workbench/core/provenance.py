"""Source-file hashing and dataset manifest construction."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from .models import DatasetManifest, OutputFile, SourceFile, Status
from .security import sha256_file


def source_file(root: Path, path: Path, role: str) -> SourceFile:
    root = root.resolve()
    resolved = path.resolve()
    relative = resolved.relative_to(root).as_posix()
    stat = resolved.stat()
    return SourceFile(
        relative_path=relative,
        role=role,
        size_bytes=stat.st_size,
        sha256=sha256_file(resolved),
    )


def output_file(output_root: Path, path: Path) -> OutputFile:
    output_root = output_root.resolve()
    resolved = path.resolve()
    relative = resolved.relative_to(output_root).as_posix()
    stat = resolved.stat()
    return OutputFile(relative_path=relative, size_bytes=stat.st_size, sha256=sha256_file(resolved))


def build_manifest(
    *,
    workbench_version: str,
    plugin_name: str,
    plugin_version: str,
    parser_name: str,
    parser_version: str,
    dataset_kind: str,
    status: Status,
    source_files: Iterable[SourceFile] = (),
    columns=(),
    assumptions=(),
    warnings=(),
    output_files=(),
) -> DatasetManifest:
    return DatasetManifest(
        workbench_version=workbench_version,
        created_at=datetime.now(UTC),
        plugin_name=plugin_name,
        plugin_version=plugin_version,
        parser_name=parser_name,
        parser_version=parser_version,
        dataset_kind=dataset_kind,
        status=status,
        source_files=list(source_files),
        columns=list(columns),
        assumptions=list(assumptions),
        warnings=list(warnings),
        output_files=list(output_files),
    )
