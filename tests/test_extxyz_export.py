"""Unit and contract tests for data_export.export_extxyz and extxyz validation (ADR 0027 Increment 2)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest
from test_vasp_ionic_frames import _base_preamble, _energy_block, _force_rows, _lattice_block, _write_outcar

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.plugins.data_export.extxyz import (
    EXTXYZ_DATASET_KIND,
    KBAR_TO_EV_PER_A3,
    ExtxyzEvidenceV2,
    parse_extxyz_bytes,
)


def _make_wb(tmp_path: Path, data_root: Path) -> tuple[Workbench, Path]:
    home = tmp_path / "home"
    out = tmp_path / "output"
    home.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    cfg_path = home / "config.toml"
    cfg_path.write_text(
        "[security]\n"
        f'output_root = "{out.as_posix()}"\n',
        encoding="utf-8",
    )
    cfg = Config.load(home=home, config_path=cfg_path)
    cfg.set_enabled_plugins(["vasp", "data_export"])
    wb = Workbench(config=cfg)
    wb.runtime.workspaces.add(name="MLIP Export", path=data_root, workspace_id="ws")
    return wb, out


def _clean_two_step_outcar(version: str = "6.5.0 16Dec24", *, with_mag: bool = False) -> str:
    mag_block_1 = " number of electron     18.0000000 magnetization      1.2500000\n" if with_mag else ""
    mag_block_2 = " number of electron     18.0000000 magnetization      2.5000000\n" if with_mag else ""
    return (
        _base_preamble(version=version, ispin=2 if with_mag else 1)
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + mag_block_1
        + "  in kB       1.00000   2.00000   3.00000   0.10000   0.20000   0.30000\n"
        + _lattice_block(4.0, 5.0, 10.0)
        + _force_rows([(0.0, 0.0, 2.0, 0.03, 0.04, 0.0), (0.0, 0.0, 4.0, -0.03, -0.04, 0.0)])
        + _energy_block(-10.5, -10.4, -10.45)
        + "--------------------------------------- Iteration      2(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + mag_block_2
        + "  in kB      -0.50000   0.00000   0.50000   0.05000   0.00000  -0.10000\n"
        + _lattice_block(4.1, 5.0, 10.0)
        + _force_rows([(0.0, 0.0, 2.01, 0.0, 0.0, 0.01), (0.0, 0.0, 3.99, 0.0, 0.0, -0.01)])
        + _energy_block(-10.8, -10.7, -10.75)
        + " reached required accuracy - stopping structural energy minimisation\n"
        + " General timing and accounting informations for this job:\n"
    )


def _rewrite_manifest_with_data_hash(output_root: Path, manifest_rel: str, data_rel: str, new_data: bytes) -> None:
    data_path = output_root / data_rel
    data_path.write_bytes(new_data)
    digest = hashlib.sha256(new_data).hexdigest()
    manifest_path = output_root / manifest_rel
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["output_files"][0]["sha256"] = digest
    manifest["output_files"][0]["size_bytes"] = len(new_data)
    manifest["staged_numeric_readback"]["sha256"] = digest
    manifest["staged_numeric_readback"]["size_bytes"] = len(new_data)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def test_clean_extxyz_export_stress_conversion_and_validation(tmp_path: Path) -> None:
    data = tmp_path / "data"
    outcar = _write_outcar(data, "clean", _clean_two_step_outcar(with_mag=True))
    # Place forbidden sidecar files; export must never read/hash/modify them.
    for sidecar in ("POTCAR", "WAVECAR", "CHGCAR"):
        (data / "clean" / sidecar).write_bytes(b"SENSITIVE_" + sidecar.encode())
    before = hashlib.sha256(outcar.read_bytes()).hexdigest()

    wb, out = _make_wb(tmp_path, data)
    result = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="clean").to_jsonable()
    assert result["status"] == "ok", result
    assert result["warnings"] == []
    assert result["data"]["dataset_kind"] == EXTXYZ_DATASET_KIND
    assert result["data"]["format"] == "extxyz"
    assert result["data"]["frame_count"] == 2
    assert result["data"]["selected_frame_count"] == 2
    assert result["data"]["rejected_frame_count"] == 0
    assert result["data"]["frames_with_stress"] == 2
    assert result["data"]["atom_count"] == 2
    assert result["data"]["verification"]["values_match"] is True
    assert hashlib.sha256(outcar.read_bytes()).hexdigest() == before

    extxyz_bytes = (out / result["data"]["output_path"]).read_bytes()
    assert b"\r" not in extxyz_bytes
    manifest = json.loads((out / result["data"]["manifest_path"]).read_text(encoding="utf-8"))
    assert manifest["source_files"][0]["role"] == "OUTCAR"
    assert len(manifest["source_files"]) == 1
    assert manifest["extxyz"]["stress_conversion"]["factor"] == KBAR_TO_EV_PER_A3
    evidence = ExtxyzEvidenceV2.model_validate(manifest["extxyz"])
    frames = parse_extxyz_bytes(extxyz_bytes, evidence)
    assert len(frames) == 2
    f1, f2 = frames
    assert f1.energy_eV == -10.45
    assert f1.elements == ("Cu", "O")
    assert f1.lattice_A == [[4.0, 0.0, 0.0], [0.0, 5.0, 0.0], [0.0, 0.0, 10.0]]
    assert f1.total_magnetization_muB == 1.25
    expected_stress_1 = [
        1.0 * KBAR_TO_EV_PER_A3,
        0.1 * KBAR_TO_EV_PER_A3,
        0.3 * KBAR_TO_EV_PER_A3,
        0.1 * KBAR_TO_EV_PER_A3,
        2.0 * KBAR_TO_EV_PER_A3,
        0.2 * KBAR_TO_EV_PER_A3,
        0.3 * KBAR_TO_EV_PER_A3,
        0.2 * KBAR_TO_EV_PER_A3,
        3.0 * KBAR_TO_EV_PER_A3,
    ]
    assert f1.stress_eV_per_A3 is not None
    assert all(math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12) for a, b in zip(f1.stress_eV_per_A3, expected_stress_1, strict=True))
    assert f2.energy_eV == -10.75
    assert f2.lattice_A[0][0] == 4.1
    assert f2.total_magnetization_muB == 2.5

    checked = wb.call("data_export.validate", manifest_path=result["data"]["manifest_path"]).to_jsonable()
    assert checked["status"] == "ok"
    assert checked["data"]["verified"] is True
    assert checked["data"]["dataset_kind"] == EXTXYZ_DATASET_KIND
    assert checked["data"]["output_checks"][0]["row_count"] == 2


def test_mace_keys_custom_pbc_and_explicit_energy_quantity(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _write_outcar(data, "mace", _clean_two_step_outcar())
    wb, out = _make_wb(tmp_path, data)
    result = wb.call(
        "data_export.export_extxyz",
        workspace_id="ws",
        calculation_path="mace",
        energy_quantity="free_energy_TOTEN_eV",
        energy_key="REF_energy",
        forces_key="REF_forces",
        stress_key="REF_stress",
        pbc="T T F",
        output_path="mace/dataset.extxyz",
    ).to_jsonable()
    assert result["status"] == "ok", result
    text = (out / "mace/dataset.extxyz").read_text(encoding="utf-8")
    assert "Properties=species:S:1:pos:R:3:REF_forces:R:3" in text
    assert "REF_energy=-10.5" in text
    assert "REF_stress=" in text
    assert 'pbc="T T F"' in text

    # Explicit energy quantity missing must not fall back to another energy definition.
    missing_toten = (
        _base_preamble(nions=1, vrhfin=("Cu",), counts=(1,))
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.01, 0.0, 0.0)])
        + "  FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        + "  ---------------------------------------------------\n"
        + "  free  energy   TOTEN  =      ************ eV\n\n"
        + "  energy  without entropy=     -10.40000000  energy(sigma->0) =     -10.45000000\n"
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "missing_toten", missing_toten)
    rejected = wb.call(
        "data_export.export_extxyz",
        workspace_id="ws",
        calculation_path="missing_toten",
        energy_quantity="free_energy_TOTEN_eV",
        output_path="mace/missing_toten.extxyz",
    ).to_jsonable()
    assert rejected["status"] == "invalid"
    assert rejected["errors"][0]["code"] == "CALCULATION_INVALID"
    assert not (out / "mace/missing_toten.extxyz").exists()

    # Selecting sigma->0 still exports when TOTEN alone overflowed, while preserving upstream partial/warning status.
    ok_s0 = wb.call(
        "data_export.export_extxyz",
        workspace_id="ws",
        calculation_path="missing_toten",
        energy_quantity="energy_sigma_to_zero_eV",
        output_path="mace/ok_s0.extxyz",
    ).to_jsonable()
    assert ok_s0["status"] == "partial", ok_s0
    assert ok_s0["data"]["frame_count"] == 1
    assert ok_s0["data"]["manifest"]["extxyz"]["kept_frames"][0]["energy_eV"] == -10.45
    assert ok_s0["warnings"]
    checked_s0 = wb.call("data_export.validate", manifest_path=ok_s0["data"]["manifest_path"]).to_jsonable()
    assert checked_s0["status"] == "ok" and checked_s0["data"]["verified"] is True


def test_curation_gates_filter_dirty_frames_and_keep_partial_status(tmp_path: Path) -> None:
    data = tmp_path / "data"
    outcar = (
        _base_preamble(ispin=2)
        # Frame 1: clean with stress & mag=1.0
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + " number of electron     18.0000000 magnetization      1.0000000\n"
        + "  in kB       1.00000   2.00000   3.00000   0.00000   0.00000   0.00000\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.03, 0.04, 0.0), (0.0, 0.0, 4.0, -0.03, -0.04, 0.0)])
        + _energy_block(-10.5, -10.4, -10.45)
        # Frame 2: electronic not converged + high force + out-of-range mag + missing stress
        + "--------------------------------------- Iteration      2(   1)  ---------------------------------------\n"
        + "  aborting loop because NELM was reached\n"
        + " number of electron     18.0000000 magnetization      4.5000000\n"
        + _force_rows([(0.0, 0.0, 2.0, 2.0, 0.0, 0.0), (0.0, 0.0, 4.0, -2.0, 0.0, 0.0)])
        + _energy_block(-9.0, -8.9, -8.95)
        # Frame 3: force overflow (****)
        + "--------------------------------------- Iteration      3(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + " number of electron     18.0000000 magnetization      1.1000000\n"
        + "  in kB       1.00000   2.00000   3.00000   0.00000   0.00000   0.00000\n"
        + " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        + " -----------------------------------------------------------------------------------\n"
        + "      0.00000      0.00000      2.00000      **********     0.000000     0.000000\n"
        + "      0.00000      0.00000      4.00000        0.000000     0.000000     0.000000\n"
        + " -----------------------------------------------------------------------------------\n"
        + _energy_block(-10.4, -10.3, -10.35)
        # Frame 4: truncated final step (missing force & energy, no general timing)
        + "--------------------------------------- Iteration      4(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + " number of electron     18.0000000 magnetization      1.0000000\n"
    )
    _write_outcar(data, "dirty", outcar)
    wb, _out = _make_wb(tmp_path, data)
    result = wb.call(
        "data_export.export_extxyz",
        workspace_id="ws",
        calculation_path="dirty",
        require_electronic_converged=True,
        require_valid_stress=True,
        exclude_truncated_final_step=True,
        max_force_ev_per_a=0.5,
        min_energy_ev=-12.0,
        max_energy_ev=-10.0,
        min_magnetization_mub=0.5,
        max_magnetization_mub=2.0,
    ).to_jsonable()
    assert result["status"] == "partial", result
    assert result["data"]["frame_count"] == 1
    assert result["data"]["selected_frame_count"] == 4
    assert result["data"]["rejected_frame_count"] == 3
    counts = result["data"]["rejection_counts"]
    assert counts["electronic_not_converged"] == 1
    assert counts["force_exceeds_max"] == 1
    assert counts["energy_out_of_range"] == 1
    assert counts["magnetization_out_of_range"] == 1
    assert counts["stress_invalid_or_missing"] == 2
    assert counts["forces_invalid"] == 2
    assert counts["truncated_final_step"] == 1
    assert any("Filtered out 3 of 4" in w for w in result["warnings"])

    checked = wb.call("data_export.validate", manifest_path=result["data"]["manifest_path"]).to_jsonable()
    assert checked["status"] == "ok"
    assert checked["data"]["verified"] is True
    assert checked["data"]["status"] == "partial"


def test_multiblock_pagination_for_large_supercell(tmp_path: Path) -> None:
    n_atoms = 135
    data = tmp_path / "data"
    rows_1 = [(0.1 * i, 0.0, 1.0, 0.01, -0.02, 0.0) for i in range(n_atoms)]
    rows_2 = [(0.1 * i, 0.0, 1.05, 0.02, 0.0, 0.01) for i in range(n_atoms)]
    outcar = (
        _base_preamble(nions=n_atoms, vrhfin=("Cu", "O"), counts=(100, 35))
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows(rows_1)
        + _energy_block(-200.0, -199.5, -199.75)
        + "--------------------------------------- Iteration      2(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows(rows_2)
        + _energy_block(-200.2, -199.7, -199.95)
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "large", outcar)
    wb, _out = _make_wb(tmp_path, data)
    result = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="large").to_jsonable()
    assert result["status"] == "ok", result
    assert result["data"]["frame_count"] == 2
    assert result["data"]["atom_count"] == n_atoms
    checked = wb.call("data_export.validate", manifest_path=result["data"]["manifest_path"]).to_jsonable()
    assert checked["status"] == "ok" and checked["data"]["verified"] is True


def test_unsupported_version_is_partial_and_unverified_species_writes_nothing(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _write_outcar(data, "v544", _clean_two_step_outcar(version="5.4.4.18Apr17-6-g9f103f2a35"))
    wb, out = _make_wb(tmp_path, data)
    v544 = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="v544").to_jsonable()
    assert v544["status"] == "partial", v544
    assert v544["data"]["manifest"]["extxyz"]["vasp_version_status"] == "unsupported"
    assert v544["warnings"]

    no_vrhfin = (
        " vasp.6.5.0 16Dec24 complex\n"
        "   ions per type =              1\n"
        "   NIONS =      1\n"
        "   NSW    =      1    number of steps for IOM\n"
        "   IBRION =      2    ionic relax: 0-MD 1-quasi-New 2-CG\n"
        "   ISPIN  =      1    spin polarized calculation?\n"
        + _lattice_block(4.0, 4.0, 4.0)
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 1.0, 0.0, 0.0, 0.0)])
        + _energy_block(-1.0, -1.0, -1.0)
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "nospecies", no_vrhfin)
    blocked = wb.call(
        "data_export.export_extxyz",
        workspace_id="ws",
        calculation_path="nospecies",
        output_path="should_not_exist/out.extxyz",
    ).to_jsonable()
    assert blocked["status"] == "invalid"
    assert blocked["errors"][0]["code"] == "CALCULATION_INVALID"
    assert not (out / "should_not_exist").exists()


def test_guards_invalid_options_and_existing_targets(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _write_outcar(data, "clean", _clean_two_step_outcar())
    wb, out = _make_wb(tmp_path, data)

    for bad_params in (
        {"start_frame": 3, "end_frame": 1},
        {"min_energy_ev": 1.0, "max_energy_ev": -1.0},
        {"min_magnetization_mub": 2.0, "max_magnetization_mub": 1.0},
        {"max_force_ev_per_a": 0.0},
        {"max_force_ev_per_a": float("nan")},
        {"output_path": "../escape.extxyz"},
    ):
        res = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="clean", **bad_params).to_jsonable()
        assert res["status"] == "invalid", (bad_params, res)

    first = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="clean", output_path="dup/a.extxyz").to_jsonable()
    assert first["status"] == "ok"
    dup = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="clean", output_path="dup/a.extxyz").to_jsonable()
    assert dup["status"] == "invalid"
    assert dup["errors"][0]["code"] == "OUTPUT_EXISTS"

    # Existing manifest alone also blocks export.
    (out / "dup/b.extxyz.manifest.json").write_text("{}", encoding="utf-8")
    dup_m = wb.call("data_export.export_extxyz", workspace_id="ws", calculation_path="clean", output_path="dup/b.extxyz").to_jsonable()
    assert dup_m["status"] == "invalid"
    assert dup_m["errors"][0]["code"] == "OUTPUT_EXISTS"
    assert not (out / "dup/b.extxyz").exists()


@pytest.mark.parametrize(
    "tamper",
    ["energy", "force", "element", "asymmetric_stress", "delete_frame", "manifest_factor"],
)
def test_validate_catches_semantic_tampering_even_after_rehash(tmp_path: Path, tamper: str) -> None:
    data = tmp_path / "data"
    _write_outcar(data, "clean", _clean_two_step_outcar())
    wb, out = _make_wb(tmp_path, data)
    res = wb.call(
        "data_export.export_extxyz",
        workspace_id="ws",
        calculation_path="clean",
        max_force_ev_per_a=1.0,
        output_path=f"tamper/{tamper}.extxyz",
    ).to_jsonable()
    assert res["status"] == "ok"
    data_rel = res["data"]["output_path"]
    manifest_rel = res["data"]["manifest_path"]
    raw_text = (out / data_rel).read_text(encoding="utf-8")

    if tamper == "manifest_factor":
        manifest_path = out / manifest_rel
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["extxyz"]["stress_conversion"]["factor"] = 0.001
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        checked = wb.call("data_export.validate", manifest_path=manifest_rel).to_jsonable()
        assert checked["status"] == "invalid"
        assert checked["errors"][0]["code"] == "EXPORT_MANIFEST_INVALID"
        return

    if tamper == "energy":
        new_text = raw_text.replace("energy=-10.45", "energy=-9.99", 1)
    elif tamper == "force":
        new_text = raw_text.replace("0.03 0.04 0.0", "1.5 0.0 0.0", 1)
    elif tamper == "element":
        new_text = raw_text.replace("\nCu ", "\nFe ", 1)
    elif tamper == "asymmetric_stress":
        bad_val = repr(99.0 * KBAR_TO_EV_PER_A3)
        old_val = repr(0.1 * KBAR_TO_EV_PER_A3)
        new_text = raw_text.replace(old_val, bad_val, 1)
    else:  # delete_frame
        lines = raw_text.splitlines(keepends=True)
        new_text = "".join(lines[:4])

    assert new_text != raw_text
    _rewrite_manifest_with_data_hash(out, manifest_rel, data_rel, new_text.encode("utf-8"))
    checked = wb.call("data_export.validate", manifest_path=manifest_rel).to_jsonable()
    assert checked["data"]["verified"] is False
    assert checked["status"] == "partial"
