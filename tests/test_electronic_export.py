from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_electronic_structure import _workbench, _write_calculation

from dft_workbench import Workbench
from dft_workbench.core.config import Config


def _params(dataset: str) -> dict:
    if dataset == "pdos":
        return {"energy_reference": "file", "elements": ["Ga"], "group_by": "element"}
    if dataset == "bands":
        return {"energy_reference": "file"}
    if dataset == "d_band_center_summary":
        return {"energy_reference": "file", "e_min": -1.0, "e_max": 1.0, "group_by": "atom"}
    return {"energy_reference": "file"}


def _write_export_fixture(config: Config, tmp_path: Path, dataset: str) -> tuple[Workbench, Path]:
    density = None
    if dataset == "d_band_center_summary":
        def density(site: int, energy: float, orbital: str) -> float:
            return 0.0 if site == 1 else (3.0 + energy) / 5 if orbital.startswith("d") else 0.0

    calc = _write_calculation(tmp_path, density=density)
    return _workbench(config, calc), calc


@pytest.mark.subprocess
@pytest.mark.parametrize("dataset", ["dos", "pdos", "bands", "d_band_center_summary"])
@pytest.mark.parametrize("fmt", ["csv", "json"])
def test_electronic_export_round_trips_and_has_strict_v2_metadata(
    config: Config, tmp_path: Path, dataset: str, fmt: str,
) -> None:
    workbench, _calc = _write_export_fixture(config, tmp_path, dataset)
    result = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", dataset=dataset, format=fmt,
        output_path=f"electronic/{dataset}.{fmt}", **_params(dataset),
    )
    assert result.status.value in {"ok", "partial"}, result.to_jsonable()
    assert result.data["verification"]["values_match"] is True
    assert result.data["row_count"] > 0
    output_path = config.security.output_root / result.data["output_path"]
    manifest_path = config.security.output_root / result.data["manifest_path"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["schema_version"] == "2.0"
    assert manifest["dataset_kind"] == f"electronic_structure.{dataset}"
    assert manifest["analysis"]["dataset"] == dataset
    assert manifest["analysis"]["row_count"] == result.data["row_count"]
    assert manifest["analysis"]["energy_reference"]["formula"] == "energy_eV = energy_raw_eV - E0"
    if dataset == "d_band_center_summary":
        payload = json.loads(output_path.read_text(encoding="utf-8")) if fmt == "json" else None
        assert manifest["status"] == "partial"
        if payload is not None:
            assert any(row["center_eV"] is None for row in payload["rows"])
            assert any(row["center_eV"] is not None for row in payload["rows"])
    validated = workbench.call("data_export.validate", manifest_path=result.data["manifest_path"])
    assert validated.status.value == "ok", validated.to_jsonable()
    assert validated.data["verified"] is True

    if dataset == "dos" and fmt == "json":
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        env.pop("DFTW_PRIVATE_GAAS_ROOT", None)
        child = subprocess.run(
            [sys.executable, "-m", "dft_workbench", "--home", str(config.home), "--json", "call",
             "data_export.validate", "--params", json.dumps({"manifest_path": result.data["manifest_path"]})],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=60,
        )
        assert child.returncode == 0, (child.stdout, child.stderr)
        assert json.loads(child.stdout)["status"] == "ok"


def test_pdos_export_rejects_placeholder_elements_before_publication(config: Config, tmp_path: Path) -> None:
    calc = _write_calculation(tmp_path)
    # A single coordinate label cannot establish the element of every site.
    (calc / "POSCAR").write_text(
        "GaAs\n1\n3 0 0\n0 3 0\n0 0 3\n1 1\nDirect\n0 0 0 Ga\n.5 .5 .5\n", encoding="utf-8"
    )
    result = _workbench(config, calc).call(
        "data_export.export_electronic", workspace_id="synthetic", dataset="pdos", format="csv",
        output_path="should-not-exist/pdos.csv", energy_reference="file", elements=["H"], group_by="element",
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "CALCULATION_INVALID"
    assert result.errors[0].details["reason"] == "unsupported_layout"
    assert not list(config.security.output_root.rglob("*"))


def test_electronic_export_fails_before_staging_when_analysis_plugin_is_disabled(
    config: Config, tmp_path: Path,
) -> None:
    calc = _write_calculation(tmp_path)
    workbench = _workbench(config, calc, plugins=["vasp", "data_export"])
    result = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", dataset="dos", format="csv",
        output_path="should-not-exist/dos.csv", energy_reference="file",
    )
    assert result.status.value in {"invalid", "error"}
    assert result.errors[0].code == "PLUGIN_DEPENDENCY_MISSING"
    output_root = config.security.output_root
    assert not output_root.exists() or not list(output_root.rglob("*"))


def test_electronic_export_rejects_unrelated_fields(config: Config, tmp_path: Path) -> None:
    calc = _write_calculation(tmp_path)
    result = _workbench(config, calc).call(
        "data_export.export_electronic", workspace_id="synthetic", dataset="dos", format="csv",
        energy_reference="file", with_projections=True,
    )
    assert result.status.value == "invalid"
    assert result.errors[0].code == "ARGUMENT_INVALID"


def _multi_calculation_workspace(config: Config, tmp_path: Path) -> tuple[Workbench, Path, Path, Path]:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    primary = _write_calculation(workspace / "primary")
    other = _write_calculation(workspace / "other")
    config.security = replace(config.security, output_root=workspace)
    workbench = _workbench(config, primary)
    workbench.runtime.workspaces.remove("synthetic")
    workbench.runtime.workspaces.add(name="synthetic", workspace_id="synthetic", path=workspace)
    return workbench, workspace, primary, other


def test_electronic_export_blocks_every_raw_calculation_but_allows_derived_sibling(
    config: Config, tmp_path: Path,
) -> None:
    workbench, workspace, _primary, other = _multi_calculation_workspace(config, tmp_path)
    other_relative = other.relative_to(workspace).as_posix()
    blocked = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", calculation_path="primary/calc",
        dataset="dos", format="csv", output_path=f"{other_relative}/new/dos.csv", energy_reference="file",
    )
    assert blocked.status.value == "invalid", blocked.to_jsonable()
    assert blocked.errors[0].code == "PATH_OUTSIDE_WORKSPACE"
    assert not (other / "new").exists()

    derived = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", calculation_path="primary/calc",
        dataset="dos", format="csv", output_path="derived/handoff/dos.csv", energy_reference="file",
    )
    assert derived.status.value == "ok", derived.to_jsonable()
    assert (workspace / derived.data["output_path"]).is_file()


def test_electronic_export_protects_oszicar_only_directory_and_allows_derived_sibling(
    config: Config, tmp_path: Path,
) -> None:
    workbench, workspace, _primary, _other = _multi_calculation_workspace(config, tmp_path)
    incomplete = workspace / "incomplete-calc"
    incomplete.mkdir()
    (incomplete / "OSZICAR").write_text("   1 F= -10.0 E0= -10.0 d E = 0\n", encoding="utf-8")

    blocked = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", calculation_path="primary/calc",
        dataset="dos", format="csv", output_path="incomplete-calc/derived/dos.csv", energy_reference="file",
    )
    assert blocked.status.value == "invalid", blocked.to_jsonable()
    assert blocked.errors[0].code == "PATH_OUTSIDE_WORKSPACE"
    assert not (incomplete / "derived").exists()

    derived = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", calculation_path="primary/calc",
        dataset="dos", format="csv", output_path="derived/handoff/dos.csv", energy_reference="file",
    )
    assert derived.status.value == "ok", derived.to_jsonable()
    assert (workspace / derived.data["output_path"]).is_file()


@pytest.mark.subprocess
def test_electronic_export_blocks_directory_alias_to_another_raw_calculation(
    config: Config, tmp_path: Path,
) -> None:
    workbench, workspace, _primary, other = _multi_calculation_workspace(config, tmp_path)
    alias = workspace / "calculation-alias"
    try:
        os.symlink(other, alias, target_is_directory=True)
    except (OSError, NotImplementedError) as symlink_error:
        command = f'{os.environ["COMSPEC"]} /d /c mklink /J "{alias}" "{other}"'
        completed = subprocess.run(command, cwd=workspace, shell=True, capture_output=True, timeout=10, check=False)
        if completed.returncode != 0 or not getattr(alias, "is_junction", lambda: False)():
            pytest.skip(f"Host denied synthetic directory alias creation ({type(symlink_error).__name__}).")

    config.security = replace(config.security, output_root=alias)
    result = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", calculation_path="primary/calc",
        dataset="dos", format="csv", output_path="via-alias/dos.csv", energy_reference="file",
    )
    assert result.status.value == "invalid", result.to_jsonable()
    assert result.errors[0].code == "PATH_OUTSIDE_WORKSPACE"
    assert not (other / "via-alias").exists()


def test_independent_validate_rejects_rehashed_coverage_unit_and_energy_tampering(
    config: Config, tmp_path: Path,
) -> None:
    workbench, _calc = _write_export_fixture(config, tmp_path, "dos")
    exported = workbench.call(
        "data_export.export_electronic", workspace_id="synthetic", dataset="dos", format="json",
        output_path="tamper/dos.json", energy_reference="file",
    )
    assert exported.status.value == "ok", exported.to_jsonable()
    output = config.security.output_root / exported.data["output_path"]
    manifest_path = config.security.output_root / exported.data["manifest_path"]
    original_data = output.read_bytes()
    original_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    def validate_mutation(data: bytes, manifest: dict) -> None:
        output.write_bytes(data)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        result = workbench.call("data_export.validate", manifest_path=exported.data["manifest_path"])
        assert result.status.value in {"invalid", "partial"}, result.to_jsonable()
        if result.status.value == "partial":
            assert result.data["verified"] is False

    payload = json.loads(original_data)
    payload["rows"].pop()
    truncated = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    truncated_manifest = json.loads(json.dumps(original_manifest))
    digest = hashlib.sha256(truncated).hexdigest()
    truncated_manifest["output_files"][0].update({"sha256": digest, "size_bytes": len(truncated)})
    truncated_manifest["staged_numeric_readback"].update({"sha256": digest, "size_bytes": len(truncated)})
    validate_mutation(truncated, truncated_manifest)

    wrong_units = json.loads(json.dumps(original_manifest))
    wrong_units["analysis"]["units"]["dos_states_per_eV"] = "eV"
    validate_mutation(original_data, wrong_units)

    wrong_zero = json.loads(json.dumps(original_manifest))
    wrong_zero["analysis"]["energy_reference"]["value_eV"] = 0.5
    validate_mutation(original_data, wrong_zero)

    output.write_bytes(original_data)
    manifest_path.write_text(json.dumps(original_manifest, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
