"""Unit and contract tests for vasp.read_ionic_frames (ADR 0027 Increment 1)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from dft_workbench import Workbench
from dft_workbench.core.config import Config


def _make_wb(tmp_path: Path, data_root: Path) -> Workbench:
    home = tmp_path / "home"
    out = tmp_path / "output"
    home.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    cfg_path = home / "config.toml"
    cfg_path.write_text(
        "[security]\n"
        f'output_root = "{out.as_posix()}"\n'
        "\n[plugins]\n"
        'enabled = ["vasp"]\n',
        encoding="utf-8",
    )
    cfg = Config.load(home=home, config_path=cfg_path)
    cfg.set_enabled_plugins(["vasp"])
    wb = Workbench(config=cfg)
    wb.runtime.workspaces.add(name="Ionic Frames", path=data_root, workspace_id="ws")
    return wb


def _lattice_block(a: float, b: float, c: float) -> str:
    return (
        "      direct lattice vectors                 reciprocal lattice vectors\n"
        f"     {a:12.9f}  0.000000000  0.000000000     {1/a:12.9f}  0.000000000  0.000000000\n"
        f"     0.000000000  {b:12.9f}  0.000000000     0.000000000  {1/b:12.9f}  0.000000000\n"
        f"     0.000000000  0.000000000  {c:12.9f}     0.000000000  0.000000000  {1/c:12.9f}\n"
    )


def _force_rows(rows: list[tuple[float, float, float, float, float, float]]) -> str:
    body = "\n".join(
        f"     {px:10.5f}  {py:10.5f}  {pz:10.5f}     {fx:11.6f}  {fy:11.6f}  {fz:11.6f}"
        for px, py, pz, fx, fy, fz in rows
    )
    return (
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        f"{body}\n"
        " -----------------------------------------------------------------------------------\n"
    )


def _energy_block(toten: float, wo: float, s0: float) -> str:
    return (
        "  FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        "  ---------------------------------------------------\n"
        f"  free  energy   TOTEN  =      {toten:12.8f} eV\n\n"
        f"  energy  without entropy=     {wo:12.8f}  energy(sigma->0) =     {s0:12.8f}\n"
    )


def _write_outcar(root: Path, name: str, content: str) -> Path:
    calc = root / name
    calc.mkdir(parents=True, exist_ok=True)
    outcar = calc / "OUTCAR"
    outcar.write_text(content, encoding="utf-8", newline="\n")
    return outcar


def _base_preamble(version: str = "6.5.0 16Dec24", nions: int = 2, ispin: int = 1, nsw: int = 5, ibrion: int = 2,
                   vrhfin: tuple[str, ...] = ("Cu", "O"), counts: tuple[int, ...] = (1, 1)) -> str:
    vrh_lines = "".join(f"   VRHFIN ={el}: s2p4\n" for el in vrhfin)
    ipt = "  ".join(str(c) for c in counts)
    return (
        f" vasp.{version} complex\n"
        f"{vrh_lines}"
        f"   ions per type =              {ipt}\n"
        f"   NIONS =      {nions}\n"
        f"   NSW    =      {nsw}    number of steps for IOM\n"
        f"   IBRION =      {ibrion}    ionic relax: 0-MD 1-quasi-New 2-CG\n"
        f"   ISPIN  =      {ispin}    spin polarized calculation?\n"
        + _lattice_block(4.0, 5.0, 10.0)
    )


def test_clean_variable_cell_two_steps_and_site_blocks(tmp_path: Path) -> None:
    data = tmp_path / "data"
    outcar = (
        _base_preamble()
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "--------------------------------------- Iteration      1(   2)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + "  in kB       1.00000   2.00000   3.00000   0.10000   0.20000   0.30000\n"
        + _lattice_block(4.0, 5.0, 10.0)
        + _force_rows([(0.0, 0.0, 2.0, 0.03, 0.04, 0.0), (0.0, 0.0, 4.0, -0.03, -0.04, 0.0)])
        + _energy_block(-10.5, -10.4, -10.45)
        + "--------------------------------------- Iteration      2(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + "  in kB      -0.50000   0.00000   0.50000   0.00000   0.00000   0.00000\n"
        + _lattice_block(4.1, 5.0, 10.0)
        + _force_rows([(0.0, 0.0, 2.01, 0.0, 0.0, 0.01), (0.0, 0.0, 3.99, 0.0, 0.0, -0.01)])
        + _energy_block(-10.8, -10.7, -10.75)
        + " reached required accuracy - stopping structural energy minimisation\n"
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "clean", outcar)
    wb = _make_wb(tmp_path, data)

    compact = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="clean").to_jsonable()
    assert compact["status"] == "ok"
    assert compact["warnings"] == []
    assert compact["data"]["layout_version"] == "ionic-frames-1"
    assert compact["data"]["vasp_version"] == "6.5.0"
    assert compact["data"]["vasp_version_status"] == "observed_supported"
    assert compact["data"]["variable_cell"] is True
    assert compact["data"]["species_verified"] is True
    assert compact["data"]["frame_count"] == 2
    assert compact["data"]["dirty_frame_count"] == 0
    assert compact["data"]["stress_convention"] == "vasp_outcar_raw_in_kB_xx_yy_zz_xy_yz_zx"
    row1, row2 = compact["data"]["rows"]
    assert row1["scf_steps"] == 2
    assert row1["electronic_converged"] is True
    assert math.isclose(row1["volume_A3"], 200.0, abs_tol=1e-9)
    assert math.isclose(row1["max_force_eV_per_A"], 0.05, abs_tol=1e-12)
    assert math.isclose(row1["rms_force_eV_per_A"], 0.05, abs_tol=1e-12)
    assert row1["stress_kbar"] == [1.0, 2.0, 3.0, 0.1, 0.2, 0.3]
    assert row1["dirty_reasons"] == []
    assert math.isclose(row2["volume_A3"], 205.0, abs_tol=1e-9)
    assert row2["energy_sigma_to_zero_eV"] == -10.75
    assert "positions_cartesian_A" not in row1

    full = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="clean", include_sites=True).to_jsonable()
    assert full["status"] == "ok"
    f1 = full["data"]["rows"][0]
    assert f1["elements"] == ["Cu", "O"]
    assert f1["site_indices"] == [1, 2]
    assert f1["positions_cartesian_A"] == [[0.0, 0.0, 2.0], [0.0, 0.0, 4.0]]
    assert f1["forces_eV_per_A"] == [[0.03, 0.04, 0.0], [-0.03, -0.04, 0.0]]

    # Cache isolation: mutating returned nested lists must not corrupt subsequent calls
    f1["forces_eV_per_A"][0][0] = 999.0
    full2 = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="clean", include_sites=True).to_jsonable()
    assert full2["data"]["rows"][0]["forces_eV_per_A"][0][0] == 0.03


def test_spin_collinear_and_spinor_magnetization(tmp_path: Path) -> None:
    data = tmp_path / "data"
    collinear = (
        _base_preamble(ispin=2)
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  number of electron     17.0000000 magnetization       1.2500000\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.0, 0.0, 0.0), (0.0, 0.0, 4.0, 0.0, 0.0, 0.0)])
        + _energy_block(-10.0, -10.0, -10.0)
        + " General timing and accounting informations for this job:\n"
    )
    spinor = (
        _base_preamble(ispin=2)
        + "   LSORBIT =      T    spin-orbit coupling\n"
        + "   LNONCOLLINEAR =      T\n"
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  number of electron     17.0000000 magnetization       0.1000000  0.2000000  0.3000000\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.0, 0.0, 0.0), (0.0, 0.0, 4.0, 0.0, 0.0, 0.0)])
        + _energy_block(-10.0, -10.0, -10.0)
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "collinear", collinear)
    _write_outcar(data, "spinor", spinor)
    wb = _make_wb(tmp_path, data)

    r_col = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="collinear").to_jsonable()["data"]["rows"][0]
    assert r_col["total_magnetization_muB"] == 1.25
    assert r_col["total_magnetization_vector_muB"] is None
    assert r_col["number_of_electron"] == 17.0

    r_sp = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="spinor").to_jsonable()["data"]["rows"][0]
    assert r_sp["total_magnetization_muB"] is None
    assert r_sp["total_magnetization_vector_muB"] == [0.1, 0.2, 0.3]

    # Multi-step collinear OUTCAR must preserve step 1's magnetization before Iteration 2 clears the accumulator.
    collinear_two = (
        _base_preamble(ispin=2)
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  number of electron     17.0000000 magnetization       1.2500000\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.0, 0.0, 0.0), (0.0, 0.0, 4.0, 0.0, 0.0, 0.0)])
        + _energy_block(-10.0, -10.0, -10.0)
        + "--------------------------------------- Iteration      2(   1)  ---------------------------------------\n"
        + "  number of electron     17.0000000 magnetization       2.5000000\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 2.01, 0.0, 0.0, 0.0), (0.0, 0.0, 3.99, 0.0, 0.0, 0.0)])
        + _energy_block(-10.1, -10.1, -10.1)
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "collinear_two", collinear_two)
    rows_two = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="collinear_two").to_jsonable()["data"]["rows"]
    assert [r["total_magnetization_muB"] for r in rows_two] == [1.25, 2.5]


def test_multiblock_pagination_stride_and_argument_guards(tmp_path: Path) -> None:
    data = tmp_path / "data"
    rows = [(float(i) * 0.1, 0.0, 0.0, 0.001, 0.0, 0.0) for i in range(150)]
    steps = ""
    for k in (1, 2, 3):
        steps += (
            f"--------------------------------------- Iteration      {k}(   1)  ---------------------------------------\n"
            "  aborting loop because EDIFF is reached\n"
            + _force_rows(rows)
            + _energy_block(-10.0 - k, -10.0 - k, -10.0 - k)
        )
    outcar = (
        _base_preamble(nions=150, vrhfin=("Cu",), counts=(150,))
        + steps
        + " General timing and accounting informations for this job:\n"
    )
    _write_outcar(data, "big", outcar)
    wb = _make_wb(tmp_path, data)

    bad = wb.call(
        "vasp.read_ionic_frames",
        workspace_id="ws",
        calculation_path="big",
        include_sites=False,
        site_indices=[1, 2],
    ).to_jsonable()
    assert bad["status"] == "invalid"
    assert bad["errors"][0]["code"] == "ARGUMENT_INVALID"

    p1 = wb.call(
        "vasp.read_ionic_frames",
        workspace_id="ws",
        calculation_path="big",
        start_frame=1,
        end_frame=3,
        stride=2,
        include_sites=True,
        limit=1,
    ).to_jsonable()
    assert p1["status"] == "ok"
    assert p1["data"]["selected_frame_count"] == 2
    assert p1["data"]["blocks_per_frame"] == 2
    assert p1["data"]["total_rows"] == 4
    assert len(p1["data"]["rows"][0]["site_indices"]) == 128
    assert p1["data"]["next_offset"] == 1

    p2 = wb.call(
        "vasp.read_ionic_frames",
        workspace_id="ws",
        calculation_path="big",
        start_frame=1,
        end_frame=3,
        stride=2,
        include_sites=True,
        offset=1,
        limit=3,
        expected_id=p1["data"]["dataset_id"],
    ).to_jsonable()
    assert p2["status"] == "ok"
    assert p2["data"]["rows"][0]["site_offset"] == 128
    assert len(p2["data"]["rows"][0]["site_indices"]) == 22
    assert p2["data"]["rows"][1]["frame_index"] == 3


def test_dirty_reasons_overflow_nelm_mismatch_and_truncation(tmp_path: Path) -> None:
    data = tmp_path / "data"
    dirty_outcar = (
        _base_preamble(version="5.4.4.18 Apr17", vrhfin=("Cu",), counts=(1,))  # mismatch vs nions=2
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because NELM was reached\n"
        + "  in kB     *********   0.00000   0.00000   0.00000   0.00000   0.00000\n"
        + " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        + " -----------------------------------------------------------------------------------\n"
        + "      0.00000      0.00000      2.00000      *********      0.000000      0.000000\n"
        + "      0.00000      0.00000      4.00000       0.000000      0.000000      0.000000\n"
        + " -----------------------------------------------------------------------------------\n"
        + _energy_block(-10.0, -10.0, -10.0)
        + "--------------------------------------- Iteration      2(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.01, 0.0, 0.0)])  # atom count mismatch: 1 != 2
    )
    _write_outcar(data, "dirty", dirty_outcar)
    wb = _make_wb(tmp_path, data)

    res = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="dirty", include_sites=True).to_jsonable()
    assert res["status"] == "partial"
    json.dumps(res, allow_nan=False)
    assert res["data"]["vasp_version"] == "5.4.4.18"
    assert res["data"]["vasp_version_status"] == "unsupported"
    assert res["data"]["species_verified"] is False
    assert res["data"]["run_completed"] is False
    assert res["data"]["truncated_final_step"] is True
    r1, r2 = res["data"]["rows"]
    assert r1["force_valid"] is False and r1["forces_eV_per_A"] is None and r1["positions_cartesian_A"] is None
    assert r1["stress_valid"] is False and r1["stress_kbar"] is None
    assert r1["elements"] is None
    assert {"force_block_overflow", "stress_overflow", "electronic_not_converged", "species_unverified"} <= set(r1["dirty_reasons"])
    assert {"force_atom_count_mismatch", "energy_missing_or_overflow", "species_unverified"} <= set(r2["dirty_reasons"])


def test_invalidated_forces_concatenated_runs_and_potcar_untouched(tmp_path: Path) -> None:
    data = tmp_path / "data"
    invalidated = (
        _base_preamble()
        + "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        + "  aborting loop because EDIFF is reached\n"
        + "  WARNING: stress and forces are not correct\n"
        + "  in kB       1.00000   2.00000   3.00000   0.00000   0.00000   0.00000\n"
        + _force_rows([(0.0, 0.0, 2.0, 0.01, 0.0, 0.0), (0.0, 0.0, 4.0, -0.01, 0.0, 0.0)])
        + _energy_block(-10.0, -10.0, -10.0)
        + " General timing and accounting informations for this job:\n"
    )
    outcar_inv = _write_outcar(data, "inv", invalidated)
    potcar = data / "inv" / "POTCAR"
    potcar.write_text("SECRET_POTCAR_BODY_SENTINEL\n", encoding="utf-8")
    potcar_hash_before = hashlib.sha256(potcar.read_bytes()).hexdigest()
    outcar_hash_before = hashlib.sha256(outcar_inv.read_bytes()).hexdigest()

    concat = invalidated + " vasp.6.5.0 16Dec24\n"
    _write_outcar(data, "concat", concat)

    wb = _make_wb(tmp_path, data)
    res_inv = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="inv", include_sites=True).to_jsonable()
    assert res_inv["status"] == "partial"
    assert res_inv["data"]["force_stress_valid"] is False
    row = res_inv["data"]["rows"][0]
    assert row["force_valid"] is False and row["stress_valid"] is False
    assert row["forces_eV_per_A"] is None and row["stress_kbar"] is None
    assert "force_stress_invalidated" in row["dirty_reasons"]
    assert "SECRET_POTCAR_BODY_SENTINEL" not in json.dumps(res_inv)
    assert hashlib.sha256(potcar.read_bytes()).hexdigest() == potcar_hash_before
    assert hashlib.sha256(outcar_inv.read_bytes()).hexdigest() == outcar_hash_before

    res_cat = wb.call("vasp.read_ionic_frames", workspace_id="ws", calculation_path="concat").to_jsonable()
    assert res_cat["status"] == "invalid"
    assert res_cat["errors"][0]["details"]["reason"] == "frames_multiple_runs"
