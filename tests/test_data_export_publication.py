from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.models import OutputFile, Status
from dft_workbench.core.provenance import build_manifest
from dft_workbench.core.security import sha256_file
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.plugins.data_export import manifest as export_manifest
from dft_workbench.plugins.data_export import publication
from dft_workbench.plugins.data_export.publication import (
    SERIES_COLUMNS,
    DatasetManifestV2,
    SourceRecord,
    normalize_series,
    parse_data_bytes,
    publish_dataset,
    validate_manifest_file,
    validate_rows,
    validate_source_records,
)
from dft_workbench.plugins.data_export.services import DataExportService

ROOT = Path(__file__).resolve().parents[1]
CHILD = Path(__file__).with_name("data_export_publication_child.py")
EVIDENCE_SCOPE = os.environ.get("F03_EVIDENCE_SCOPE")


def _assert_evidence_path(path: Path) -> None:
    if EVIDENCE_SCOPE is None:
        return
    scope = Path(EVIDENCE_SCOPE).resolve()
    resolved = path.resolve()
    assert resolved == scope or scope in resolved.parents, "F03 test write path escapes its evidence scope"


@pytest.fixture(autouse=True)
def _test_temp_is_scoped(tmp_path: Path) -> None:
    _assert_evidence_path(tmp_path)
POSCAR = """Si
1.0
5.43 0 0
0 5.43 0
0 0 5.43
Si
2
Direct
0 0 0
0.25 0.25 0.25
"""
INCAR = "ENCUT = 400\nNSW = 0\nISMEAR = 0\nSIGMA = 0.05\n"
KPOINTS = "Automatic mesh\n0\nGamma\n1 1 1\n0 0 0\n"
OSZICAR = """DAV:   1    -10.000000
DAV:   2    -10.100000
   1 F= -.101000E+02 E0= -.100800E+02 d E =-.100000E-03
"""
OUTCAR = """ vasp.6.5.0
 NIONS = 2
 POSITION                                       TOTAL-FORCE (eV/Angst)
 -----------------------------------------------------------------------------------
      0.00000      0.00000      0.00000         0.030000      0.040000      0.000000
      1.35750      1.35750      1.35750         0.000000      0.000000      0.120000
 -----------------------------------------------------------------------------------
"""


def make_calc(root: Path) -> Path:
    calc = root / "calc-001"
    calc.mkdir(parents=True)
    for name, content in {
        "POSCAR": POSCAR,
        "CONTCAR": POSCAR,
        "INCAR": INCAR,
        "KPOINTS": KPOINTS,
        "OSZICAR": OSZICAR,
        "OUTCAR": OUTCAR,
    }.items():
        (calc / name).write_text(content, encoding="utf-8")
    return calc


def make_workbench(config: Config, workspace_root: Path) -> Workbench:
    _assert_evidence_path(config.home)
    _assert_evidence_path(config.config_path)
    _assert_evidence_path(config.security.output_root)
    _assert_evidence_path(workspace_root)
    WorkspaceRegistry(config).add(name="synthetic", path=workspace_root, workspace_id="project")
    return Workbench(config=config)


def synthetic_sources() -> list[SourceRecord]:
    return [SourceRecord("calc/OSZICAR", "OSZICAR", 11, "a" * 64)]


def publish_direct(output_root: Path, series: str, fmt: str, name: str = "direct") -> publication.PublicationOutcome:
    rows = {
        "ionic_energy": [
            {"ionic_step": 0, "free_energy_TOTEN_eV": -10.1},
            {"ionic_step": 1, "free_energy_TOTEN_eV": None},
        ],
        "scf_energy": [
            {"ionic_step": 1, "scf_step": 1, "energy_eV": -10.1},
            {"ionic_step": 1, "scf_step": 2, "energy_eV": -10.08},
        ],
        "force_summary": [
            {
                "block": 1,
                "max_force_eV_per_A": 0.12,
                "rms_force_eV_per_A": math.sqrt((0.05**2 + 0.12**2) / 2),
                "atom_count": 2,
            }
        ],
    }[series]
    return publish_dataset(
        output_root=output_root,
        data_relative_path=f"{name}/{series}.{fmt}",
        fmt=fmt,
        series_name=series,
        rows=rows,
        columns=SERIES_COLUMNS[series],
        status=Status.PARTIAL,
        sources=synthetic_sources(),
        assumptions=["synthetic assumption"],
        warnings=["synthetic warning"],
        workbench_version="0.1.0",
        recheck_sources=lambda: None,
    )


def _error_code(result) -> str:
    assert result.errors
    return result.errors[0].code


def _save_raw(
    directory: Path,
    name: str,
    argv: list[str],
    stdout: bytes,
    stderr: bytes,
    exit_code: int,
    *,
    pid: int | None = None,
    started_time_ns: int | None = None,
    env: dict[str, str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    _save_raw_process(
        directory, name, argv, stdout, stderr, exit_code,
        pid=pid, started_time_ns=started_time_ns, env=env, metadata=metadata,
    )


def _environment_record(env: dict[str, str] | None) -> dict[str, Any] | None:
    if env is None:
        return None
    visible = {
        "DFTW_HOME", "DFTW_CONFIG", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
        "TEMP", "TMP", "TMPDIR", "MPLCONFIGDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
        "PYTHONPATH", "PYTHONDONTWRITEBYTECODE", "SYSTEMROOT", "WINDIR", "COMSPEC",
        "F03_EVIDENCE_SCOPE",
    }
    removed_names = []
    for key in os.environ:
        upper = key.upper()
        if upper.startswith(("DFTW_", "VASP_", "PMG_")) or upper in {
            "PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP", "PYTEST_ADDOPTS",
            "MPLBACKEND", "MPLCONFIGDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
        }:
            if key not in env:
                removed_names.append(key)
    path_value = env.get("PATH", "")
    return {
        "selected_values": {key: env[key] for key in sorted(visible) if key in env},
        "preserved_path": {
            "sha256": hashlib.sha256(path_value.encode("utf-8", "surrogatepass")).hexdigest(),
            "component_count": len(path_value.split(os.pathsep)) if path_value else 0,
            "raw_value_recorded": False,
        },
        "removed_inherited_names": sorted(removed_names),
        "policy": "Record only scoped paths, Python source path, and Windows process essentials; omit all other inherited values and credentials.",
    }


def _save_raw_process(
    directory: Path,
    name: str,
    argv: list[str] | str,
    stdout: bytes,
    stderr: bytes,
    exit_code: int,
    *,
    pid: int | None = None,
    started_time_ns: int | None = None,
    env: dict[str, str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.stdout.bin").write_bytes(stdout)
    (directory / f"{name}.stderr.bin").write_bytes(stderr)
    record = {
        "name": name,
        "argv": argv,
        "cwd": str(ROOT),
        "pid": pid,
        "started_time_ns": started_time_ns,
        "exit_code": exit_code,
        "environment": _environment_record(env),
        "stdout": {"bytes": len(stdout), "sha256": hashlib.sha256(stdout).hexdigest()},
        "stderr": {"bytes": len(stderr), "sha256": hashlib.sha256(stderr).hexdigest()},
        "metadata": metadata or {},
    }
    (directory / f"{name}.command.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def _child_env(home: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in list(env):
        if key.upper().startswith(("DFTW_", "VASP_", "PMG_")) or key.upper() in {
            "PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONSTARTUP",
        }:
            env.pop(key, None)
    env.update({
        "DFTW_HOME": str(home),
        "DFTW_CONFIG": str(home / "config.toml"),
        "HOME": str(home),
        "USERPROFILE": str(home),
        "APPDATA": str(home / "AppData/Roaming"),
        "LOCALAPPDATA": str(home / "AppData/Local"),
        "TEMP": str(home / "temp"),
        "TMP": str(home / "temp"),
        "TMPDIR": str(home / "temp"),
        "MPLCONFIGDIR": str(home / "cache/matplotlib"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "PYTHONPATH": str(ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    for child in (
        home / "temp", home / "AppData/Roaming", home / "AppData/Local",
        home / "cache/matplotlib", home / ".config",
    ):
        child.mkdir(parents=True, exist_ok=True)
    return env


def _start_child(home: Path, output_path: str, barrier: Path, mode: str, role: str, stop_after: int = 0):
    _assert_evidence_path(home)
    _assert_evidence_path(barrier)
    env = _child_env(home)
    argv = [
        sys.executable, "-B", str(CHILD),
        "--mode", mode,
        "--home", str(home),
        "--output-path", output_path,
        "--barrier-dir", str(barrier),
        "--role", role,
    ]
    if stop_after:
        argv.extend(["--stop-after-link", str(stop_after)])
    started_time_ns = time.time_ns()
    process = subprocess.Popen(
        argv,
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return argv, process, env, started_time_ns


def _wait_for(path: Path, timeout: float = 20) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


def test_six_series_format_pairs_preserve_null_warnings_and_fixed_oracle(tmp_path: Path) -> None:
    expected_rms = math.sqrt((0.05**2 + 0.12**2) / 2)
    assert expected_rms == pytest.approx(0.09192388155425117)
    outcomes = []
    for series in SERIES_COLUMNS:
        for fmt in ("csv", "json"):
            outcome = publish_direct(tmp_path / "output", series, fmt, name=f"{series}-{fmt}")
            outcomes.append((series, fmt, outcome))
            manifest_path = tmp_path / "output" / outcome.manifest_relative_path
            data_path = tmp_path / "output" / outcome.data_relative_path
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            assert manifest["schema_version"] == "2.0"
            assert manifest["publication_state"] == "committed"
            assert manifest["publication_protocol"] == "manifest-last-no-replace-v1"
            assert manifest["status"] == "partial"
            assert manifest["warnings"] == ["synthetic warning"]
            assert "verified" not in manifest
            rows = parse_data_bytes(data_path.read_bytes(), fmt, series, SERIES_COLUMNS[series])
            assert len(rows) == outcome.row_count
            if series == "ionic_energy":
                assert rows[0] == {"ionic_step": 0, "free_energy_TOTEN_eV": -10.1}
                assert rows[1]["free_energy_TOTEN_eV"] is None
                if fmt == "csv":
                    raw = data_path.read_text(encoding="utf-8")
                    assert raw.endswith("1,\r\n") or raw.endswith("1,\n")
                else:
                    assert json.loads(data_path.read_text(encoding="utf-8"))["rows"][1]["free_energy_TOTEN_eV"] is None
            if series == "force_summary":
                assert rows[0]["max_force_eV_per_A"] == pytest.approx(0.12)
                assert rows[0]["rms_force_eV_per_A"] == pytest.approx(expected_rms)
            check = validate_manifest_file(tmp_path / "output", outcome.manifest_relative_path)
            assert check.status == Status.OK
            assert check.data["verified"] is True
            assert check.data["publication_state"] == "committed"
    assert len(outcomes) == 6


def test_runtime_parser_keeps_free_energy_distinct_from_e0_and_force_oracle(config: Config, tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    make_calc(source_root)
    workbench = make_workbench(config, source_root)
    ionic = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="json",
        output_path="oracle/ionic.json",
    )
    assert ionic.status == Status.OK, ionic.to_jsonable()
    payload = json.loads((config.security.output_root / ionic.data["output_path"]).read_text(encoding="utf-8"))
    assert payload["rows"] == [{"ionic_step": 1, "free_energy_TOTEN_eV": -10.1}]
    assert all(column["name"] != "E0_eV" for column in payload["columns"])
    force = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="force_summary",
        format="json",
        output_path="oracle/force.json",
    )
    assert force.status in {Status.OK, Status.PARTIAL}, force.to_jsonable()
    force_payload = json.loads((config.security.output_root / force.data["output_path"]).read_text(encoding="utf-8"))
    assert force_payload["rows"][0]["max_force_eV_per_A"] == pytest.approx(0.12)
    assert force_payload["rows"][0]["rms_force_eV_per_A"] == pytest.approx(
        math.sqrt((0.05**2 + 0.12**2) / 2)
    )


def test_v1_oversized_target_fails_before_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = tmp_path / "legacy.csv"
    data.write_bytes(b"x" * (1024 * 1024 + 1))
    manifest = build_manifest(
        workbench_version="0.1.0", plugin_name="data_export", plugin_version="0.1.0", parser_name="vasp",
        parser_version="0.1.0", dataset_kind="vasp.ionic_energy", status=Status.OK,
        columns=SERIES_COLUMNS["ionic_energy"], source_files=[],
        output_files=[OutputFile(relative_path=data.name, size_bytes=data.stat().st_size, sha256=sha256_file(data))],
    )
    manifest_path = tmp_path / "legacy.csv.manifest.json"
    manifest_path.write_text(manifest.model_dump_json(), encoding="utf-8")
    original_open = Path.open

    def guarded_open(path: Path, *args, **kwargs):
        assert path != data, "oversized legacy data was opened"
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)
    result = validate_manifest_file(tmp_path, manifest_path.name, max_file_size_bytes=1024 * 1024)
    assert result.status == Status.PARTIAL
    assert result.data["publication_state"] == "legacy_untracked"
    assert result.data["verified"] is False
    assert result.data["output_checks"] == [{"relative_path": data.name, "reason": "file_too_large", "ok": False}]


def test_v1_missing_version_is_legacy_and_unknown_versions_are_rejected(tmp_path: Path) -> None:
    output_root = tmp_path / "legacy-output"
    output_root.mkdir()
    data_relative = "legacy/ionic.csv"
    data_path = output_root / data_relative
    data_path.parent.mkdir()
    data_bytes = b"ionic_step,free_energy_TOTEN_eV\r\n0,-10.1\r\n"
    data_path.write_bytes(data_bytes)
    extra_relative = "legacy-extra/other.suffix"
    extra_path = output_root / extra_relative
    extra_path.parent.mkdir()
    extra_bytes = b"legacy extra output"
    extra_path.write_bytes(extra_bytes)
    manifest = build_manifest(
        workbench_version="0.1.0",
        plugin_name="data_export",
        plugin_version="0.1.0",
        parser_name="vasp",
        parser_version="0.1.0",
        dataset_kind="vasp.ionic_energy",
        status=Status.OK,
        columns=SERIES_COLUMNS["ionic_energy"],
        source_files=[],
        output_files=[
            OutputFile(relative_path=data_relative, size_bytes=len(data_bytes), sha256=hashlib.sha256(data_bytes).hexdigest()),
            OutputFile(relative_path=extra_relative, size_bytes=len(extra_bytes), sha256=hashlib.sha256(extra_bytes).hexdigest()),
        ],
    )
    raw = manifest.model_dump(mode="json")
    raw.pop("schema_version")
    manifest_path = output_root / "legacy/ionic.csv.manifest.json"
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")
    raw["schema_version"] = "1.0"
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")
    exact_v1 = validate_manifest_file(output_root, "legacy/ionic.csv.manifest.json")
    assert exact_v1.status == Status.OK
    assert exact_v1.data["publication_state"] == "legacy_untracked"
    assert len(exact_v1.data["output_checks"]) == 2
    assert all(item["ok"] for item in exact_v1.data["output_checks"])
    raw.pop("schema_version")
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")
    result = validate_manifest_file(output_root, "legacy/ionic.csv.manifest.json")
    assert result.status == Status.OK
    assert result.data["publication_state"] == "legacy_untracked"
    assert result.data["verified"] is True

    raw["schema_version"] = "9.0"
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(WorkbenchError) as error:
        validate_manifest_file(output_root, "legacy/ionic.csv.manifest.json")
    assert error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID


def test_oversized_electronic_manifest_is_rejected_before_json_parse_and_legacy_v2_survives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "bounded-manifests"
    output_root.mkdir()
    legacy = publish_direct(output_root, "ionic_energy", "json", "legacy-large")
    legacy_manifest_path = output_root / legacy.manifest_relative_path
    legacy_manifest = json.loads(legacy_manifest_path.read_text(encoding="utf-8"))
    large_warnings = ["legacy-compatible " * 12_000]
    legacy_manifest["warnings"] = large_warnings
    reordered_legacy = {"warnings": legacy_manifest.pop("warnings"), **legacy_manifest}
    legacy_manifest_path.write_text(json.dumps(reordered_legacy, separators=(",", ":")), encoding="utf-8")
    assert legacy_manifest_path.stat().st_size > 192 * 1024
    legacy_result = validate_manifest_file(
        output_root, legacy.manifest_relative_path, max_file_size_bytes=4 * 1024 * 1024,
    )
    assert legacy_result.data["dataset_kind"] == "vasp.ionic_energy"
    assert legacy_result.data["verified"] is True

    electronic_path = output_root / "oversized-electronic-reordered.manifest.json"
    reordered_electronic = {
        "warnings": ["x" * (205 * 1024)],
        "schema_version": "2.0",
        "dataset_kind": "electronic_structure.dos",
    }
    electronic_path.write_text(json.dumps(reordered_electronic, separators=(",", ":")), encoding="utf-8")
    assert electronic_path.stat().st_size > 192 * 1024

    def fail_if_parsed(*_args, **_kwargs):
        raise AssertionError("oversized electronic manifest reached json.loads")

    with monkeypatch.context() as scoped:
        scoped.setattr(export_manifest.json, "loads", fail_if_parsed)
        with pytest.raises(WorkbenchError) as caught:
            validate_manifest_file(
                output_root, electronic_path.name, max_file_size_bytes=4 * 1024 * 1024,
            )
    assert caught.value.code == ErrorCode.FILE_TOO_LARGE

    duplicate_path = output_root / "oversized-duplicate-kind.manifest.json"
    duplicate_path.write_bytes(
        b'{"schema_version":"2.0","dataset_kind":"vasp.ionic_energy","padding":"'
        + b"x" * (205 * 1024)
        + b'","dataset_kind":"electronic_structure.dos"}'
    )
    assert duplicate_path.stat().st_size > 192 * 1024
    with pytest.raises(WorkbenchError) as duplicate_error:
        validate_manifest_file(output_root, duplicate_path.name, max_file_size_bytes=4 * 1024 * 1024)
    assert duplicate_error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID


def test_large_legacy_v1_manifest_with_warnings_first_remains_compatible(tmp_path: Path) -> None:
    output_root = tmp_path / "large-v1"
    output_root.mkdir()
    outcome = publish_direct(output_root, "ionic_energy", "json", "legacy-v1")
    v2 = json.loads((output_root / outcome.manifest_relative_path).read_text(encoding="utf-8"))
    output = v2["output_files"][0]
    legacy = build_manifest(
        workbench_version="0.1.0",
        plugin_name="data_export",
        plugin_version="0.1.0",
        parser_name="vasp",
        parser_version="0.1.0",
        dataset_kind="vasp.ionic_energy",
        status=Status.OK,
        columns=SERIES_COLUMNS["ionic_energy"],
        source_files=[],
        output_files=[OutputFile(**output)],
    ).model_dump(mode="json")
    legacy.pop("schema_version", None)
    warnings = ["legacy-v1-compatible " * 12_000]
    legacy["warnings"] = warnings
    legacy = {"warnings": legacy.pop("warnings"), **legacy}
    path = output_root / outcome.manifest_relative_path
    path.write_text(json.dumps(legacy, separators=(",", ":")), encoding="utf-8")
    assert path.stat().st_size > 192 * 1024
    result = validate_manifest_file(output_root, outcome.manifest_relative_path, max_file_size_bytes=4 * 1024 * 1024)
    assert result.status == Status.OK
    assert result.data["dataset_kind"] == "vasp.ionic_energy"
    assert result.data["verified"] is True


def test_manifest_validation_uses_one_snapshot_when_path_is_replaced_during_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "snapshot-replacement"
    outcome = publish_direct(output_root, "ionic_energy", "json", "snapshot")
    manifest_path = output_root / outcome.manifest_relative_path
    legacy = json.loads(manifest_path.read_text(encoding="utf-8"))
    legacy["warnings"] = ["legacy-compatible " * 12_000]
    manifest_path.write_text(json.dumps(legacy, separators=(",", ":")), encoding="utf-8")
    assert manifest_path.stat().st_size > 192 * 1024

    electronic_bytes = json.dumps(
        {"schema_version": "2.0", "dataset_kind": "electronic_structure.dos", "warnings": ["x" * (205 * 1024)]},
        separators=(",", ":"),
    ).encode("utf-8")
    assert len(electronic_bytes) > 192 * 1024
    original_scan = export_manifest._ManifestJSONScanner.manifest_kind

    def replace_path_after_scan(scanner: export_manifest._ManifestJSONScanner) -> str | None:
        dataset_kind = original_scan(scanner)
        manifest_path.write_bytes(electronic_bytes)
        return dataset_kind

    original_open = Path.open
    read_open_count = 0

    def track_manifest_reads(self: Path, mode: str = "r", *args: Any, **kwargs: Any):
        nonlocal read_open_count
        if self == manifest_path and mode.startswith("r"):
            read_open_count += 1
        return original_open(self, mode, *args, **kwargs)

    monkeypatch.setattr(export_manifest._ManifestJSONScanner, "manifest_kind", replace_path_after_scan)
    monkeypatch.setattr(Path, "open", track_manifest_reads)
    with pytest.raises(WorkbenchError) as error:
        validate_manifest_file(output_root, outcome.manifest_relative_path, max_file_size_bytes=4 * 1024 * 1024)

    assert error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID
    assert read_open_count == 1
    assert manifest_path.stat().st_size == len(electronic_bytes)


def test_manifest_bounded_read_stops_when_file_grows_past_global_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    output_root = tmp_path / "growing-manifest"
    output_root.mkdir()
    manifest_path = output_root / "growing.json"
    manifest_path.write_bytes(b"{}")
    original_open = Path.open

    class AppendDuringRead:
        def __init__(self, handle) -> None:
            self.handle = handle
            self.appended = False

        def __enter__(self):
            return self

        def __exit__(self, *_args) -> None:
            self.handle.close()

        def fileno(self) -> int:
            return self.handle.fileno()

        def read(self, size: int = -1) -> bytes:
            chunk = self.handle.read(size)
            if not self.appended:
                self.appended = True
                with original_open(manifest_path, "ab") as writer:
                    writer.write(b"x" * 64)
            return chunk

    def grow_manifest_after_open(self: Path, mode: str = "r", *args: Any, **kwargs: Any):
        handle = original_open(self, mode, *args, **kwargs)
        if self == manifest_path and mode == "rb":
            return AppendDuringRead(handle)
        return handle

    monkeypatch.setattr(Path, "open", grow_manifest_after_open)
    with pytest.raises(WorkbenchError) as error:
        validate_manifest_file(output_root, manifest_path.name, max_file_size_bytes=32)

    assert error.value.code == ErrorCode.FILE_TOO_LARGE
    assert manifest_path.stat().st_size > 32


def test_v2_format_is_manifest_bound_not_inferred_from_custom_filename(tmp_path: Path) -> None:
    root = tmp_path / "custom-name"
    outcome = publish_dataset(
        output_root=root,
        data_relative_path="chosen/series.snapshot",
        fmt="csv",
        series_name="ionic_energy",
        rows=[{"ionic_step": 0, "free_energy_TOTEN_eV": -10.1}],
        columns=SERIES_COLUMNS["ionic_energy"],
        status=Status.OK,
        sources=synthetic_sources(),
        assumptions=[],
        warnings=[],
        workbench_version="0.1.0",
        recheck_sources=lambda: None,
    )
    manifest = json.loads((root / outcome.manifest_relative_path).read_text(encoding="utf-8"))
    assert manifest["format"] == "csv"
    assert outcome.data_relative_path == "chosen/series.snapshot"
    validated = validate_manifest_file(root, outcome.manifest_relative_path)
    assert validated.status == Status.OK and validated.data["verified"] is True


def test_v2_validation_uses_guarded_relative_path_for_both_separators(
    config: Config, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    workbench = make_workbench(config, workspace)
    output_root = config.security.output_root
    exported = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="json",
        output_path=r"nested\series.json",
    )
    assert exported.status == Status.OK, exported.to_jsonable()
    posix_manifest = exported.data["manifest_path"]
    windows_manifest = posix_manifest.replace("/", "\\")
    assert posix_manifest == "nested/series.json.manifest.json"
    assert windows_manifest == r"nested\series.json.manifest.json"
    data_relative = exported.data["output_path"]
    assert data_relative == "nested/series.json"
    data_path = output_root / data_relative
    manifest_path = output_root / posix_manifest
    before = (sha256_file(data_path), sha256_file(manifest_path))

    for spelling in (posix_manifest, windows_manifest):
        result = workbench.call("data_export.validate", manifest_path=spelling)
        assert result.status == Status.OK, result.to_jsonable()
        assert result.data["verified"] is True
        assert result.data["manifest_path"] == spelling
        assert result.data["output_checks"][0]["relative_path"] == data_relative
    assert (sha256_file(data_path), sha256_file(manifest_path)) == before

    legacy_relative = "nested/legacy.json"
    legacy_bytes = data_path.read_bytes()
    (output_root / legacy_relative).write_bytes(legacy_bytes)
    legacy = build_manifest(
        workbench_version="0.1.0",
        plugin_name="data_export",
        plugin_version="0.1.0",
        parser_name="vasp",
        parser_version="0.1.0",
        dataset_kind="vasp.ionic_energy",
        status=Status.OK,
        columns=SERIES_COLUMNS["ionic_energy"],
        source_files=[],
        output_files=[
            OutputFile(
                relative_path=legacy_relative,
                size_bytes=len(legacy_bytes),
                sha256=hashlib.sha256(legacy_bytes).hexdigest(),
            )
        ],
    )
    (output_root / "nested/legacy.json.manifest.json").write_text(
        json.dumps(legacy.model_dump(mode="json")), encoding="utf-8"
    )
    for spelling in ("nested/legacy.json.manifest.json", r"nested\legacy.json.manifest.json"):
        result = workbench.call("data_export.validate", manifest_path=spelling)
        assert result.status == Status.OK, result.to_jsonable()
        assert result.data["verified"] is True
        assert result.data["publication_state"] == "legacy_untracked"

    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    (output_root / "nested/other.json.manifest.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    for spelling in ("nested/other.json.manifest.json", r"nested\other.json.manifest.json"):
        result = workbench.call("data_export.validate", manifest_path=spelling)
        assert result.status == Status.INVALID
        assert result.errors[0].code == ErrorCode.EXPORT_MANIFEST_INVALID

    (output_root / "nested/notes.json").write_text(json.dumps(payload), encoding="utf-8")
    result = workbench.call("data_export.validate", manifest_path=r"nested\notes.json")
    assert result.status == Status.INVALID
    assert result.errors[0].code == ErrorCode.EXPORT_MANIFEST_INVALID

    for escaped in ("../outside.manifest.json", str(manifest_path)):
        result = workbench.call("data_export.validate", manifest_path=escaped)
        assert result.status == Status.INVALID
        assert result.errors[0].code == ErrorCode.PATH_INVALID

    data_path.write_bytes(legacy_bytes + b" ")
    tampered = workbench.call("data_export.validate", manifest_path=windows_manifest)
    assert tampered.status == Status.PARTIAL
    assert tampered.data["verified"] is False
    data_path.write_bytes(legacy_bytes)
    restored = workbench.call("data_export.validate", manifest_path=windows_manifest)
    assert restored.status == Status.OK
    assert restored.data["verified"] is True


def test_preflight_rejects_empty_or_malformed_rows_and_source_metadata(tmp_path: Path) -> None:
    output_root = tmp_path / "must-not-be-created"
    with pytest.raises(WorkbenchError) as error:
        publish_dataset(
            output_root=output_root,
            data_relative_path="empty/ionic.csv",
            fmt="csv",
            series_name="ionic_energy",
            rows=[],
            columns=SERIES_COLUMNS["ionic_energy"],
            status=Status.OK,
            sources=synthetic_sources(),
            assumptions=[],
            warnings=[],
            workbench_version="0.1.0",
            recheck_sources=lambda: None,
        )
    assert error.value.code == ErrorCode.CALCULATION_INVALID
    assert not output_root.exists()

    for bad_rows in (
        [{"ionic_step": True, "free_energy_TOTEN_eV": -1.0}],
        [{"ionic_step": 1.0, "free_energy_TOTEN_eV": -1.0}],
        [{"ionic_step": 1, "free_energy_TOTEN_eV": True}],
        [{"ionic_step": 1, "free_energy_TOTEN_eV": math.inf}],
        [{"ionic_step": 1, "free_energy_TOTEN_eV": -1.0, "extra": 0}],
    ):
        with pytest.raises(ValueError):
            validate_rows("ionic_energy", bad_rows)

    valid = {
        "relative_path": "calc/OSZICAR",
        "role": "OSZICAR",
        "size_bytes": 0,
        "sha256": "a" * 64,
    }
    invalid_sources = (
        [dict(valid, relative_path="../OSZICAR")],
        [dict(valid, role="OUTCAR")],
        [dict(valid, size_bytes=True)],
        [dict(valid, sha256="not-a-digest")],
        [dict(valid, extra="not-allowed")],
        [valid, dict(valid, relative_path="CALC/OSZICAR")],
    )
    for records in invalid_sources:
        with pytest.raises(WorkbenchError) as source_error:
            validate_source_records(records)
        assert source_error.value.code == ErrorCode.CALCULATION_INVALID

    with pytest.raises(WorkbenchError) as mismatch:
        normalize_series("ionic_energy", {
            "name": "ionic_energy", "x_name": "ionic_step", "x_unit": "1",
            "y_name": "free_energy_TOTEN_eV", "y_unit": "eV", "source_type": "read",
            "x": [0, 1], "y": [-1.0],
        })
    assert mismatch.value.code == ErrorCode.CALCULATION_INVALID

    scf = {
        "name": "scf_energy", "x_name": "SCF record index", "x_unit": "1",
        "y_name": "energy_eV", "y_unit": "eV", "source_type": "read",
        "x": [True], "y": [-1.0],
        "rows": [{"ionic_step": 1, "scf_step": 1, "energy_eV": -1.0}],
    }
    with pytest.raises(WorkbenchError) as bad_scf:
        normalize_series("scf_energy", scf)
    assert bad_scf.value.code == ErrorCode.CALCULATION_INVALID

    force = {
        "name": "force_summary", "x_name": "force block", "x_unit": "1",
        "y_name": "max_force_eV_per_A", "y_unit": "eV/A", "source_type": "read",
        "x": [1.0], "y": [0.1],
        "rows": [{"block": 1, "max_force_eV_per_A": 0.1, "rms_force_eV_per_A": 0.1, "atom_count": 1}],
    }
    with pytest.raises(WorkbenchError) as bad_force:
        normalize_series("force_summary", force)
    assert bad_force.value.code == ErrorCode.CALCULATION_INVALID


def test_service_rechecks_source_identity_before_staging(config: Config, tmp_path: Path) -> None:
    workspace_root = tmp_path / "workspace"
    calculation = workspace_root / "calc"
    calculation.mkdir(parents=True)
    source_path = calculation / "OSZICAR"
    source_path.write_bytes(b"synthetic source before extraction\n")
    WorkspaceRegistry(config).add(name="synthetic", path=workspace_root, workspace_id="project")
    source_record = {
        "relative_path": "calc/OSZICAR",
        "role": "OSZICAR",
        "size_bytes": source_path.stat().st_size,
        "sha256": sha256_file(source_path),
    }
    payload = {
        "series": {
            "name": "ionic_energy", "x_name": "ionic_step", "x_unit": "1",
            "y_name": "free_energy_TOTEN_eV", "y_unit": "eV", "source_type": "read",
            "x": [0], "y": [-10.1],
        },
        "source_files": [source_record],
    }
    service = DataExportService(SimpleNamespace(config=config, workspaces=WorkspaceRegistry(config)))

    def mutate_after_extraction(*_args):
        source_path.write_bytes(b"synthetic source changed after extraction\n")
        return payload, [], Status.OK

    service._vasp_series = mutate_after_extraction
    with pytest.raises(WorkbenchError) as error:
        service.export(
            workspace_id="project", calculation_path="calc", series_name="ionic_energy",
            fmt="csv", output_path="source-race/ionic.csv",
        )
    assert error.value.code == ErrorCode.CALCULATION_INVALID
    assert not (config.security.output_root / "source-race/ionic.csv").exists()
    assert not (config.security.output_root / "source-race/ionic.csv.manifest.json").exists()


def test_v2_validator_rejects_forged_fields_path_and_corrupt_rows(tmp_path: Path) -> None:
    outcome = publish_direct(tmp_path / "out", "ionic_energy", "json", "v2")
    manifest_path = tmp_path / "out" / outcome.manifest_relative_path
    data_path = tmp_path / "out" / outcome.data_relative_path
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))

    for version in ("9.0", "", None, 2.0):
        forged_version = dict(payload)
        if version is None:
            forged_version.pop("schema_version")
        else:
            forged_version["schema_version"] = version
        manifest_path.write_text(json.dumps(forged_version), encoding="utf-8")
        with pytest.raises(WorkbenchError) as version_error:
            validate_manifest_file(tmp_path / "out", outcome.manifest_relative_path)
        assert version_error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID

    manifest_path.write_text(json.dumps(payload), encoding="utf-8")

    forged = dict(payload)
    forged["columns"] = [dict(payload["columns"][0], name="unexpected_column"), *payload["columns"][1:]]
    manifest_path.write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(WorkbenchError) as error:
        validate_manifest_file(tmp_path / "out", outcome.manifest_relative_path)
    assert error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID

    forged = dict(payload)
    forged["verified"] = True
    manifest_path.write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(WorkbenchError) as error:
        validate_manifest_file(tmp_path / "out", outcome.manifest_relative_path)
    assert error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID

    forged = dict(payload)
    forged["output_files"] = [dict(payload["output_files"][0], relative_path="elsewhere.json")]
    manifest_path.write_text(json.dumps(forged), encoding="utf-8")
    with pytest.raises(WorkbenchError) as error:
        validate_manifest_file(tmp_path / "out", outcome.manifest_relative_path)
    assert error.value.code == ErrorCode.EXPORT_MANIFEST_INVALID

    malformed_data = json.dumps({
        "schema_version": "1.0",
        "dataset_kind": "vasp.ionic_energy",
        "columns": payload["columns"],
        "rows": [{"ionic_step": 0}],
    }).encode("utf-8")
    data_path.write_bytes(malformed_data)
    digest = hashlib.sha256(malformed_data).hexdigest()
    payload["output_files"][0].update({"relative_path": outcome.data_relative_path, "size_bytes": len(malformed_data), "sha256": digest})
    payload["staged_numeric_readback"].update({"size_bytes": len(malformed_data), "sha256": digest})
    manifest_path.write_text(json.dumps(payload), encoding="utf-8")
    result = validate_manifest_file(tmp_path / "out", outcome.manifest_relative_path)
    assert result.status == Status.PARTIAL
    assert result.data["verified"] is False


@pytest.mark.parametrize("existing", ["data", "manifest", "both", "directory", "case"])
def test_preflight_conflicts_never_create_or_change_counterpart(
    config: Config, tmp_path: Path, existing: str
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    workbench = make_workbench(config, workspace)
    output_root = config.security.output_root
    output_root.mkdir(parents=True, exist_ok=True)
    relative = "conflicts/target.csv"
    data_path = output_root / relative
    manifest_path = output_root / f"{relative}.manifest.json"
    data_path.parent.mkdir(parents=True, exist_ok=True)
    params = {
        "workspace_id": "project",
        "calculation_path": "calc-001",
        "series_name": "ionic_energy",
        "format": "csv",
        "output_path": relative,
    }

    if existing == "both":
        published = workbench.call("data_export.export", **params)
        assert published.status == Status.OK
        assert data_path.is_file()
        assert manifest_path.is_file()
    if existing == "data":
        data_path.write_bytes(b"prior data")
    if existing == "manifest":
        manifest_path.write_bytes(b"prior manifest")
    if existing == "directory":
        data_path.mkdir()
    if existing == "case":
        data_path = output_root / "conflicts/TARGET.csv"
        data_path.write_bytes(b"case alias")

    before = {
        str(path): path.read_bytes() if path.is_file() else None
        for path in (data_path, manifest_path)
    }
    result = workbench.call("data_export.export", **params)
    assert result.status in {Status.INVALID, Status.ERROR}
    assert result.errors
    if existing == "directory":
        assert result.errors[0].code in {ErrorCode.PATH_NOT_FILE, ErrorCode.OUTPUT_EXISTS}
    else:
        assert result.status == Status.INVALID
        assert result.errors[0].code == ErrorCode.OUTPUT_EXISTS
    for path in (data_path, manifest_path):
        if str(path) in before and before[str(path)] is not None:
            assert path.read_bytes() == before[str(path)]
    if existing == "manifest":
        assert not data_path.exists()
    if existing == "data":
        assert not manifest_path.exists()
    assert not any(item.name.startswith(".dftw-export-") for item in output_root.iterdir())


def test_preflight_rejects_escape_and_windows_alias_components(config: Config, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    workbench = make_workbench(config, workspace)
    for output_path in ("../escape.csv", "bad./name.csv", "CON.txt", "a:stream.csv"):
        result = workbench.call(
            "data_export.export",
            workspace_id="project",
            calculation_path="calc-001",
            series_name="ionic_energy",
            format="csv",
            output_path=output_path,
        )
        assert result.status == Status.INVALID
        assert result.errors[0].code == ErrorCode.PATH_INVALID


@pytest.mark.subprocess
def test_preflight_rejects_output_symlink_parent_when_host_allows_it(config: Config, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    workbench = make_workbench(config, workspace)
    output_root = config.security.output_root
    output_root.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = output_root / "linked"
    try:
        os.symlink(outside, link, target_is_directory=True)
        link_kind = "symlink"
    except (OSError, NotImplementedError) as symlink_error:
        command = f'{os.environ["COMSPEC"]} /d /c mklink /J "{link}" "{outside}"'
        completed = subprocess.run(command, cwd=ROOT, shell=True, capture_output=True, timeout=10, check=False)
        _save_raw_process(
            tmp_path / "link-captures", "junction-create", command, completed.stdout, completed.stderr,
            completed.returncode, metadata={
                "shell": True,
                "symlink_error_category": type(symlink_error).__name__,
            },
        )
        if completed.returncode != 0 or not getattr(link, "is_junction", lambda: False)():
            pytest.skip("Host denied both synthetic directory symlink and junction creation.")
        link_kind = "junction"
    (tmp_path / "link-captures").mkdir(parents=True, exist_ok=True)
    (tmp_path / "link-captures" / "created-link.json").write_text(
        json.dumps({
            "kind": link_kind,
            "is_link": link.is_symlink() or getattr(link, "is_junction", lambda: False)(),
        }, indent=2),
        encoding="utf-8",
    )
    result = workbench.call(
        "data_export.export",
        workspace_id="project",
        calculation_path="calc-001",
        series_name="ionic_energy",
        format="csv",
        output_path="linked/target.csv",
    )
    assert result.status == Status.INVALID
    assert result.errors[0].code == ErrorCode.PATH_SYMLINK_DENIED
    assert not (outside / "target.csv").exists()


@pytest.mark.parametrize("fault", ["partial_write", "flush", "fsync", "close", "readback", "unsupported_link"])
def test_publication_faults_fail_closed_and_keep_safe_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    output_root = tmp_path / fault
    if fault == "partial_write":
        def partial_write(root, path, content):
            with path.open("xb") as handle:
                handle.write(content[:9])
                handle.flush()
            raise OSError(28, "synthetic ENOSPC")

        monkeypatch.setattr(publication, "_write_stage_file", partial_write)
    elif fault == "flush":
        monkeypatch.setattr(publication, "_flush_stage", lambda _handle: (_ for _ in ()).throw(OSError(5, "flush")))
    elif fault == "fsync":
        monkeypatch.setattr(publication, "_fsync_stage", lambda _handle: (_ for _ in ()).throw(OSError(28, "fsync")))
    elif fault == "close":
        original_close = publication._close_stage

        def close_then_fail(handle):
            original_close(handle)
            raise OSError(5, "close")

        monkeypatch.setattr(publication, "_close_stage", close_then_fail)
    elif fault == "readback":
        monkeypatch.setattr(
            publication,
            "_readback",
            lambda *_args: ([{"ionic_step": 0, "free_energy_TOTEN_eV": -9.0}], b"changed"),
        )
    else:
        monkeypatch.setattr(publication, "_link_no_replace", lambda *_args: (_ for _ in ()).throw(OSError(1, "unsupported")))

    with pytest.raises(WorkbenchError) as error:
        publish_direct(output_root, "ionic_energy", "csv", "fault")
    assert error.value.code in {ErrorCode.CONFIG_WRITE_FAILED, ErrorCode.EXPORT_VERIFICATION_FAILED}
    details = error.value.details
    assert details["operation_id"]
    assert details["phase"]
    assert details["publication_state"]
    assert details["cleanup_outcome"]
    assert "Traceback" not in json.dumps(details)
    if fault in {"partial_write", "flush", "fsync", "close"}:
        assert details["phase"] == "stage_data_write"
        assert details["publication_state"] == "staging"
        assert error.value.code == ErrorCode.CONFIG_WRITE_FAILED
    elif fault == "readback":
        assert details["phase"] == "stage_data_readback"
        assert error.value.code == ErrorCode.EXPORT_VERIFICATION_FAILED
    else:
        assert details["phase"] == "data_publish"
        assert details["publication_state"] == "staged_verified"
        assert error.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert not (output_root / "fault/ionic_energy.csv.manifest.json").exists()
    if not details["publication_state"] == "data_only":
        assert not (output_root / "fault/ionic_energy.csv").exists()


@pytest.mark.parametrize(
    ("target_stage", "expected_phase"),
    [("data.stage", "stage_data_write"), ("manifest.stage", "stage_manifest_write")],
)
def test_same_byte_stage_replacement_at_close_is_not_claimed_or_deleted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_stage: str,
    expected_phase: str,
) -> None:
    output_root = tmp_path
    original_close = publication._close_stage
    observed: dict[str, Any] = {}

    def replace_data_after_close(handle: Any) -> None:
        path = Path(handle.name)
        if path.name != target_stage:
            original_close(handle)
            return
        original = os.fstat(handle.fileno())
        content = path.read_bytes()
        original_close(handle)
        held = path.with_name("h.stage")
        path.replace(held)
        with path.open("xb") as replacement:
            replacement.write(content)
        replacement_info = path.lstat()
        observed.update({
            "path": path,
            "held": held,
            "content": content,
            "original_identity": (
                original.st_dev,
                original.st_ino,
                getattr(original, "st_birthtime_ns", None),
            ),
            "replacement_identity": (
                replacement_info.st_dev,
                replacement_info.st_ino,
                getattr(replacement_info, "st_birthtime_ns", None),
            ),
            "replacement_bytes": path.read_bytes(),
        })

    monkeypatch.setattr(publication, "_close_stage", replace_data_after_close)
    with pytest.raises(WorkbenchError) as error:
        publish_direct(output_root, "ionic_energy", "csv", "close-boundary")

    details = error.value.details
    assert error.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert details["phase"] == expected_phase
    assert details["publication_state"] == "staging"
    assert details["cleanup_outcome"] == "retained_unknown_stage_objects"
    stage_data = observed["path"]
    held = observed["held"]
    assert observed["original_identity"] != observed["replacement_identity"]
    assert observed["replacement_bytes"] == observed["content"]
    assert held.read_bytes() == observed["content"]
    assert stage_data.read_bytes() == observed["content"]
    unowned_original = publication._OwnedObject(
        stage_data,
        stage_data.relative_to(output_root).as_posix(),
        observed["original_identity"][0],
        observed["original_identity"][1],
        observed["original_identity"][2],
        len(observed["content"]),
        hashlib.sha256(observed["content"]).hexdigest(),
    )
    assert not unowned_original.matches()
    assert not publication._remove_owned(unowned_original)
    assert stage_data.is_file()
    assert not (output_root / "close-boundary/ionic_energy.csv").exists()
    assert not (output_root / "close-boundary/ionic_energy.csv.manifest.json").exists()
    (tmp_path / "close-boundary.json").write_text(json.dumps({
        "stage_name": target_stage,
        "error_code": error.value.code,
        "details": details,
        "original_identity": observed["original_identity"],
        "replacement_identity": observed["replacement_identity"],
        "bytes": len(observed["content"]),
        "sha256": hashlib.sha256(observed["content"]).hexdigest(),
        "original_retained": held.exists(),
        "replacement_retained": stage_data.exists(),
        "replacement_not_deleted_by_owned_cleanup": True,
        "final_data_exists": False,
        "final_manifest_exists": False,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_same_byte_recovery_replacement_at_close_is_not_claimed_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path
    original_close = publication._close_journal
    observed: dict[str, Any] = {}

    def replace_journal_after_close(handle: Any) -> None:
        path = Path(handle.name)
        observed["close_hook_called"] = True
        observed["close_hook_name"] = path.name
        if path.name != "recovery.jsonl":
            original_close(handle)
            return
        try:
            observed["close_hook_step"] = "fstat"
            original = os.fstat(handle.fileno())
            observed["close_hook_step"] = "read_path"
            content = path.read_bytes()
            observed["close_hook_step"] = "close_original"
            original_close(handle)
            held = path.with_name("h.journal")
            observed["close_hook_step"] = "move_original"
            path.replace(held)
            observed["close_hook_step"] = "create_replacement"
            with path.open("xb") as replacement:
                replacement.write(content)
            observed["close_hook_step"] = "stat_replacement"
            replacement_info = path.lstat()
            observed.update({
                "path": path,
                "held": held,
                "content": content,
                "original_identity": (
                    original.st_dev,
                    original.st_ino,
                    getattr(original, "st_birthtime_ns", None),
                ),
                "replacement_identity": (
                    replacement_info.st_dev,
                    replacement_info.st_ino,
                    getattr(replacement_info, "st_birthtime_ns", None),
                ),
            })
        except Exception as exc:
            observed["close_hook_error_type"] = type(exc).__name__
            observed["close_hook_error"] = str(exc)
            observed["close_hook_path"] = str(path)
            observed["close_hook_path_exists"] = path.exists()
            raise

    monkeypatch.setattr(publication, "_close_journal", replace_journal_after_close)
    with pytest.raises(WorkbenchError) as error:
        publish_direct(output_root, "ionic_energy", "csv", "recovery-close-boundary")

    details = error.value.details
    (tmp_path / "recovery-close-hook-observation.json").write_text(json.dumps({
        "hook_called": observed.get("close_hook_called", False),
        "hook_name": observed.get("close_hook_name"),
        "hook_step": observed.get("close_hook_step"),
        "hook_error_type": observed.get("close_hook_error_type"),
        "hook_error": observed.get("close_hook_error"),
        "hook_path": observed.get("close_hook_path"),
        "hook_path_exists": observed.get("close_hook_path_exists"),
        "captured_original_identity": observed.get("original_identity"),
        "captured_replacement_identity": observed.get("replacement_identity"),
        "staging_listing": sorted(path.name for path in next(output_root.glob(".dftw-export-*")).iterdir()),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    assert error.value.code == ErrorCode.CONFIG_WRITE_FAILED
    assert details["phase"] == "recovery_record"
    assert details["cleanup_outcome"] == "retained_unknown_stage_objects"
    journal = observed["path"]
    held = observed["held"]
    assert observed["original_identity"] != observed["replacement_identity"]
    assert journal.read_bytes() == observed["content"]
    assert held.read_bytes() == observed["content"]
    unowned_original = publication._OwnedObject(
        journal,
        journal.relative_to(output_root).as_posix(),
        observed["original_identity"][0],
        observed["original_identity"][1],
        observed["original_identity"][2],
        len(observed["content"]),
        hashlib.sha256(observed["content"]).hexdigest(),
    )
    assert not unowned_original.matches()
    assert not publication._remove_owned(unowned_original)
    assert journal.exists()
    assert not (output_root / "recovery-close-boundary/ionic_energy.csv").exists()
    (tmp_path / "recovery-close-boundary.json").write_text(json.dumps({
        "error_code": error.value.code,
        "details": details,
        "original_identity": observed["original_identity"],
        "replacement_identity": observed["replacement_identity"],
        "bytes": len(observed["content"]),
        "sha256": hashlib.sha256(observed["content"]).hexdigest(),
        "original_retained": held.exists(),
        "replacement_retained": journal.exists(),
        "replacement_not_deleted_by_owned_cleanup": True,
        "final_data_exists": False,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_initial_recovery_record_uses_stage_directory_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "initial-recovery-identity"
    original_remove = publication._remove_owned

    def retain_recovery(record: publication._OwnedObject | None) -> bool:
        if record is not None and record.path.name == "recovery.jsonl":
            return False
        return original_remove(record)

    monkeypatch.setattr(publication, "_remove_owned", retain_recovery)
    outcome = publish_direct(output_root, "ionic_energy", "json", "initial-record")
    assert outcome.cleanup_outcome == "retained_recovery_record"
    stage_dir = next(output_root.glob(".dftw-export-*"))
    journal = stage_dir / "recovery.jsonl"
    first_record = json.loads(journal.read_text(encoding="ascii").splitlines()[0])
    owned = first_record["owned_objects"][0]
    stage_info = stage_dir.lstat()
    journal_info = journal.lstat()
    expected_identity = (
        stage_info.st_dev,
        stage_info.st_ino,
        getattr(stage_info, "st_birthtime_ns", None),
    )
    journal_identity = (
        journal_info.st_dev,
        journal_info.st_ino,
        getattr(journal_info, "st_birthtime_ns", None),
    )
    assert owned["path"] == stage_dir.relative_to(output_root).as_posix()
    assert owned["directory"] is True
    assert owned["size_bytes"] == 0
    assert owned["sha256"] is None
    assert (owned["device"], owned["inode"], owned["birth_ns"]) == expected_identity
    assert expected_identity != journal_identity
    (tmp_path / "initial-recovery-identity.json").write_text(json.dumps({
        "initial_owned_object": owned,
        "stage_directory_identity": expected_identity,
        "journal_file_identity": journal_identity,
        "matches_stage_directory": (owned["device"], owned["inode"], owned["birth_ns"]) == expected_identity,
        "does_not_claim_journal_identity_for_stage_directory": (owned["device"], owned["inode"], owned["birth_ns"]) != journal_identity,
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def test_manifest_publish_race_leaves_data_only_and_foreign_manifest_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "manifest-race"
    original = publication._link_no_replace
    calls = 0
    foreign = b"foreign manifest"

    def insert_competitor(source: Path, target: Path) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            original(source, target)
            return
        target.write_bytes(foreign)
        raise FileExistsError

    monkeypatch.setattr(publication, "_link_no_replace", insert_competitor)
    with pytest.raises(WorkbenchError) as error:
        publish_direct(output_root, "ionic_energy", "json", "race")
    assert error.value.code == ErrorCode.OUTPUT_EXISTS
    assert error.value.details["publication_state"] == "data_only"
    assert (output_root / "race/ionic_energy.json").is_file()
    assert (output_root / "race/ionic_energy.json.manifest.json").read_bytes() == foreign


def test_data_publish_race_leaves_competitor_data_unmodified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "data-race"
    data_path = output_root / "race/ionic_energy.json"
    foreign = b"competitor data"

    def insert_competitor(_source: Path, target: Path) -> None:
        target.write_bytes(foreign)
        raise FileExistsError

    monkeypatch.setattr(publication, "_link_no_replace", insert_competitor)
    with pytest.raises(WorkbenchError) as error:
        publish_direct(output_root, "ionic_energy", "json", "race")
    assert error.value.code == ErrorCode.OUTPUT_EXISTS
    assert error.value.details["publication_state"] == "staged_verified"
    assert error.value.details["phase"] == "data_publish"
    assert data_path.read_bytes() == foreign
    assert not (output_root / "race/ionic_energy.json.manifest.json").exists()


def test_link_sharing_error_with_claimed_target_maps_to_output_collision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.stage"
    target = tmp_path / "claimed.data"
    source.write_bytes(b"staged")

    def claim_then_deny(_source: Path, destination: Path) -> None:
        destination.write_bytes(b"competitor")
        error = PermissionError(32, "sharing violation", str(destination))
        error.winerror = 32
        raise error

    monkeypatch.setattr(publication.os, "link", claim_then_deny)
    with pytest.raises(FileExistsError):
        publication._link_no_replace(source, target)
    assert target.read_bytes() == b"competitor"


@pytest.mark.parametrize("tamper", ["staged_data_before_link", "final_data_after_commit"])
def test_stage_or_final_data_tampering_is_not_reported_as_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tamper: str
) -> None:
    output_root = tmp_path / tamper
    data_path = output_root / "tamper/ionic_energy.json"
    manifest_path = output_root / "tamper/ionic_energy.json.manifest.json"
    original = publication._link_no_replace

    def tamper_at_link(source: Path, target: Path) -> None:
        if tamper == "staged_data_before_link" and target == data_path:
            source.write_bytes(b"staged data changed before publication")
        original(source, target)
        if tamper == "final_data_after_commit" and target == manifest_path:
            data_path.write_bytes(b"committed data changed after publication")

    monkeypatch.setattr(publication, "_link_no_replace", tamper_at_link)
    with pytest.raises(WorkbenchError) as error:
        publish_direct(output_root, "ionic_energy", "json", "tamper")
    assert error.value.code == ErrorCode.EXPORT_VERIFICATION_FAILED
    assert error.value.details["operation_id"]
    if tamper == "staged_data_before_link":
        assert error.value.details["publication_state"] == "data_only"
        assert data_path.is_file() and not manifest_path.exists()
    else:
        assert error.value.details["publication_state"] == "committed_unverified"
        assert data_path.is_file() and manifest_path.is_file()
        validation = validate_manifest_file(output_root, "tamper/ionic_energy.json.manifest.json")
        assert validation.status == Status.PARTIAL
        assert validation.data["verified"] is False


def test_real_windows_hard_link_no_replace_and_sharing_violation(tmp_path: Path) -> None:
    source = tmp_path / "source.stage"
    target = tmp_path / "published.data"
    source.write_bytes(b"synthetic hard-link bytes")
    publication._link_no_replace(source, target)
    assert target.read_bytes() == source.read_bytes()
    with pytest.raises(FileExistsError):
        publication._link_no_replace(source, target)
    assert target.read_bytes() == b"synthetic hard-link bytes"

    locked_source = tmp_path / "source-for-lock.stage"
    locked_target_dir = tmp_path / "locked-target-directory"
    locked_target_dir.mkdir()
    locked_target = locked_target_dir / "locked.data"
    locked_source.write_bytes(b"sharing violation probe")
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.CreateFileW.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        handle = kernel32.CreateFileW(
            str(locked_target_dir), 0x0002, 0, None, 3, 0x02000000, None
        )
        invalid = ctypes.c_void_p(-1).value
        assert handle != invalid, f"CreateFileW directory lock failed with {ctypes.get_last_error()}"
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        try:
            with pytest.raises(OSError) as error:
                publication._link_no_replace(locked_source, locked_target)
            winerror = getattr(error.value, "winerror", None)
            assert winerror in {32, 33}
            assert not locked_target.exists()
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        (tmp_path / "sharing-violation.json").write_text(json.dumps({
            "os_name": os.name,
            "primitive": "Python os.link backed by the real Windows filesystem",
            "source_bytes": len(locked_source.read_bytes()),
            "source_sha256": sha256_file(locked_source),
            "target_exists_after_denial": locked_target.exists(),
            "winerror": winerror,
            "error_category": type(error.value).__name__,
        }, indent=2), encoding="utf-8")
    else:
        if getattr(os, "geteuid", lambda: 1)() == 0:
            pytest.skip("Unprivileged filesystem permission denial cannot be checked as root.")
        os.chmod(locked_target_dir, 0o555)
        try:
            with pytest.raises(PermissionError):
                publication._link_no_replace(locked_source, locked_target)
            assert not locked_target.exists()
        finally:
            os.chmod(locked_target_dir, 0o755)


def test_cleanup_never_removes_replaced_modified_or_unknown_objects(tmp_path: Path) -> None:
    first = tmp_path / "owned.txt"
    replacement = tmp_path / "replacement.txt"
    first.write_bytes(b"same")
    replacement.write_bytes(b"same")
    record = publication._OwnedObject.capture(tmp_path, first, digest=hashlib.sha256(b"same").hexdigest())
    first.unlink()
    replacement.rename(first)
    assert not record.matches()
    assert not publication._remove_owned(record)
    assert first.read_bytes() == b"same"

    changed = tmp_path / "changed.txt"
    changed.write_bytes(b"before")
    changed_record = publication._OwnedObject.capture(
        tmp_path, changed, digest=hashlib.sha256(b"before").hexdigest()
    )
    changed.write_bytes(b"after!")
    assert not changed_record.matches()
    assert not publication._remove_owned(changed_record)
    assert changed.read_bytes() == b"after!"

    stage = tmp_path / ".dftw-export-unknown"
    stage.mkdir()
    journal = stage / "recovery.jsonl"
    journal.write_text("{}\n", encoding="ascii")
    unknown = stage / "foreign.bin"
    unknown.write_bytes(b"keep")
    op = publication._Operation(
        tmp_path, "a" * 32, "x.csv", "x.csv.manifest.json", tmp_path / "x.csv",
        tmp_path / "x.csv.manifest.json", stage, journal,
        stage_dir_record=publication._OwnedObject.capture(tmp_path, stage, directory=True),
        journal_record=publication._OwnedObject.capture(tmp_path, journal, digest=hashlib.sha256(journal.read_bytes()).hexdigest()),
    )
    outcome, residuals = publication._cleanup_staging(op, keep_recovery=False)
    assert outcome == "retained_unknown_stage_objects"
    assert unknown.read_bytes() == b"keep"
    assert journal.exists()
    assert residuals


def test_cleanup_failure_retains_verified_pair_and_retry_does_not_rewrite_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "cleanup-failure"
    original_remove = publication._remove_owned

    def fail_recovery_cleanup(item):
        if item is not None and item.path.name == "recovery.jsonl":
            return False
        return original_remove(item)

    monkeypatch.setattr(publication, "_remove_owned", fail_recovery_cleanup)
    outcome = publish_direct(output_root, "ionic_energy", "json", "cleanup")
    assert outcome.cleanup_outcome == "retained_recovery_record"
    assert outcome.residuals
    data_path = output_root / outcome.data_relative_path
    manifest_path = output_root / outcome.manifest_relative_path
    before = (
        data_path.stat().st_ino, data_path.read_bytes(),
        manifest_path.stat().st_ino, manifest_path.read_bytes(),
    )
    validated = validate_manifest_file(output_root, outcome.manifest_relative_path)
    assert validated.status == Status.OK and validated.data["verified"] is True
    with pytest.raises(WorkbenchError) as retry_error:
        publish_direct(output_root, "ionic_energy", "json", "cleanup")
    assert retry_error.value.code == ErrorCode.OUTPUT_EXISTS
    after = (
        data_path.stat().st_ino, data_path.read_bytes(),
        manifest_path.stat().st_ino, manifest_path.read_bytes(),
    )
    assert before == after


@pytest.mark.subprocess
def test_two_independent_windows_processes_compete_for_one_target(
    config: Config, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    make_workbench(config, workspace)
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    output_path = "race/shared.json"
    argv_a, proc_a, env_a, started_a = _start_child(config.home, output_path, barrier, "compete", "a")
    argv_b, proc_b, env_b, started_b = _start_child(config.home, output_path, barrier, "compete", "b")
    assert _wait_for(barrier / "a.ready")
    assert _wait_for(barrier / "b.ready")
    start_ns = time.time_ns()
    (barrier / "go").write_text("go", encoding="ascii")
    out_a, err_a = proc_a.communicate(timeout=30)
    out_b, err_b = proc_b.communicate(timeout=30)
    _save_raw_process(
        tmp_path / "child-captures", "race-a", argv_a, out_a, err_a, proc_a.returncode,
        pid=proc_a.pid, started_time_ns=started_a, env=env_a,
    )
    _save_raw_process(
        tmp_path / "child-captures", "race-b", argv_b, out_b, err_b, proc_b.returncode,
        pid=proc_b.pid, started_time_ns=started_b, env=env_b,
    )
    assert proc_a.returncode == 0 and proc_b.returncode == 0
    result_a, result_b = json.loads(out_a), json.loads(out_b)
    successes = [item for item in (result_a, result_b) if item["status"] == "ok"]
    failures = [item for item in (result_a, result_b) if item["status"] != "ok"]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0]["errors"][0]["code"] == "OUTPUT_EXISTS"
    output_root = config.security.output_root
    data = output_root / output_path
    manifest = output_root / f"{output_path}.manifest.json"
    before = (data.stat().st_ino, data.stat().st_size, sha256_file(data), manifest.stat().st_ino, sha256_file(manifest))
    validated = Workbench(config=config).call("data_export.validate", manifest_path=f"{output_path}.manifest.json")
    after = (data.stat().st_ino, data.stat().st_size, sha256_file(data), manifest.stat().st_ino, sha256_file(manifest))
    assert validated.status == Status.OK and validated.data["verified"] is True
    assert before == after
    (tmp_path / "child-captures" / "race-summary.json").write_text(json.dumps({
        "start_time_ns": start_ns,
        "pids": [proc_a.pid, proc_b.pid],
        "argv": {"a": argv_a, "b": argv_b},
        "environments": {"a": _environment_record(env_a), "b": _environment_record(env_b)},
        "results": [result_a, result_b],
        "winner_bytes": data.stat().st_size,
        "winner_sha256": sha256_file(data),
        "manifest_sha256": sha256_file(manifest),
    }, indent=2), encoding="utf-8")


@pytest.mark.subprocess
@pytest.mark.parametrize("stop_after", [1, 2])
def test_test_owned_child_termination_leaves_inspectable_disk_state(
    config: Config, tmp_path: Path, stop_after: int
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    workbench = make_workbench(config, workspace)
    barrier = tmp_path / f"kill-barrier-{stop_after}"
    barrier.mkdir()
    output_path = f"kill/stop-{stop_after}.json"
    argv, process, env, started_ns = _start_child(
        config.home, output_path, barrier, "hold-link", f"kill-{stop_after}", stop_after
    )
    assert _wait_for(barrier / "reached")
    killed_ns = time.time_ns()
    process.kill()
    stdout, stderr = process.communicate(timeout=10)
    _save_raw_process(
        tmp_path / "child-captures", f"kill-{stop_after}", argv, stdout, stderr, process.returncode,
        pid=process.pid, started_time_ns=started_ns, env=env,
        metadata={"barrier_reached_time_ns": killed_ns, "termination": "test-owned child process.kill()"},
    )
    output_root = config.security.output_root
    data = output_root / output_path
    manifest = output_root / f"{output_path}.manifest.json"
    if stop_after == 1:
        assert data.is_file()
        assert not manifest.exists()
        parsed = parse_data_bytes(
            data.read_bytes(), "json", "ionic_energy", SERIES_COLUMNS["ionic_energy"]
        )
        assert parsed[0]["free_energy_TOTEN_eV"] == pytest.approx(-10.1)
        state = "data_only_on_disk"
    else:
        assert data.is_file() and manifest.is_file()
        validation = workbench.call("data_export.validate", manifest_path=f"{output_path}.manifest.json")
        assert validation.status == Status.OK
        assert validation.data["verified"] is True
        state = "committed_and_revalidated"
    stages = [
        item for item in output_root.iterdir()
        if item.name.startswith(".dftw-export-") and item.is_dir()
    ]
    recovery_evidence = []
    for stage in stages:
        recovery = stage / "recovery.jsonl"
        if not recovery.is_file():
            continue
        raw_recovery = recovery.read_bytes()
        records = [json.loads(line) for line in raw_recovery.splitlines() if line]
        recovery_info = recovery.stat()
        stage_info = stage.stat()
        recovery_evidence.append({
            "stage_path": stage.relative_to(output_root).as_posix(),
            "stage_identity": {
                "device": stage_info.st_dev,
                "inode": stage_info.st_ino,
                "birth_ns": getattr(stage_info, "st_birthtime_ns", None),
            },
            "recovery_path": recovery.relative_to(output_root).as_posix(),
            "recovery_identity": {
                "device": recovery_info.st_dev,
                "inode": recovery_info.st_ino,
                "birth_ns": getattr(recovery_info, "st_birthtime_ns", None),
            },
            "recovery_bytes": len(raw_recovery),
            "recovery_sha256": hashlib.sha256(raw_recovery).hexdigest(),
            "recovery_contents": records,
            "stage_children": [
                {
                    "name": item.name,
                    "device": item.stat().st_dev,
                    "inode": item.stat().st_ino,
                    "bytes": item.stat().st_size,
                    "sha256": sha256_file(item) if item.is_file() else None,
                }
                for item in stage.iterdir()
            ],
        })
    summary = {
        "pid": process.pid,
        "argv": argv,
        "cwd": str(ROOT),
        "environment": _environment_record(env),
        "started_time_ns": started_ns,
        "stop_after_link": stop_after,
        "killed_time_ns": killed_ns,
        "exit_code": process.returncode,
        "state_from_disk": state,
        "data": {
            "exists": data.exists(),
            "bytes": data.stat().st_size if data.exists() else None,
            "sha256": sha256_file(data) if data.exists() else None,
        },
        "manifest": {
            "exists": manifest.exists(),
            "bytes": manifest.stat().st_size if manifest.exists() else None,
            "sha256": sha256_file(manifest) if manifest.exists() else None,
        },
        "recovery_directories": [item.name for item in stages],
        "recovery_evidence": recovery_evidence,
        "recovery_note": "The log can precede the physical link because the child is terminated after os.link and before its caller appends the next journal record.",
    }
    (tmp_path / "child-captures" / f"kill-{stop_after}-disk.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    assert process.returncode != 0


@pytest.mark.subprocess
def test_python_cli_and_response_first_mcp_parity_with_audit(
    config: Config, tmp_path: Path
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    make_calc(workspace)
    workbench = make_workbench(config, workspace)
    home = config.home
    config_path = home / "config.toml"
    output_root = config.security.output_root
    params = {
        "workspace_id": "project",
        "calculation_path": "calc-001",
        "series_name": "ionic_energy",
        "format": "json",
    }

    py_ok = workbench.call("data_export.export", **params, output_path="interfaces/python.json").to_jsonable()
    py_err = workbench.call("data_export.export", **params, output_path="interfaces/python.json").to_jsonable()
    canary_path = "../F03_CANARY_PRIVATE_PATH.csv"
    py_path_err = workbench.call(
        "data_export.export", **params, output_path=canary_path
    ).to_jsonable()
    assert py_ok["status"] == "ok"
    assert py_err["status"] == "invalid" and py_err["errors"][0]["code"] == "OUTPUT_EXISTS"
    assert py_path_err["status"] == "invalid" and py_path_err["errors"][0]["code"] == "PATH_INVALID"
    assert canary_path not in json.dumps(py_path_err)

    env = _child_env(home)

    def cli_call(name: str, output_path: str):
        request = {**params, "output_path": output_path}
        argv = [
            sys.executable, "-B", "-m", "dft_workbench",
            "--home", str(home), "--config", str(config_path), "--json",
            "call", "data_export.export", "--params", json.dumps(request),
        ]
        started_time_ns = time.time_ns()
        process = subprocess.Popen(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        stdout, stderr = process.communicate(timeout=30)
        _save_raw(
            tmp_path / "interface-captures", name, argv, stdout, stderr, process.returncode,
            pid=process.pid, started_time_ns=started_time_ns, env=env,
        )
        payload = json.loads(stdout.decode("utf-8", errors="strict"))
        return process, payload

    cli_ok_proc, cli_ok = cli_call("cli-ok", "interfaces/cli.json")
    cli_err_proc, cli_err = cli_call("cli-error", "interfaces/cli.json")
    cli_path_err_proc, cli_path_err = cli_call("cli-path-error", canary_path)
    assert cli_ok_proc.returncode == 0 and cli_ok["status"] == "ok", cli_ok
    assert cli_err["status"] == "invalid" and cli_err["errors"][0]["code"] == "OUTPUT_EXISTS"
    assert cli_path_err["status"] == "invalid" and cli_path_err["errors"][0]["code"] == "PATH_INVALID"
    assert canary_path not in json.dumps(cli_path_err)

    argv = [
        sys.executable, "-B", "-m", "dft_workbench",
        "--home", str(home), "--config", str(config_path), "mcp", "serve",
    ]
    mcp_started_ns = time.time_ns()
    process = subprocess.Popen(
        argv, cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    received_ids: list[int] = []
    mcp_results: dict[int, dict[str, Any]] = {}
    input_frames: list[bytes] = []
    response_frames: list[bytes] = []
    try:
        initialize = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "f03-publication-test", "version": "1"},
            },
        }
        frame = (json.dumps(initialize) + "\n").encode("utf-8")
        input_frames.append(frame)
        process.stdin.write(frame)
        process.stdin.flush()
        first = process.stdout.readline()
        assert first and json.loads(first)["id"] == 1
        response_frames.append(first)
        received_ids.append(1)
        frame = (json.dumps({
            "jsonrpc": "2.0", "method": "notifications/initialized", "params": {}
        }) + "\n").encode("utf-8")
        input_frames.append(frame)
        process.stdin.write(frame)
        process.stdin.flush()
        for request_id, path in (
            (2, "interfaces/mcp.json"), (3, "interfaces/mcp.json"), (4, canary_path),
        ):
            request = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {
                    "name": "data_export_export",
                    "arguments": {**params, "output_path": path},
                },
            }
            frame = (json.dumps(request) + "\n").encode("utf-8")
            input_frames.append(frame)
            process.stdin.write(frame)
            process.stdin.flush()
            response_line = process.stdout.readline()
            assert response_line, f"response {request_id} was not returned before stdin close"
            response_frames.append(response_line)
            response = json.loads(response_line.decode("utf-8", errors="strict"))
            assert response["id"] == request_id
            result = response["result"]
            text_result = json.loads(result["content"][0]["text"])
            assert result["structuredContent"] == text_result
            mcp_results[request_id] = text_result
            received_ids.append(request_id)
        process.stdin.close()
        stdout_tail, stderr = process.communicate(timeout=20)
    finally:
        if process.poll() is None:
            process.kill()
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
    full_stdout = b"".join(response_frames) + stdout_tail
    input_wire = b"".join(input_frames)
    received_wire = b"".join(response_frames)
    mcp_capture = tmp_path / "interface-captures"
    _save_raw(
        mcp_capture, "mcp-full", argv, full_stdout, stderr, process.returncode,
        pid=process.pid, started_time_ns=mcp_started_ns, env=env,
        metadata={
            "response_first": True,
            "received_ids_before_stdin_close": received_ids,
            "stdin_closed_after_response_ids": [1, 2, 3, 4],
            "input_wire_bytes": len(input_wire),
            "input_wire_sha256": hashlib.sha256(input_wire).hexdigest(),
            "response_frames_bytes": len(received_wire),
            "response_frames_sha256": hashlib.sha256(received_wire).hexdigest(),
        },
    )
    (mcp_capture / "mcp-input.wire").write_bytes(input_wire)
    (mcp_capture / "mcp-response-frames.wire").write_bytes(received_wire)
    assert process.returncode == 0
    assert received_ids == [1, 2, 3, 4]
    assert mcp_results[2]["status"] == "ok"
    assert mcp_results[3]["status"] == "invalid"
    assert mcp_results[3]["errors"][0]["code"] == "OUTPUT_EXISTS"
    assert mcp_results[4]["status"] == "invalid"
    assert mcp_results[4]["errors"][0]["code"] == "PATH_INVALID"
    assert canary_path not in json.dumps(mcp_results[4])
    for payload in (py_ok, cli_ok, mcp_results[2]):
        assert payload["data"]["verification"]["values_match"] is True
        assert payload["data"]["publication"]["state"] == "committed"

    log = home / "logs" / "workbench.jsonl"
    assert log.is_file() and log.stat().st_size > 0
    audit = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
    assert audit
    event_ids = [item.get("event_id") for item in audit]
    assert all(type(item) is str and item for item in event_ids)
    assert len(event_ids) == len(set(event_ids))
    audit_bytes = log.read_bytes()
    assert canary_path.encode("utf-8") not in audit_bytes
    assert str(workspace).encode("utf-8") not in audit_bytes
    assert all(item.get("event_id") in event_ids for item in audit)
    for failed in (py_err, cli_err, mcp_results[3]):
        details = failed["errors"][0]["details"]
        assert details["operation_id"]
        assert details["phase"] == "target_preflight"
        assert details["publication_state"] == "staging"
        assert details["cleanup_outcome"] == "not_started"
        assert details["event_id"] in event_ids
    assert canary_path.encode("utf-8") not in full_stdout
    assert output_root.joinpath("interfaces/mcp.json").is_file()


def test_v2_manifest_model_is_strict_about_literal_fields(tmp_path: Path) -> None:
    outcome = publish_direct(tmp_path / "strict", "ionic_energy", "csv", "strict")
    value = json.loads((tmp_path / "strict" / outcome.manifest_relative_path).read_text(encoding="utf-8"))
    assert DatasetManifestV2.model_validate(value).publication_protocol == "manifest-last-no-replace-v1"
    value["publication_state"] = "complete"
    with pytest.raises(ValidationError):
        DatasetManifestV2.model_validate(value)
