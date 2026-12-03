from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.plugins.electronic_structure.services import ElectronicStructureService

DEFAULT_ORBITALS = ["s", "py", "pz", "px", "dxy", "dyz", "dz2", "dxz", "dx2-y2"]
LATTICE = "3 0 0\n0 3 0\n0 0 3"
POSCAR = f"GaAs\n1\n{LATTICE}\nGa As\n1 1\nDirect\n0 0 0\n.5 .5 .5\n"


def _write_calculation(
    root: Path,
    *,
    kpoints: list[tuple[float, float, float]] | None = None,
    states: dict[int, list[tuple[float, float]]] | None = None,
    ispin: int = 1,
    orbitals: list[str] | None = None,
    density: Any = None,
    fermi: float = 0.0,
    line_segments: list[tuple[tuple[float, float, float], tuple[float, float, float], str, str, int]] | None = None,
    include_projection: bool = True,
) -> Path:
    calc = root / "calc"
    calc.mkdir(parents=True, exist_ok=True)
    energies = [-2.0, -1.0, 0.0, 1.0, 2.0]
    orbitals = list(DEFAULT_ORBITALS if orbitals is None else orbitals)
    kpoints = kpoints or [(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.5, 0.0)]
    if states is None:
        states = {k: [(-1.0, 1.0), (1.0, 0.0)] for k in range(1, len(kpoints) + 1)}
    (calc / "POSCAR").write_text(POSCAR, encoding="utf-8")
    (calc / "INCAR").write_text(
        f"ISPIN = {ispin}\nLORBIT = 11\nENCUT = 520\nGGA = PE\nNELECT = 8\n"
        "ICHARG = 2\nISMEAR = 0\nSIGMA = 0.05\nNSW = 0\nIBRION = -1\n",
        encoding="utf-8",
    )

    dos_lines = ["2 2 1", "GaAs", "header", "header", "header", f"2 -2 {len(energies)} {fermi:.12f}"]
    for index, energy in enumerate(energies):
        total = 1.0 + index
        if ispin == 1:
            dos_lines.append(f"{energy:g} {total:g} {index:g}")
        else:
            dos_lines.append(f"{energy:g} {total:g} {index:g} {total + 0.5:g} {index + 0.5:g}")
    if include_projection:
        for site in (1, 2):
            dos_lines.append(f"2 -2 {len(energies)} {fermi:.12f}")
            for index, energy in enumerate(energies):
                values = [
                    float(density(site, energy, orbital) if density else (site + index + channel + 1) / 10)
                    for channel, orbital in enumerate(orbitals)
                ]
                if ispin == 1:
                    channels = values
                else:
                    channels = [value for item in values for value in (item, item + 0.01)]
                dos_lines.append(" ".join([f"{energy:g}", *(f"{value:.12g}" for value in channels)]))
            if site == 1:
                dos_lines.append("")
    (calc / "DOSCAR").write_text("\n".join(dos_lines) + "\n", encoding="utf-8")

    eigen_lines = [f"8 8 1 {ispin}", "1", "1", "1", "1", f"8 {len(kpoints)} {len(next(iter(states.values())))}"]
    for k_index, coordinate in enumerate(kpoints, start=1):
        eigen_lines.extend(["", " ".join([*(f"{value:g}" for value in coordinate), "0"])])
        for band_index, (energy, occupation) in enumerate(states[k_index], start=1):
            if ispin == 1:
                eigen_lines.append(f"{band_index} {energy:.12g} {occupation:.12g}")
            else:
                down_energy = energy + 0.1
                down_occupation = occupation
                eigen_lines.append(f"{band_index} {energy:.12g} {down_energy:.12g} {occupation:.12g} {down_occupation:.12g}")
    (calc / "EIGENVAL").write_text("\n".join(eigen_lines) + "\n", encoding="utf-8")

    procar_lines = ["PROCAR lm decomposed", f"# of k-points: {len(kpoints)} # of bands: {len(next(iter(states.values())))} # of ions: 2"]
    for spin_index in range(1, ispin + 1):
        if ispin == 2:
            procar_lines.append(f"spin component {spin_index}")
        for k_index, coordinate in enumerate(kpoints, start=1):
            procar_lines.append(
                f"k-point {k_index} : {' '.join(f'{value:g}' for value in coordinate)} weight = 0"
            )
            for band_index, (energy, occupation) in enumerate(states[k_index], start=1):
                actual_energy = energy if spin_index == 1 else energy + 0.1
                actual_occupation = 2 * occupation if ispin == 1 else occupation
                procar_lines.extend([
                    f"band {band_index} # energy {actual_energy:.12g} # occ. {actual_occupation:.12g}",
                    "", f"ion {' '.join(orbitals)} tot",
                ])
                orbital_totals = [0.0] * len(orbitals)
                for site in (1, 2):
                    weights = [0.01 * (site + band_index + k_index + spin_index + orbital_index) for orbital_index in range(len(orbitals))]
                    orbital_totals = [left + right for left, right in zip(orbital_totals, weights, strict=True)]
                    procar_lines.append(f"{site} " + " ".join([*(f"{value:.8g}" for value in weights), f"{sum(weights):.8g}"]))
                procar_lines.append("tot " + " ".join([*(f"{value:.8g}" for value in orbital_totals), f"{sum(orbital_totals):.8g}"]))
    (calc / "PROCAR").write_text("\n".join(procar_lines) + "\n", encoding="utf-8")

    if line_segments is None:
        line_segments = [((0.0, 0.0, 0.0), (0.5, 0.0, 0.0), "G", "X", 2),
                         ((0.5, 0.0, 0.0), (0.5, 0.5, 0.0), "X", "M", 2)]
    kpoints_lines = ["Band path", str(line_segments[0][4]), "Line-mode", "Reciprocal"]
    for segment_index, (start, end, start_label, end_label, _count) in enumerate(line_segments):
        if segment_index:
            kpoints_lines.append("")
        kpoints_lines.append(" ".join([*(f"{value:g}" for value in start), f"! {start_label}"]))
        kpoints_lines.append(" ".join([*(f"{value:g}" for value in end), f"! {end_label}"]))
    (calc / "KPOINTS").write_text("\n".join(kpoints_lines) + "\n", encoding="utf-8")
    (calc / "OUTCAR").write_text(
        f" vasp.6.5.0 15Apr\nNIONS = 2\nISPIN = {ispin}\nNELECT = 8\nENCUT = 520\nGGA = PE\n"
        "ICHARG = 2\nISMEAR = 0\nSIGMA = 0.05\nNSW = 0\nIBRION = -1\n"
        f"E-fermi : {fermi:.12f} XC(G=0):\nEDIFF is reached\nreached required accuracy\n"
        "General timing and accounting informations for this job:\n", encoding="utf-8",
    )
    (calc / "vasprun.xml").write_text(
        '<?xml version="1.0"?><modeling><generator><i name="version">6.5.0</i></generator>'
        f'<parameters><separator><i name="ISPIN">{ispin}</i><i name="NELECT">8</i><i name="ENCUT">520</i>'
        '<i name="GGA">PE</i><i name="ICHARG">2</i><i name="ISMEAR">0</i><i name="SIGMA">0.05</i>'
        '<i name="NSW">0</i><i name="IBRION">-1</i></separator></parameters>'
        f'<dos><i name="efermi">{fermi:.12f}</i></dos><i name="converged_electronic">true</i></modeling>',
        encoding="utf-8",
    )
    return calc


def _workbench(config: Config, calc: Path, *, plugins: list[str] | None = None) -> Workbench:
    config.set_enabled_plugins(plugins or ["vasp", "data_export", "electronic_structure"])
    workbench = Workbench(config)
    if any(item.workspace_id == "synthetic" for item in workbench.runtime.workspaces.list()):
        workbench.runtime.workspaces.remove("synthetic")
    workbench.runtime.workspaces.add(name="synthetic", workspace_id="synthetic", path=calc)
    return workbench


def _write_scf(calc: Path, *, fermi: float = 0.25, icharg: int | None = 2) -> Path:
    scf = calc / "scf"
    scf.mkdir(exist_ok=True)
    (scf / "POSCAR").write_text(POSCAR, encoding="utf-8")
    extra = "" if icharg is None else f"ICHARG = {icharg}\n"
    (scf / "INCAR").write_text(
        "ISPIN = 1\nENCUT = 520\nGGA = PE\nNELECT = 8\nNSW = 0\nIBRION = -1\n" + extra,
        encoding="utf-8",
    )
    (scf / "KPOINTS").write_text("Regular mesh\n0\nGamma\n4 4 4\n0 0 0\n", encoding="utf-8")
    execution_icharg = "" if icharg is None else f"ICHARG = {icharg}\n"
    (scf / "OUTCAR").write_text(
        (
            " vasp.6.5.0 15Apr\nNIONS = 2\nISPIN = 1\nNELECT = 8\nENCUT = 520\nGGA = PE\n"
            + execution_icharg
            + "NSW = 0\nIBRION = -1\n"
            + f"E-fermi : {fermi:.12g} XC(G=0):\nEDIFF is reached\nreached required accuracy\n"
            + "General timing and accounting informations for this job:\n"
        ),
        encoding="utf-8",
    )
    return scf


def test_dos_pdos_spin_windows_and_selector_validation(config: Config, tmp_path: Path) -> None:
    calc = _write_calculation(tmp_path, ispin=2)
    workbench = _workbench(config, calc)
    total = workbench.call("electronic_structure.dos", workspace_id="synthetic", energy_reference="file", limit=256)
    assert total.status.value == "ok", total.to_jsonable()
    assert total.data["total_rows"] == 10
    assert {row["spin"] for row in total.data["rows"]} == {"up", "down"}

    summed = workbench.call("electronic_structure.dos", workspace_id="synthetic", energy_reference="file", spin="sum", limit=256)
    assert summed.status.value == "ok", summed.to_jsonable()
    assert summed.data["rows"][0]["dos_states_per_eV"] == total.data["rows"][0]["dos_states_per_eV"] + total.data["rows"][1]["dos_states_per_eV"]

    pdos = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", kind="pdos", energy_reference="file",
        elements=["Ga"], atom_indices=[1, 2], orbitals=["p"], group_by="element", limit=256,
    )
    assert pdos.status.value == "ok", pdos.to_jsonable()
    assert pdos.data["analysis"]["groups"][0]["atom_indices"] == [1]
    assert {row["spin"] for row in pdos.data["rows"]} == {"up", "down"}
    assert len(pdos.data["rows"]) == 5 * 2

    window = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", energy_reference="file", e_min=-1, e_max=1,
    )
    assert window.status.value == "ok", window.to_jsonable()
    assert {row["energy_raw_eV"] for row in window.data["rows"]} == {-1.0, 0.0, 1.0}
    overlap = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", kind="pdos", orbitals=["p", "px"],
    )
    assert overlap.status.value == "invalid"
    td_selector = workbench.call("electronic_structure.dos", workspace_id="synthetic", elements=["Ga"])
    assert td_selector.status.value == "invalid"
    spin_invalid = workbench.call("electronic_structure.dos", workspace_id="synthetic", spin="up")
    assert spin_invalid.status.value == "ok"


def test_d_band_center_uses_closed_form_oracle_and_preserves_missing_reasons(config: Config, tmp_path: Path) -> None:
    def linear_density(site: int, energy: float, orbital: str) -> float:
        if site == 1:
            return 0.0
        if orbital in {"dxy", "dyz", "dz2", "dxz", "dx2-y2"}:
            return (3.0 + energy) / 5.0
        return 0.0

    calc = _write_calculation(tmp_path, density=linear_density)
    result = _workbench(config, calc).call(
        "electronic_structure.d_band_center", workspace_id="synthetic", e_min=-1, e_max=1,
        energy_reference="file", group_by="atom", limit=128,
    )
    assert result.status.value == "partial", result.to_jsonable()
    by_group = {row["group_id"]: row for row in result.data["rows"]}
    ga = by_group["g0001"]
    ars = by_group["g0002"]
    assert ga["center_eV"] is None and ga["reason"] == "zero_weight"
    # Independent closed-form oracle for rho(E)=3+E on [-1, 1]:
    # M0 = integral(3+E)dE = 6; M1 = integral(E(3+E))dE = 2/3.
    assert math.isclose(ars["integral_states"], 6.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ars["moment_eV_states"], 2.0 / 3.0, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ars["center_eV"], 1.0 / 9.0, rel_tol=0.0, abs_tol=1e-12)
    assert ars["sample_count"] == 3 and ars["interval_count"] == 2

    missing_calc = _write_calculation(tmp_path / "missing", orbitals=["s", "px", "py", "pz"])
    missing = _workbench(config, missing_calc).call(
        "electronic_structure.d_band_center", workspace_id="synthetic", e_min=-1, e_max=1,
        energy_reference="file",
    )
    assert missing.status.value == "unknown", missing.to_jsonable()
    assert missing.data["rows"][0]["center_eV"] is None
    assert missing.data["rows"][0]["reason"] == "missing_d_orbitals"

    negative_calc = _write_calculation(
        tmp_path / "negative", density=lambda site, energy, orbital: -0.1 if site == 1 and orbital.startswith("d") else 0.0,
    )
    negative = _workbench(config, negative_calc).call(
        "electronic_structure.d_band_center", workspace_id="synthetic", elements=["Ga"],
        e_min=-1, e_max=1, energy_reference="file",
    )
    assert negative.data["rows"][0]["center_eV"] is None
    assert negative.data["rows"][0]["reason"] == "negative_density"
    invalid_window = _workbench(config, calc).call(
        "electronic_structure.d_band_center", workspace_id="synthetic", e_min=-3, e_max=1,
        energy_reference="file",
    )
    assert invalid_window.status.value == "invalid"


def test_scf_fermi_requires_proven_self_consistent_icharg(config: Config, tmp_path: Path) -> None:
    calc = _write_calculation(tmp_path)
    _write_scf(calc, fermi=0.25)
    workbench = _workbench(config, calc)
    result = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", calculation_path=".",
        energy_reference="scf_fermi", scf_path="scf", limit=256,
    )
    assert result.status.value == "ok", result.to_jsonable()
    assert result.data["analysis"]["energy_reference"]["value_eV"] == 0.25
    assert result.data["rows"][0]["energy_eV"] == -2.25
    assert {item["role"] for item in result.data["source_files"]} >= {"OUTCAR", "DOSCAR"}
    assert not any(item["role"] == "DOSCAR" and item["relative_path"].startswith("scf/") for item in result.data["source_files"])

    _write_scf(calc, fermi=0.25, icharg=2)
    scf_outcar = calc / "scf" / "OUTCAR"
    scf_outcar.write_text(scf_outcar.read_text(encoding="utf-8").replace("ICHARG = 2\n", ""), encoding="utf-8")
    incar_only_icharg = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", calculation_path=".",
        energy_reference="scf_fermi", scf_path="scf", limit=256,
    )
    assert incar_only_icharg.status.value != "ok"
    assert incar_only_icharg.data["analysis"]["energy_reference"]["compatibility"] == {
        "status": "unknown", "reason": "scf_icharg_unknown",
    }

    _write_scf(calc, fermi=0.25, icharg=11)
    rejected = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", calculation_path=".",
        energy_reference="scf_fermi", scf_path="scf", limit=256,
    )
    assert rejected.status.value == "invalid"
    assert rejected.errors[0].details["reason"] == "fixed_charge_reference"

    _write_scf(calc, fermi=0.25, icharg=10)
    rejected_10 = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", calculation_path=".",
        energy_reference="scf_fermi", scf_path="scf", limit=256,
    )
    assert rejected_10.status.value == "invalid"
    assert rejected_10.errors[0].details["reason"] == "fixed_charge_reference"

    _write_scf(calc, fermi=0.25, icharg=None)
    unknown_icharg = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", calculation_path=".",
        energy_reference="scf_fermi", scf_path="scf", limit=256,
    )
    assert unknown_icharg.status.value != "ok"
    assert unknown_icharg.data["analysis"]["energy_reference"]["value_eV"] is None
    assert unknown_icharg.data["analysis"]["energy_reference"]["compatibility"] == {
        "status": "unknown", "reason": "scf_icharg_unknown",
    }

    _write_scf(calc, fermi=0.25, icharg=2)
    scf_outcar = calc / "scf" / "OUTCAR"
    scf_outcar.write_text(scf_outcar.read_text(encoding="utf-8").replace("ICHARG = 2", "ICHARG = 10"), encoding="utf-8")
    conflict = workbench.call(
        "electronic_structure.dos", workspace_id="synthetic", calculation_path=".",
        energy_reference="scf_fermi", scf_path="scf", limit=256,
    )
    assert conflict.status.value == "invalid"
    assert conflict.errors[0].details["reason"] == "scf_icharg_evidence_conflict"


@pytest.mark.parametrize(
    ("header", "status", "reason"),
    [
        (" vasp.6.4.2 20Jul23\n", "ok", None),
        (" vasp.6.4.3 19Mar24\n", "invalid", "vasp_version_mismatch"),
        ("", "unknown", "vasp_version_unverified"),
    ],
)
def test_scf_fermi_requires_matching_supported_versions(
    config: Config, tmp_path: Path, header: str, status: str, reason: str | None
) -> None:
    calc = _write_calculation(tmp_path)
    for filename in ("OUTCAR", "vasprun.xml"):
        path = calc / filename
        path.write_text(path.read_text(encoding="utf-8").replace("6.5.0", "6.4.2"), encoding="utf-8")
    outcar = _write_scf(calc, fermi=0.25) / "OUTCAR"
    outcar.write_text(header + outcar.read_text(encoding="utf-8").split("\n", 1)[1], encoding="utf-8")

    result = _workbench(config, calc).call(
        "electronic_structure.dos", workspace_id="synthetic", scf_path="scf", energy_reference="scf_fermi"
    )

    assert result.status.value == status, result.to_jsonable()
    if status == "invalid":
        assert result.errors[0].details["reason"] == reason
    else:
        reference = result.data["analysis"]["energy_reference"]
        assert reference["compatibility"]["reason"] == reason
        assert reference["value_eV"] == (0.25 if status == "ok" else None)


def test_fermi_observations_use_their_printed_resolution() -> None:
    context = {
        "source_files": [
            {"role": "OUTCAR", "relative_path": "calc/OUTCAR", "sha256": "a" * 64},
            {"role": "vasprun.xml", "relative_path": "calc/vasprun.xml", "sha256": "b" * 64},
        ],
        "electronic_fermi_observations": [
            {"source": "OUTCAR", "energy_eV": 2.3219, "resolution_eV": 1e-4},
            {"source": "vasprun.xml", "energy_eV": 2.32188673, "resolution_eV": 1e-8},
        ],
    }
    dos = {
        "fermi_energy_eV": 2.32188673,
        "fermi_resolution_eV": 1e-8,
        "source_files": [{"role": "DOSCAR", "relative_path": "calc/DOSCAR", "sha256": "c" * 64}],
    }
    value, metadata, reason = ElectronicStructureService._fermi(context, dos)
    assert reason is None
    assert value == 2.32188673
    assert metadata["observations"][0]["resolution_eV"] == 1e-8

    context["electronic_fermi_observations"][1]["energy_eV"] = 2.3221
    value, _metadata, reason = ElectronicStructureService._fermi(context, dos)
    assert value is None
    assert reason == "conflicting_fermi_observations"


def test_line_bands_keep_segment_endpoints_and_sampled_path_gap_semantics(config: Config, tmp_path: Path) -> None:
    coords = [(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.5, 0.0)]
    indirect_states = {
        1: [(-0.1, 1.0), (1.0, 0.0)],
        2: [(-0.5, 1.0), (0.3, 0.0)],
        3: [(-0.5, 1.0), (0.3, 0.0)],
        4: [(-0.5, 1.0), (0.1, 0.0)],
    }
    calc = _write_calculation(tmp_path, kpoints=coords, states=indirect_states)
    workbench = _workbench(config, calc)
    bands = workbench.call("electronic_structure.bands", workspace_id="synthetic", energy_reference="file", limit=256)
    assert bands.status.value == "ok", bands.to_jsonable()
    rows = bands.data["rows"]
    assert len(rows) == 8
    path_by_k = {row["k_index"]: row for row in rows if row["band_index"] == 1}
    assert path_by_k[2]["distance_inv_A"] == path_by_k[3]["distance_inv_A"]
    assert math.isclose(path_by_k[2]["distance_inv_A"], math.pi / 3, abs_tol=1e-12)
    assert math.isclose(path_by_k[4]["distance_inv_A"], 2 * math.pi / 3, abs_tol=1e-12)
    assert bands.data["analysis"]["segments"][0]["start"]["label"] == "G"

    gap = workbench.call("electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file")
    assert gap.status.value == "ok", gap.to_jsonable()
    assert gap.data["band_gap"]["scope"] == "sampled_path"
    assert gap.data["band_gap"]["directness"] == "indirect"
    assert math.isclose(gap.data["band_gap"]["band_gap_eV"], 0.2, abs_tol=1e-12)
    assert math.isclose(gap.data["band_gap"]["minimum_direct_gap_eV"], 0.6, abs_tol=1e-12)
    assert gap.data["band_gap"]["occupation_counts"] == {
        "occupied": 4, "empty": 4, "partial": 0, "thermal_tail": 0,
    }
    assert gap.data["band_gap"]["smearing_evidence"]["ISMEAR"] == {
        "requested": 0, "reported": 0, "source_agreement": "agree",
    }
    assert gap.data["band_gap"]["smearing_evidence"]["SIGMA"] == {
        "requested": 0.05, "reported": 0.05, "source_agreement": "agree",
    }

    projected = workbench.call(
        "electronic_structure.bands", workspace_id="synthetic", energy_reference="file",
        with_projections=True, elements=["Ga"], orbitals=["s", "d"], limit=256,
    )
    assert projected.status.value == "ok", projected.to_jsonable()
    assert all(row["projection_weight"] is not None for row in projected.data["rows"])
    assert any(item["role"] == "PROCAR" for item in projected.data["source_files"])


def test_band_gap_requires_consistent_occupancy_counts_and_fermi_partition(
    config: Config, tmp_path: Path,
) -> None:
    kpoints = [(0.0, 0.0, 0.0), (0.5, 0.0, 0.0)]
    crossing_states = {
        1: [(-1.0, 1.0), (-0.1, 1.0), (1.0, 0.0)],
        2: [(-1.0, 1.0), (0.1, 0.0), (1.0, 0.0)],
    }
    crossing_calc = _write_calculation(
        tmp_path / "crossing", kpoints=kpoints, states=crossing_states,
        line_segments=[((0.0, 0.0, 0.0), (0.5, 0.0, 0.0), "G", "X", 2)],
    )
    crossing = _workbench(config, crossing_calc).call(
        "electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file",
    )
    assert crossing.status.value == "unknown", crossing.to_jsonable()
    crossing_gap = crossing.data["band_gap"]
    assert crossing_gap["band_gap_eV"] is None and crossing_gap["directness"] == "unknown"
    assert crossing_gap["per_spin"]["sum"]["occupied_band_counts_consistent"] is False
    assert crossing_gap["metal_on_path"] is True

    partition_states = {
        1: [(-1.0, 1.0), (-0.5, 0.0)],
        2: [(-1.0, 1.0), (-0.25, 0.0)],
    }
    partition_calc = _write_calculation(
        tmp_path / "partition", kpoints=kpoints, states=partition_states,
        line_segments=[((0.0, 0.0, 0.0), (0.5, 0.0, 0.0), "G", "X", 2)],
    )
    partition = _workbench(config, partition_calc).call(
        "electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file",
    )
    assert partition.status.value == "unknown", partition.to_jsonable()
    assert partition.data["band_gap"]["band_gap_eV"] is None
    assert partition.data["band_gap"]["per_spin"]["sum"]["fermi_partition_consistent"] is False
    assert "fermi_partition_inconsistent" in partition.data["band_gap"]["reasons"]


def test_band_gap_missing_fermi_and_out_of_range_eigenval_occupancy(config: Config, tmp_path: Path) -> None:
    calc = _write_calculation(tmp_path / "missing-fermi")
    (calc / "DOSCAR").unlink()
    outcar = calc / "OUTCAR"
    outcar.write_text(re.sub(r"^E-fermi : .* XC\(G=0\):\n", "", outcar.read_text(encoding="utf-8"), flags=re.M), encoding="utf-8")
    xml = calc / "vasprun.xml"
    xml.write_text(re.sub(r'<i name="efermi">[^<]+</i>', "", xml.read_text(encoding="utf-8")), encoding="utf-8")
    missing = _workbench(config, calc).call(
        "electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file",
    )
    assert missing.status.value == "unknown", missing.to_jsonable()
    assert missing.data["band_gap"]["band_gap_eV"] is None
    assert missing.data["band_gap"]["directness"] == "unknown"
    assert missing.data["band_gap"]["fermi_partition_consistent"] is None
    assert missing.data["band_gap"]["metal_on_path"] is None

    invalid_calc = _write_calculation(tmp_path / "invalid-occupation", states={
        1: [(-1.0, 1.000002), (1.0, 0.0)],
        2: [(-1.0, 1.0), (1.0, 0.0)],
        3: [(-1.0, 1.0), (1.0, 0.0)],
        4: [(-1.0, 1.0), (1.0, 0.0)],
    })
    invalid_occupation = _workbench(config, invalid_calc).call(
        "electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file",
    )
    assert invalid_occupation.status.value == "invalid"
    assert invalid_occupation.errors[0].details["reason"] == "unsupported_layout"


def test_band_gap_large_path_returns_bounded_scalar_summary(config: Config, tmp_path: Path) -> None:
    kpoint_count = 8000
    kpoints = [(index / (kpoint_count - 1), 0.0, 0.0) for index in range(kpoint_count)]
    states = {index: [(-1.0, 1.0), (1.0, 0.0)] for index in range(1, kpoint_count + 1)}
    calc = _write_calculation(
        tmp_path / "large-path",
        kpoints=kpoints,
        states=states,
        line_segments=[((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), "G", "X", kpoint_count)],
        include_projection=False,
    )
    result = _workbench(config, calc).call(
        "electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file",
    )
    assert result.status.value == "ok", result.to_jsonable()
    summary = result.data["band_gap"]["per_spin"]["sum"]["occupied_band_count_by_k"]
    assert summary["k_point_count"] == kpoint_count
    assert summary["min"] == summary["max"] == 1
    assert summary["distinct_counts"] == [1]
    assert summary["inconsistent_count"] == 0
    assert summary["truncated"] is True
    serialized = json.dumps(result.to_jsonable(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert len(serialized) < 192 * 1024


def test_band_gap_and_d_band_center_are_untrusted_for_nonconvergence_and_md(
    config: Config, tmp_path: Path,
) -> None:
    calc = _write_calculation(tmp_path / "nonconverged")
    outcar = calc / "OUTCAR"
    outcar.write_text(outcar.read_text(encoding="utf-8").replace(
        "EDIFF is reached", "aborting loop because NELM was reached",
    ), encoding="utf-8")
    xml = calc / "vasprun.xml"
    xml.write_text(xml.read_text(encoding="utf-8").replace(
        '<i name="converged_electronic">true</i>', '<i name="converged_electronic">false</i>',
    ), encoding="utf-8")
    workbench = _workbench(config, calc)
    raw = workbench.call("vasp.read_eigenval", workspace_id="synthetic", view="states", limit=4)
    assert raw.status.value == "ok", raw.to_jsonable()
    gap = workbench.call("electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file")
    assert gap.status.value == "unknown", gap.to_jsonable()
    assert gap.data["band_gap"]["trust_reason"] == "electronic_not_converged"
    assert gap.data["band_gap"]["band_gap_eV"] is None
    center = workbench.call(
        "electronic_structure.d_band_center", workspace_id="synthetic", energy_reference="file",
        e_min=-1.0, e_max=1.0,
    )
    assert center.status.value == "unknown", center.to_jsonable()
    assert "electronic_not_converged" in center.data["analysis"]["reasons"]

    md_calc = _write_calculation(tmp_path / "md")
    for name in ("INCAR", "OUTCAR"):
        path = md_calc / name
        body = path.read_text(encoding="utf-8").replace("NSW = 0", "NSW = 10").replace("IBRION = -1", "IBRION = 0")
        path.write_text(body, encoding="utf-8")
    md_xml = md_calc / "vasprun.xml"
    md_xml.write_text(md_xml.read_text(encoding="utf-8").replace(
        '<i name="NSW">0</i>', '<i name="NSW">10</i>',
    ).replace('<i name="IBRION">-1</i>', '<i name="IBRION">0</i>'), encoding="utf-8")
    md = _workbench(config, md_calc).call(
        "electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file",
    )
    assert md.status.value == "unknown", md.to_jsonable()
    assert md.data["band_gap"]["trust_reason"] == "md_predicted_eigenvalues"


def test_band_edge_directness_uses_all_degenerate_positions_before_truncation(config: Config, tmp_path: Path) -> None:
    kcoords = [(index / 9, 0.0, 0.0) for index in range(10)]
    states = {
        index: [(-1.0, 1.0), (1.0 if index < 10 else 2.0, 0.0)]
        for index in range(1, 11)
    }
    states[10][1] = (1.0, 0.0)
    calc = _write_calculation(
        tmp_path, kpoints=kcoords, states=states,
        line_segments=[((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), "G", "X", 10)],
    )
    result = _workbench(config, calc).call("electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file")
    assert result.status.value == "ok", result.to_jsonable()
    gap = result.data["band_gap"]
    assert gap["vbm"]["count"] == 10 and gap["vbm"]["truncated"] is True
    assert gap["directness"] == "direct"


def test_spin_ambiguity_is_reported_per_channel(config: Config, tmp_path: Path) -> None:
    coords = [(0.0, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.0, 0.0), (0.5, 0.5, 0.0)]
    states = {index: [(-1.0, 1.0), (1.0, 0.0)] for index in range(1, 5)}
    calc = _write_calculation(tmp_path, kpoints=coords, states=states, ispin=2)
    # The native fixture writer uses the same occupations for both channels; make one up-spin state ambiguous.
    rows = (calc / "EIGENVAL").read_text(encoding="utf-8").splitlines()
    for index, line in enumerate(rows):
        if line.startswith("1 -1 ") and line.endswith(" 1 1"):
            rows[index] = line.rsplit(" ", 2)[0] + " 0.5 1"
            break
    (calc / "EIGENVAL").write_text("\n".join(rows) + "\n", encoding="utf-8")
    result = _workbench(config, calc).call("electronic_structure.band_gap", workspace_id="synthetic", energy_reference="file")
    assert result.status.value == "unknown"
    assert result.data["band_gap"]["per_spin"]["up"]["status"] == "unknown"
    assert result.data["band_gap"]["per_spin"]["down"]["status"] == "ok"
