"""Tests for vasp.read_neb (ADR 0032)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from dft_workbench import Workbench
from dft_workbench.core.config import Config

_READ_NEB = "vasp.read_neb"


def _poscar(coords: list[tuple[float, float, float]], *, cell: float = 10.0, species: list[str] | None = None) -> str:
    syms = species or ["Si", "H"]
    lines = ["NEB", "1.0", f"{cell} 0 0", f"0 {cell} 0", f"0 0 {cell}", " ".join(syms), " ".join("1" for _ in syms), "Direct"]
    lines.extend(f"{x:.6f} {y:.6f} {z:.6f}" for x, y, z in coords)
    return "\n".join(lines) + "\n"


def _outcar(
    energy: float,
    *,
    version: str = "6.5.0",
    nions: int = 2,
    electronic: bool = True,
    ionic_accuracy: bool = True,
    timing: bool = True,
    vtst_max_force: float | None = 0.02,
    chain_forces: list[tuple[float, float, float]] | None = None,
    chain_bad: bool = False,
    warning: str = "",
    total_mag: float | None = None,
    multiple_runs: bool = False,
) -> str:
    lines = [f" vasp.{version}", f" NIONS = {nions}"]
    if total_mag is not None:
        lines.append(f" number of electron  5.000000 magnetization  {total_mag:.6f}")
    if warning:
        lines.append(f" {warning}")
    lines.append(" aborting loop because EDIFF is reached" if electronic else " aborting loop because NELM was reached")
    lines.extend([
        " FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)",
        f" free  energy   TOTEN  =      {energy - 0.002:.8f} eV",
        f" energy  without entropy=    {energy + 0.002:.8f}  energy(sigma->0) =    {energy:.8f}",
    ])
    if vtst_max_force is not None:
        lines.extend([
            " VTST: version 3.2",
            " NEB: projections on to tangent (spring, REAL)  0.010000  0.005000",
            " NEB: distance to prev, next image, angle between  0.500000  0.500000  170.000000",
            " NEB: forces: par spring, perp real, dneb  0.003000  0.015000  0.001000",
            f" NEB: tangent force, max. force  0.005000  {vtst_max_force:.6f}",
        ])
    if chain_bad:
        lines.extend([
            " CHAIN + TOTAL  (eV/Angst)",
            " -------------------------------------------",
            "  0.0100  0.0000  ****",
            "  0.0000  0.0000  0.0000",
            " -------------------------------------------",
        ])
    elif chain_forces is not None:
        lines.extend([
            " tangential force (eV/A)   0.004000",
            " left and right image   0.500000  0.500000 Angstrom",
            " CHAIN + TOTAL  (eV/Angst)",
            " -------------------------------------------",
            *(f"  {fx:.6f}  {fy:.6f}  {fz:.6f}" for fx, fy, fz in chain_forces),
            " -------------------------------------------",
        ])
    if ionic_accuracy:
        lines.append(" reached required accuracy - stopping structural energy minimisation")
    if timing:
        lines.append(" General timing and accounting informations for this job:")
    body = "\n".join(lines) + "\n"
    return body + body if multiple_runs else body


def _build_neb(
    root: Path,
    energies: list[float],
    *,
    incar: str = "IMAGES = 3\nSPRING = -5\nLCLIMB = .TRUE.\nICHAIN = 0\nEDIFFG = -0.05\n",
    include_endpoint_outcars: bool = True,
    outcar_kwargs: dict[int, dict] | None = None,
    oszicar_energies: dict[int, float] | None = None,
) -> Path:
    neb = root / "neb"
    neb.mkdir()
    (neb / "INCAR").write_text(incar, encoding="utf-8")
    (neb / "KPOINTS").write_text("Auto\n0\nGamma\n1 1 1\n0 0 0\n", encoding="utf-8")
    kw_map = outcar_kwargs or {}
    for idx, energy in enumerate(energies):
        img = neb / f"{idx:02d}"
        img.mkdir()
        frac = [(0.1, 0.1, 0.1), (0.1 + 0.05 * idx, 0.1, 0.1)]
        (img / "POSCAR").write_text(_poscar(frac), encoding="utf-8")
        if 1 <= idx <= len(energies) - 2:
            (img / "CONTCAR").write_text(_poscar(frac), encoding="utf-8")
        if include_endpoint_outcars or 1 <= idx <= len(energies) - 2:
            (img / "OUTCAR").write_text(_outcar(energy, **kw_map.get(idx, {})), encoding="utf-8")
            osz_e = (oszicar_energies or {}).get(idx, energy)
            (img / "OSZICAR").write_text(f" 1 F= {osz_e - 0.002:.8f} E0= {osz_e:.8f}\n", encoding="utf-8")
    return neb


@pytest.fixture
def bench(config: Config, tmp_path: Path) -> tuple[Workbench, Path]:
    root = tmp_path / "ws"
    root.mkdir()
    config.set_enabled_plugins(["vasp"])
    wb = Workbench(config)
    wb.runtime.workspaces.add(name="test", workspace_id="test", path=root)
    return wb, root


def test_vtst_cineb_path_summary_and_barrier(bench: tuple[Workbench, Path]) -> None:
    wb, root = bench
    _build_neb(root, [-10.0, -9.6, -9.0, -9.8, -10.5])
    res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert res.status.value == "partial", res.errors
    data = res.data
    assert data["layout_version"] == "neb-1"
    assert data["image_count"] == 3
    assert data["climbing_image_enabled"] is True
    assert data["all_intermediate_images_converged"] is True
    assert data["transition_state_verified"] is False
    assert data["highest_energy_image"]["image_index"] == 2
    assert data["forward_barrier_eV"] == pytest.approx(1.0)
    assert data["reverse_barrier_eV"] == pytest.approx(1.5)
    assert data["reaction_energy_eV"] == pytest.approx(-0.5)
    assert data["vtst_version"] == "3.2"
    assert data["images"][2]["effective_max_force_source"] == "vtst_neb"
    assert data["images"][2]["effective_max_force_eV_per_A"] == pytest.approx(0.02)
    assert data["images"][0]["reaction_coordinate_A"] == pytest.approx(0.0)
    # Each step moves H by 0.05 * 10 = 0.5 Angstrom.
    assert data["images"][4]["reaction_coordinate_A"] == pytest.approx(2.0)


def test_native_chain_total_forces_and_no_endpoint_outcars(bench: tuple[Workbench, Path]) -> None:
    wb, root = bench
    kw = {
        i: {"vtst_max_force": None, "chain_forces": [(0.03, 0.04, 0.0), (0.0, 0.0, 0.0)]}
        for i in (1, 2, 3)
    }
    _build_neb(root, [-10.0, -9.6, -9.0, -9.8, -10.5], include_endpoint_outcars=False, outcar_kwargs=kw)
    res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert res.status.value == "partial"
    data = res.data
    assert data["endpoint_energies_available"] == {"initial": False, "final": False}
    assert data["highest_energy_image"]["image_index"] == 2
    assert data["forward_barrier_eV"] is None
    assert data["all_intermediate_images_converged"] is True
    assert data["images"][2]["effective_max_force_source"] == "chain_total"
    assert data["images"][2]["effective_max_force_eV_per_A"] == pytest.approx(0.05)


def test_ispin2_spin_jumps_detected(bench: tuple[Workbench, Path]) -> None:
    wb, root = bench
    kw = {0: {"total_mag": 2.0}, 1: {"total_mag": 2.1}, 2: {"total_mag": 3.5}, 3: {"total_mag": 2.0}, 4: {"total_mag": 2.0}}
    _build_neb(
        root,
        [-10.0, -9.6, -9.0, -9.8, -10.5],
        incar="IMAGES = 3\nISPIN = 2\nEDIFFG = -0.05\n",
        outcar_kwargs=kw,
    )
    res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb", magnetization_jump_threshold_mub=0.5)
    assert res.status.value == "partial"
    jumps = res.data["spin_jumps"]
    assert [(j["from_image"], j["to_image"]) for j in jumps] == [(1, 2), (2, 3)]


def test_neb_negative_and_convergence_cases(bench: tuple[Workbench, Path]) -> None:
    wb, root = bench
    neb = _build_neb(
        root,
        [-10.0, -9.6, -9.0, -9.8, -10.5],
        outcar_kwargs={2: {"chain_bad": True, "vtst_max_force": None}},
    )
    bad_force = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert bad_force.status.value == "unknown"
    assert any(c["code"] == "neb.force_corrupted" for c in bad_force.data["conflicts"])
    assert bad_force.data["all_intermediate_images_converged"] is False
    assert bad_force.data["forward_barrier_eV"] is None

    # Version mismatch across images
    (neb / "02" / "OUTCAR").write_text(_outcar(-9.0, version="6.4.3"), encoding="utf-8")
    ver_diff = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert ver_diff.status.value == "unknown"
    assert any(c["code"] == "neb.version_mismatch" for c in ver_diff.data["conflicts"])

    # Invalid species / lattice mismatch
    (neb / "02" / "OUTCAR").write_text(_outcar(-9.0), encoding="utf-8")
    (neb / "02" / "CONTCAR").write_text(_poscar([(0.1, 0.1, 0.1), (0.2, 0.1, 0.1)], cell=11.0), encoding="utf-8")
    geom_diff = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert geom_diff.status.value == "unknown"
    assert any(c["code"] == "neb.geometry_mismatch" for c in geom_diff.data["conflicts"])

    # Unconverged electronic step
    (neb / "02" / "CONTCAR").write_text(_poscar([(0.1, 0.1, 0.1), (0.2, 0.1, 0.1)]), encoding="utf-8")
    (neb / "02" / "OUTCAR").write_text(_outcar(-9.0, electronic=False), encoding="utf-8")
    unconv = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert unconv.status.value == "unknown"
    assert unconv.data["all_intermediate_images_converged"] is False

    # OSZICAR conflict
    (neb / "02" / "OUTCAR").write_text(_outcar(-9.0), encoding="utf-8")
    (neb / "02" / "OSZICAR").write_text(" 1 F= -9.90200000 E0= -9.90000000\n", encoding="utf-8")
    osz_conflict = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert osz_conflict.status.value == "unknown"
    assert any(c["code"] == "neb.energy_source_conflict" for c in osz_conflict.data["conflicts"])

    # Invalid IMAGES values
    for bad_incar in ("ENCUT = 400\n", "IMAGES = 0\n", "IMAGES = 33\n"):
        (neb / "INCAR").write_text(bad_incar, encoding="utf-8")
        err = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
        assert err.errors[0].code == "CALCULATION_INVALID"
        assert err.errors[0].details["reason"] == "neb_images_invalid"


def test_neb_never_probes_prohibited_files_and_rejects_symlinks_and_toctou(
    bench: tuple[Workbench, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    wb, root = bench
    neb = _build_neb(root, [-10.0, -9.6, -9.0, -9.8, -10.5])
    forbidden = {"POTCAR", "WAVECAR", "CHG", "CHGCAR", "LOCPOT"}
    for name in forbidden:
        (neb / name).write_bytes(b"secret")
        (neb / "01" / name).write_bytes(b"secret")

    touched: list[str] = []
    orig_open, orig_stat = Path.open, Path.stat

    def watch(fn):
        def inner(path: Path, *args, **kwargs):
            if path.name in forbidden:
                touched.append(str(path))
            return fn(path, *args, **kwargs)
        return inner

    monkeypatch.setattr(Path, "open", watch(orig_open))
    monkeypatch.setattr(Path, "stat", watch(orig_stat))
    res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert res.status.value == "partial"
    assert not touched
    assert "secret" not in repr(res.to_jsonable())

    # Mid-read TOCTOU mutation
    from dft_workbench.plugins.vasp import neb as neb_mod

    orig_parse = neb_mod.parse_outcar_with_identity

    def mutate_during_read(path: Path, *args, **kwargs):
        out = orig_parse(path, *args, **kwargs)
        if path.parent.name == "02":
            with path.open("a", encoding="utf-8") as fh:
                fh.write("\n")
        return out

    monkeypatch.setattr(neb_mod, "parse_outcar_with_identity", mutate_during_read)
    toctou = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert toctou.errors[0].code == "CALCULATION_INVALID"
    assert toctou.errors[0].details["reason"] == "source_changed"
    monkeypatch.setattr(neb_mod, "parse_outcar_with_identity", orig_parse)

    # Symlinked image subdir rejected
    if hasattr(os, "symlink"):
        target = root / "outside_img"
        target.mkdir()
        (neb / "02" / "POSCAR").replace(target / "POSCAR")
        (neb / "02" / "CONTCAR").replace(target / "CONTCAR")
        (neb / "02" / "OUTCAR").replace(target / "OUTCAR")
        (neb / "02" / "OSZICAR").replace(target / "OSZICAR")
        for f in neb.glob("02/*"):
            f.unlink()
        (neb / "02").rmdir()
        os.symlink(target, neb / "02")
        sym = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
        assert sym.errors
        assert sym.data is None


def _vtst42_outcar(energy: float, *, max_atom_line: str = "0.016659    0.003829", prev_max_atom_line: str | None = None) -> str:
    lines = [
        " vasp.6.4.3 19Mar24 (build Aug 04 2025 15:36:24) complex",
        " NIONS = 2",
        " VTST: version 4.2, (11/09/24)",
        " aborting loop because EDIFF is reached",
        " POSITION                                       TOTAL-FORCE (eV/Angst)",
        " -----------------------------------------------------------------------------------",
        "      1.00000      1.00000      1.00000         0.000000      0.000000      0.000000",
        "      1.50000      1.00000      1.00000        -0.614960     -0.541660      0.234830",
        " -----------------------------------------------------------------------------------",
        " FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)",
        f" free  energy   TOTEN  =      {energy - 0.002:.8f} eV",
        f" energy  without entropy=    {energy + 0.002:.8f}  energy(sigma->0) =    {energy:.8f}",
    ]
    if prev_max_atom_line is not None:
        lines.append(f"  FORCES: max atom, RMS     {prev_max_atom_line}")
    lines.extend([
        " NEB: forces: par spring, perp REAL, dneb     0.004547    0.035216    0.000000",
        " NEB: distance to prev, next image, angle between     0.744909    0.744000  128.764517",
        " NEB: projections on to tangent (spring, REAL)    -0.004547   -0.069937",
        f"  FORCES: max atom, RMS     {max_atom_line}",
        " OPT: skip step - force has converged",
        " reached required accuracy - stopping structural energy minimisation",
        " General timing and accounting informations for this job:",
    ])
    return "\n".join(lines) + "\n"


def test_vtst_42_forces_max_atom_rms_format_and_version_comma(bench: tuple[Workbench, Path]) -> None:
    wb, root = bench
    neb = _build_neb(
        root,
        [-10.0, -9.6, -9.0, -9.8, -10.5],
        incar="IMAGES = 3\nSPRING = -5\nLCLIMB = .TRUE.\nICHAIN = 0\nEDIFFG = -0.1\n",
    )
    for idx, energy in enumerate([-10.0, -9.6, -9.0, -9.8, -10.5]):
        (neb / f"{idx:02d}" / "OUTCAR").write_text(_vtst42_outcar(energy), encoding="utf-8")

    res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert res.status.value == "partial", res.errors
    data = res.data
    assert data["vtst_version"] == "4.2"
    assert data["all_intermediate_images_converged"] is True
    for idx in (1, 2, 3):
        img = data["images"][idx]
        assert img["effective_max_force_source"] == "vtst_neb"
        assert img["effective_max_force_eV_per_A"] == pytest.approx(0.016659)
        assert img["neb_forces"]["neb_max_force_eV_per_A"] == pytest.approx(0.016659)
        assert img["force_converged"] is True

    # Exceeding EDIFFG via VTST FORCES summary fails convergence honestly.
    (neb / "02" / "OUTCAR").write_text(
        _vtst42_outcar(-9.0, max_atom_line="0.250000    0.050000"),
        encoding="utf-8",
    )
    high_force = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert high_force.status.value == "unknown"
    assert high_force.data["images"][2]["force_converged"] is False
    assert high_force.data["all_intermediate_images_converged"] is False

    # Corrupted final FORCES summary must never reuse an earlier ionic step's force.
    (neb / "02" / "OUTCAR").write_text(
        _vtst42_outcar(-9.0, prev_max_atom_line="0.010000    0.002000", max_atom_line="****    0.010000"),
        encoding="utf-8",
    )
    corrupted = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert corrupted.status.value == "unknown"
    assert corrupted.data["images"][2]["effective_max_force_source"] == "total_force"
    assert corrupted.data["images"][2]["effective_max_force_eV_per_A"] > 0.1
    assert corrupted.data["images"][2]["force_converged"] is False
    assert corrupted.data["all_intermediate_images_converged"] is False


def test_neb_oszicar_e168_printed_resolution_allows_rounding_and_rejects_bad_digit(
    bench: tuple[Workbench, Path],
) -> None:
    wb, root = bench
    energies = [-1199.20682649, -1198.80682649, -1198.40682649, -1198.80682649, -1199.20682649]
    neb = _build_neb(root, energies)
    oszicar_tokens = ["-.11992068E+04", "-.11988068E+04", "-.11984068E+04", "-.11988068E+04", "-.11992068E+04"]
    for idx, token in enumerate(oszicar_tokens):
        (neb / f"{idx:02d}" / "OSZICAR").write_text(
            f" 1 F= {token} E0= {token} d E = 0.0\n",
            encoding="utf-8",
        )

    ok_res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert ok_res.status.value == "partial", ok_res.data
    assert not any(c["code"] == "neb.energy_source_conflict" for c in ok_res.data["conflicts"])

    (neb / "02" / "OSZICAR").write_text(" 1 F= -.11984069E+04 E0= -.11984069E+04 d E = 0.0\n", encoding="utf-8")
    bad_res = wb.call(_READ_NEB, workspace_id="test", calculation_path="neb")
    assert bad_res.status.value == "unknown"
    assert any(c["code"] == "neb.energy_source_conflict" and c["image_indices"] == [2] for c in bad_res.data["conflicts"])
