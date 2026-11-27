from __future__ import annotations

import pytest
from pydantic import ValidationError

from dft_workbench.core.models import DatasetManifest, SourceFile, Status
from dft_workbench.core.provenance import build_manifest


def test_source_file_requires_sha256() -> None:
    with pytest.raises(ValidationError):
        SourceFile(relative_path="OUTCAR", role="OUTCAR", size_bytes=1, sha256="bad")


def test_manifest_round_trip() -> None:
    source = SourceFile(relative_path="OUTCAR", role="OUTCAR", size_bytes=1, sha256="a" * 64)
    manifest = build_manifest(
        workbench_version="0.1.0",
        plugin_name="vasp",
        plugin_version="0.1.0",
        parser_name="fixture",
        parser_version="0",
        dataset_kind="test",
        status=Status.OK,
        source_files=[source],
    )
    assert isinstance(manifest, DatasetManifest)
    dumped = manifest.model_dump(mode="json")
    assert dumped["source_files"][0]["relative_path"] == "OUTCAR"
    assert dumped["status"] == "ok"
