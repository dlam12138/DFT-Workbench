"""Comprehensive tests for ADR 0032: catalysis-static-pbe-v2, barrier TS linkage, Truhlar cutoff, and free_energy."""

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path

import pytest
from vibration_fixtures import modes_text

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.plugins.thermodynamics.partition import CM_INV_TO_EV, KB_EV_K

AUDIT = "vasp.audit_static_terms"
ADS = "catalysis.adsorption_energy"
BARRIER = "catalysis.barrier"
FREE = "catalysis.free_energy"
HARMONIC = "thermodynamics.harmonic"
IDEAL = "thermodynamics.ideal_gas"
V2 = "catalysis-static-pbe-v2"

_VALENCE = {"Si": 4, "H": 1, "Fe": 8, "O": 6, "C": 4}


def _xml_tags(values: dict) -> str:
    tags = []
    for key, value in values.items():
        if isinstance(value, (list, tuple)):
            text = " ".join(str(v) for v in value)
            tags.append(f'<v name="{key}">{text}</v>')
        else:
            kind = {bool: "logical", int: "int", float: "float", str: "string"}[type(value)]
            text = str(value)[0] if kind == "logical" else str(value)
            tags.append(f'<i name="{key}" type="{kind}">{text}</i>')
    return "\n".join(tags)


def _v2_case(
    root: Path,
    name: str,
    species: list[str],
    energy: float,
    *,
    cell: float = 10.0,
    mesh: str = "3 3 1",
    shift: float = 0.0,
    version: str = "6.5.0",
    coordinates: list[tuple[float, float, float]] | None = None,
    request: dict | None = None,
    report: dict | None = None,
    total_mag: float | None = 0.0,
    site_moments: list[float] | None = None,
    corrupt_site_table: bool = False,
    ivdw_outcar: int | None = None,
    ivdw_in_xml_params: bool = False,
    dipol_xml_default: list[float] | None = None,
    outcar_extra: str = "",
) -> Path:
    calc = root / name
    calc.mkdir(exist_ok=True)
    counts = Counter(species)
    n = len(species)
    charges = [_VALENCE[s] for s in counts]
    electrons = sum(_VALENCE[s] for s in species)
    titles = {s: f"PAW_PBE {s} 01Jan2001" for s in counts}
    lattice = [f"{cell} 0 0", f"0 {cell} 0", f"0 0 {cell}"]
    coords = [f"{i / 5 + (shift if i == n - 1 else 0):.6f} 0.1 0.2" for i in range(n)]
    if coordinates is not None:
        coords = [" ".join(f"{c:.6f}" for c in pos) for pos in coordinates]
    count_line = " ".join(map(str, counts.values()))
    pos = "\n".join(["Synthetic", "1", *lattice, " ".join(counts), count_line, "Direct", *coords, ""])
    (calc / "POSCAR").write_text(pos, encoding="utf-8")
    (calc / "CONTCAR").write_text(pos, encoding="utf-8")
    (calc / "KPOINTS").write_text(f"Synthetic\n0\nGamma\n{mesh}\n0 0 0\n", encoding="utf-8")

    requested = {
        "ENCUT": 460, "GGA": "PE", "LHFCALC": False, "ALGO": "Normal", "PREC": "Accurate",
        "ISMEAR": 0, "SIGMA": 0.01, "NSW": 0, "IBRION": -1, "EDIFF": 1e-6,
        **(request or {}),
    }
    incar_lines = []
    for k, v in requested.items():
        if isinstance(v, (list, tuple)):
            incar_lines.append(f"{k} = " + " ".join(str(x) for x in v))
        else:
            incar_lines.append(f"{k} = {v}")
    (calc / "INCAR").write_text("\n".join(incar_lines) + "\n", encoding="utf-8")

    algo = requested["ALGO"]
    ialgo_default = {"Normal": 38, "Fast": 68, "All": 58, "Damped": 53}.get(algo, 38)
    reported = {
        **requested, "NELECT": float(electrons), "ISPIN": 1, "LSORBIT": False, "LNONCOLLINEAR": False,
        "NUPDOWN": -1.0, "LDAU": False, "ICHARG": 2, "NELM": 60, "LREAL": False, "ADDGRID": True,
        "LASPH": True, "LMAXMIX": 4, "ISIF": 2, "LDIPOL": False, "LUSE_VDW": False, "IVDW": 0,
        "IDIPOL": 0, "EFIELD": 0.0, "I_CONSTRAINED_M": 0, "IALGO": ialgo_default, "ENMAX": requested["ENCUT"],
        **(report or {}),
    }
    reported.pop("ENCUT", None)
    reported.pop("ALGO", None)
    if not ivdw_in_xml_params and (report is None or "IVDW" not in report):
        reported.pop("IVDW", None)
    if dipol_xml_default is not None and "DIPOL" not in reported:
        reported["DIPOL"] = dipol_xml_default

    symbols = "".join(f"<rc><c>{s}</c><c>{list(counts).index(s)+1}</c></rc>" for s in species)
    types = "".join(
        f"<rc><c>{counts[s]}</c><c>{s}</c><c>1</c><c>{_VALENCE[s]}</c><c>{titles[s]}</c></rc>"
        for s in counts
    )
    basis = "".join(f"<v>{v}</v>" for v in lattice)
    positions = "".join(f"<v>{v}</v>" for v in coords)
    geom = f'<crystal><varray name="basis">{basis}</varray></crystal><varray name="positions">{positions}</varray>'
    block = (
        f'<energy><i name="e_fr_energy">{energy - 0.002:.8f}</i>'
        f'<i name="e_wo_entrp">{energy + 0.002:.8f}</i><i name="e_0_energy">{energy:.8f}</i></energy>'
    )
    xml = f"""<modeling>
<generator><i name="program" type="string">vasp</i><i name="version" type="string">{version}</i></generator>
<incar>{_xml_tags(requested)}</incar>
<kpoints><generation param="Gamma"><v name="divisions">{mesh}</v><v name="usershift">0 0 0</v></generation>
<varray name="kpointlist"><v>0 0 0</v></varray><varray name="weights"><v>1</v></varray></kpoints>
<atominfo><atoms>{n}</atoms><types>{len(counts)}</types>
<array name="atoms"><set>{symbols}</set></array><array name="atomtypes"><set>{types}</set></array></atominfo>
<parameters><separator name="electronic">{_xml_tags(reported)}<v name="SAXIS">0 0 1</v></separator></parameters>
<structure name="initialpos">{geom}</structure>
<calculation><scstep>{block}</scstep>{block}<structure>{geom}</structure></calculation>
</modeling>"""
    (calc / "vasprun.xml").write_text(xml, encoding="utf-8")

    meta = "".join(f" VRHFIN ={s}:test\n TITEL = {title}\n ENMAX = 245.0;\n" for s, title in titles.items())
    ivdw_line = f" IVDW = {ivdw_outcar} specifies the selected vdW correction\n" if ivdw_outcar is not None else ""
    mag_line = (
        f" number of electron {electrons:.6f} magnetization {total_mag:.6f}\n"
        if total_mag is not None
        else f" number of electron {electrons:.6f} magnetization\n"
    )
    site_block = ""
    if corrupt_site_table:
        site_block = " magnetization (x)\n\n# of ion s tot\n-----------\n 1 0 bad\n-----------\n tot 0 0\n"
    elif site_moments is not None:
        rows = "".join(f" {i} 0 {m:.4f}\n" for i, m in enumerate(site_moments, start=1))
        footer = "-----------\n tot 0 0\n" if len(site_moments) > 1 else ""
        site_block = f" magnetization (x)\n\n# of ion s tot\n-----------\n{rows}{footer}\n"

    outcar = (
        f" vasp.{version}\n{meta}{ivdw_line} NIONS = {n}\n"
        f" ions per type = {count_line}\n ZVAL = {' '.join(map(str, charges))}\n"
        f" Iteration 1(1)\n{mag_line}{site_block}{outcar_extra}"
        " aborting loop because EDIFF is reached\n"
        " FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        f" free  energy   TOTEN  =      {energy - 0.002:.8f} eV\n"
        f" energy  without entropy=    {energy + 0.002:.8f}  energy(sigma->0) =    {energy:.8f}\n"
        " Elapsed time (sec): 1.0\n"
        " General timing and accounting informations for this job:\n"
    )
    (calc / "OUTCAR").write_text(outcar, encoding="utf-8")
    (calc / "OSZICAR").write_text(f" 1 F= {energy - 0.002:.8f} E0= {energy:.8f}\n", encoding="utf-8")
    return calc


def _build_neb(root: Path, initial_dir: str, mid_dir: str, final_dir: str, energies: tuple[float, float, float], *, converged: bool = True) -> Path:
    neb = root / "neb"
    neb.mkdir(exist_ok=True)
    (neb / "INCAR").write_text("IMAGES = 1\nLCLIMB = .TRUE.\nEDIFFG = -0.05\n", encoding="utf-8")
    for idx, (src, e) in enumerate([(initial_dir, energies[0]), (mid_dir, energies[1]), (final_dir, energies[2])]):
        img = neb / f"{idx:02d}"
        img.mkdir(exist_ok=True)
        (img / "POSCAR").write_text((root / src / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
        if idx == 1:
            (img / "CONTCAR").write_text((root / src / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
        acc = " reached required accuracy - stopping structural energy minimisation\n" if (converged or idx != 1) else ""
        (img / "OUTCAR").write_text(
            " vasp.6.5.0\n NIONS = 3\n"
            " aborting loop because EDIFF is reached\n"
            " FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
            f" free  energy   TOTEN  =      {e - 0.002:.8f} eV\n"
            f" energy  without entropy=    {e + 0.002:.8f}  energy(sigma->0) =    {e:.8f}\n"
            " NEB: tangent force, max. force  0.005000  0.020000\n"
            f"{acc}"
            " General timing and accounting informations for this job:\n",
            encoding="utf-8",
        )
    return neb


@pytest.fixture
def env(config: Config, tmp_path: Path) -> tuple[Workbench, Path]:
    root = tmp_path / "cat"
    root.mkdir()
    config.set_enabled_plugins(["vasp", "catalysis", "thermodynamics"])
    wb = Workbench(config)
    wb.runtime.workspaces.add(name="test", workspace_id="test", path=root)
    return wb, root


def _codes(data: dict) -> set[str]:
    return {row["code"] for key in ("conflicts", "unknowns") for row in data[key]}


def test_v2_ispin2_ivdw_dipole_smearing_algo_and_spin_audit(env: tuple[Workbench, Path]) -> None:
    wb, root = env
    # Clean Fe slab + adsorbed Fe-H + H2 gas: IVDW=12 only in INCAR/OUTCAR (real VASP quirk),
    # periodic LDIPOL=T/IDIPOL=3 + ISMEAR=1 + ALGO=Fast; isolated LDIPOL=F with XML DIPOL=-100 default + ISMEAR=0.
    _v2_case(
        root, "clean", ["Fe", "Si"], -12.0,
        request={"ISPIN": 2, "IVDW": 12, "LDIPOL": True, "IDIPOL": 3, "DIPOL": [0.5, 0.5, 0.5], "ISMEAR": 1, "SIGMA": 0.1, "ALGO": "Fast", "MAGMOM": [3.0, 0.0]},
        report={"ISPIN": 2, "LDIPOL": True, "IDIPOL": 3, "ISMEAR": 1, "SIGMA": 0.1, "IALGO": 68, "MAGMOM": [3.0, 0.0]},
        total_mag=2.2, site_moments=[2.2, 0.0], ivdw_outcar=12,
    )
    _v2_case(
        root, "ads", ["Fe", "Si", "H"], -15.5,
        request={"ISPIN": 2, "IVDW": 12, "LDIPOL": True, "IDIPOL": 3, "DIPOL": [0.5, 0.5, 0.5], "ISMEAR": 1, "SIGMA": 0.1, "ALGO": "Fast", "MAGMOM": [3.0, 0.0, 0.0]},
        report={"ISPIN": 2, "LDIPOL": True, "IDIPOL": 3, "ISMEAR": 1, "SIGMA": 0.1, "IALGO": 68, "MAGMOM": [3.0, 0.0, 0.0]},
        total_mag=-2.0, site_moments=[-2.0, 0.0, 0.0], ivdw_outcar=12,
    )
    _v2_case(
        root, "gas", ["H", "H"], -6.0, mesh="1 1 1",
        request={"ISPIN": 2, "IVDW": 12, "LDIPOL": False, "IDIPOL": 0, "ISMEAR": 0, "SIGMA": 0.01, "ALGO": "All", "NUPDOWN": 0.0},
        report={"ISPIN": 2, "LDIPOL": False, "IDIPOL": 0, "ISMEAR": 0, "SIGMA": 0.01, "IALGO": 58, "NUPDOWN": 0.0},
        total_mag=0.0, ivdw_outcar=12, dipol_xml_default=[-100.0, -100.0, -100.0],
    )
    res = wb.call(
        AUDIT, workspace_id="test", calculation_paths=["ads", "clean", "gas"],
        roles=["periodic", "periodic", "isolated"], protocol=V2,
    )
    assert res.status.value == "partial", res.data
    assert res.data["protocol_status"] == "conditional"
    spin = res.data["spin_audit"]
    assert spin["active"] is True and spin["has_anomalies"] is True
    anomaly_codes = {a["code"] for a in spin["anomalies"]}
    assert "spin.slab_moment_change" in anomaly_codes
    assert "spin.transition_metal_spin_flip" in anomaly_codes
    assert any("Spin/magnetization anomalies" in w for w in res.warnings)

    # Confirm default v1 still rejects the exact same ISPIN=2/IVDW=12 inputs!
    v1_res = wb.call(
        AUDIT, workspace_id="test", calculation_paths=["ads", "clean", "gas"],
        roles=["periodic", "periodic", "isolated"],
    )
    assert v1_res.status.value == "unknown"
    assert "unsupported_parameter.IVDW" in _codes(v1_res.data)


def test_v2_validation_conflicts_and_boundaries(env: tuple[Workbench, Path]) -> None:
    wb, root = env
    _v2_case(root, "a", ["Fe", "Si"], -12.0, request={"IVDW": 12}, ivdw_outcar=12)
    _v2_case(root, "b", ["Fe", "Si"], -12.1, shift=0.05, request={"IVDW": 11}, ivdw_outcar=11)
    ivdw_diff = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "b"], roles=["periodic", "periodic"], protocol=V2)
    assert "parameter.IVDW" in _codes(ivdw_diff.data)

    _v2_case(root, "bad_ivdw", ["Fe", "Si"], -12.2, shift=0.06, request={"IVDW": 20}, ivdw_outcar=20)
    bad = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "bad_ivdw"], roles=["periodic", "periodic"], protocol=V2)
    assert "method.unsupported.IVDW" in _codes(bad.data)

    _v2_case(root, "iso_mp", ["H", "H"], -6.0, mesh="1 1 1", request={"ISMEAR": 1, "IVDW": 12}, ivdw_outcar=12)
    smear = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "iso_mp"], roles=["periodic", "isolated"], protocol=V2)
    assert "smearing.isolated_gaussian_required" in _codes(smear.data)

    _v2_case(root, "dip4", ["Fe", "Si"], -12.0, shift=0.07, request={"LDIPOL": True, "IDIPOL": 4, "IVDW": 12}, report={"LDIPOL": True, "IDIPOL": 4}, ivdw_outcar=12)
    dip = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "dip4"], roles=["periodic", "periodic"], protocol=V2)
    assert "dipole.periodic_idipol_axis" in _codes(dip.data)

    _v2_case(root, "dip_mismatch", ["Fe", "Si"], -12.0, shift=0.08, request={"LDIPOL": True, "IDIPOL": 3, "IVDW": 12}, report={"LDIPOL": True, "IDIPOL": 3}, ivdw_outcar=12)
    dm = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "dip_mismatch"], roles=["periodic", "periodic"], protocol=V2)
    assert "dipole.periodic_mismatch" in _codes(dm.data)

    _v2_case(root, "nup_bad", ["Fe", "Si"], -12.0, shift=0.09, request={"ISPIN": 2, "NUPDOWN": 2.0, "IVDW": 12}, report={"ISPIN": 2, "NUPDOWN": 2.0}, total_mag=0.5, ivdw_outcar=12)
    nb = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "nup_bad"], roles=["periodic", "periodic"], protocol=V2)
    assert "spin.nupdown_mismatch" in _codes(nb.data)

    _v2_case(root, "no_lorbit", ["Fe", "Si"], -12.0, shift=0.1, request={"ISPIN": 2, "IVDW": 12}, report={"ISPIN": 2}, total_mag=1.0, ivdw_outcar=12)
    _v2_case(root, "no_lorbit_b", ["Fe", "Si"], -12.1, shift=0.14, request={"ISPIN": 2, "IVDW": 12}, report={"ISPIN": 2}, total_mag=1.0, ivdw_outcar=12)
    nl = wb.call(AUDIT, workspace_id="test", calculation_paths=["no_lorbit", "no_lorbit_b"], roles=["periodic", "periodic"], protocol=V2)
    assert nl.data["protocol_status"] == "conditional"
    assert {d["code"] for d in nl.data["spin_audit"]["diagnostics"]} == {"spin.site_moments_unavailable"}

    _v2_case(root, "charged", ["Fe", "Si"], -12.0, shift=0.11, request={"IVDW": 12}, report={"NELECT": 11.0}, ivdw_outcar=12)
    ch = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "charged"], roles=["periodic", "periodic"], protocol=V2)
    assert "charge.non_neutral" in _codes(ch.data)

    _v2_case(root, "lsol", ["Fe", "Si"], -12.0, shift=0.12, request={"LSOL": True, "IVDW": 12}, ivdw_outcar=12)
    ls = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "lsol"], roles=["periodic", "periodic"], protocol=V2)
    assert "method.unsupported_request" in _codes(ls.data)

    _v2_case(root, "iso_frac", ["H", "H"], -6.0, mesh="1 1 1", request={"ISPIN": 2, "IVDW": 12}, report={"ISPIN": 2}, total_mag=1.4, ivdw_outcar=12)
    frac = wb.call(AUDIT, workspace_id="test", calculation_paths=["a", "iso_frac"], roles=["periodic", "isolated"], protocol=V2)
    assert "spin.fractional_isolated_moment" in {x["code"] for x in frac.data["spin_audit"]["anomalies"]}


def test_barrier_vibration_and_neb_linkage(env: tuple[Workbench, Path]) -> None:
    wb, root = env
    _v2_case(root, "ini", ["Fe", "Si", "H"], -14.0, request={"ISPIN": 2}, report={"ISPIN": 2}, total_mag=2.0, site_moments=[2.0, 0.0, 0.0])
    _v2_case(root, "ts", ["Fe", "Si", "H"], -12.8, shift=0.05, request={"ISPIN": 2}, report={"ISPIN": 2}, total_mag=3.2, site_moments=[3.2, 0.0, 0.0])
    _v2_case(root, "fin", ["Fe", "Si", "H"], -14.5, shift=0.1, request={"ISPIN": 2}, report={"ISPIN": 2}, total_mag=2.0, site_moments=[2.0, 0.0, 0.0])
    _build_neb(root, "ini", "ts", "fin", (-14.0, -12.8, -14.5), converged=True)

    # 3-atom harmonic table with one significant imaginary mode (-30 meV ≈ -242 cm^-1)
    vib = root / "ts_vib"
    vib.mkdir()
    (vib / "POSCAR").write_text((root / "ts" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (vib / "OUTCAR").write_text(modes_text([-30.0, 40.0, 80.0], sites=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], vectors=[[1, 0, 0, -1, 0, 0, 0, 0, 0], [0, 1, 0, 0, -1, 0, 0, 0, 0], [0, 0, 1, 0, 0, -1, 0, 0, 0]], masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)), encoding="utf-8")

    linked = wb.call(
        BARRIER, workspace_id="test", initial_path="ini", transition_path="ts", final_path="fin",
        protocol=V2, vibration_path="ts_vib", reaction_coordinate=1, neb_path="neb",
    )
    assert linked.status.value == "partial", linked.data
    assert linked.data["saddle_verification_level"] == "neb_and_unique_imaginary_verified"
    assert linked.data["transition_state_verified"] is True
    assert linked.data["spin_state_consistent"] is False
    assert linked.data["forward_barrier_eV"] == pytest.approx(1.2)
    assert linked.data["reverse_barrier_eV"] == pytest.approx(1.7)

    # Vibration only → local_first_order_saddle, transition_state_verified=False
    vib_only = wb.call(BARRIER, workspace_id="test", initial_path="ini", transition_path="ts", final_path="fin", protocol=V2, vibration_path="ts_vib")
    assert vib_only.data["saddle_verification_level"] == "local_first_order_saddle"
    assert vib_only.data["transition_state_verified"] is False

    # Zero imaginary modes → conflict
    vib_zero = root / "ts_zero"
    vib_zero.mkdir()
    (vib_zero / "POSCAR").write_text((root / "ts" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (vib_zero / "OUTCAR").write_text(modes_text([30.0], sites=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], vectors=[[1, 0, 0, -1, 0, 0, 0, 0, 0]], masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)), encoding="utf-8")
    no_imag = wb.call(BARRIER, workspace_id="test", initial_path="ini", transition_path="ts", final_path="fin", protocol=V2, vibration_path="ts_zero")
    assert "saddle_no_imaginary_mode" in no_imag.data["chemistry_conflicts"]
    assert no_imag.data["forward_barrier_eV"] is None

    # Multiple imaginary modes → conflict
    vib_two = root / "ts_two"
    vib_two.mkdir()
    (vib_two / "POSCAR").write_text((root / "ts" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (vib_two / "OUTCAR").write_text(modes_text([-30.0, -25.0], sites=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], vectors=[[1, 0, 0, -1, 0, 0, 0, 0, 0], [0, 1, 0, 0, -1, 0, 0, 0, 0]], masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)), encoding="utf-8")
    two_imag = wb.call(BARRIER, workspace_id="test", initial_path="ini", transition_path="ts", final_path="fin", protocol=V2, vibration_path="ts_two")
    assert "saddle_multiple_imaginary_modes" in two_imag.data["chemistry_conflicts"]

    # Geometry mismatch with vibration_path
    (vib / "POSCAR").write_text((root / "fin" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    geo_bad = wb.call(BARRIER, workspace_id="test", initial_path="ini", transition_path="ts", final_path="fin", protocol=V2, vibration_path="ts_vib")
    assert "vibration_geometry_mismatch" in geo_bad.data["chemistry_conflicts"]

    # Unconverged NEB blocks barrier
    _build_neb(root, "ini", "ts", "fin", (-14.0, -12.8, -14.5), converged=False)
    neb_bad = wb.call(BARRIER, workspace_id="test", initial_path="ini", transition_path="ts", final_path="fin", protocol=V2, neb_path="neb")
    assert neb_bad.status.value == "unknown"
    assert "neb_path_not_converged" in neb_bad.data["extra_unknowns"]


def test_truhlar_low_frequency_entropy_floor(env: tuple[Workbench, Path]) -> None:
    wb, root = env
    (root / "OUTCAR").write_text(modes_text([500, 3, 2, 0, -0.1, -0.2]), encoding="utf-8")

    # Without cutoff: exact 7-key vibrations dict preserved
    plain = wb.call(HARMONIC, workspace_id="test", temperature_k=300.0, translation_modes=[4, 5, 6])
    assert plain.status.value == "partial"
    assert plain.data["low_frequency_treatment"] == "pure_harmonic"
    assert plain.data["low_frequency_cutoff_cm_inverse"] is None
    assert set(plain.data["vibrations"]) == {
        "zpe_eV", "thermal_vibrational_energy_eV", "vibrational_internal_energy_eV",
        "vibrational_entropy_eV_per_K", "vibrational_heat_capacity_eV_per_K",
        "vibrational_TS_eV", "vibrational_helmholtz_eV",
    }

    # With 100 cm^-1 cutoff: modes 2 (3 meV ≈ 24.2 cm^-1) and 3 (2 meV ≈ 16.1 cm^-1) clamped for entropy only.
    cutoff_cm = 100.0
    clamped = wb.call(
        HARMONIC, workspace_id="test", temperature_k=300.0, translation_modes=[4, 5, 6],
        low_frequency_cutoff_cm_inverse=cutoff_cm,
    )
    assert clamped.status.value == "partial"
    assert clamped.data["low_frequency_treatment"] == "truhlar_entropy_floor"
    assert [m["mode_index"] for m in clamped.data["clamped_low_frequency_modes"]] == [2, 3]
    assert clamped.data["unclamped_vibrational_entropy_eV_per_K"] == pytest.approx(plain.data["vibrations"]["vibrational_entropy_eV_per_K"])
    for key in ("zpe_eV", "thermal_vibrational_energy_eV", "vibrational_internal_energy_eV", "vibrational_heat_capacity_eV_per_K"):
        assert clamped.data["vibrations"][key] == pytest.approx(plain.data["vibrations"][key])

    # Analytical check on entropy with max(q, cutoff_eV)
    cutoff_eV = cutoff_cm * CM_INV_TO_EV
    kbt = KB_EV_K * 300.0
    expected_s = 0.0
    for q in (0.5, cutoff_eV, cutoff_eV):
        x = q / kbt
        expected_s += KB_EV_K * (x / math.expm1(x) - math.log(-math.expm1(-x)))
    assert clamped.data["vibrations"]["vibrational_entropy_eV_per_K"] == pytest.approx(expected_s)
    assert clamped.data["vibrations"]["vibrational_entropy_eV_per_K"] < plain.data["vibrations"]["vibrational_entropy_eV_per_K"]
    assert clamped.data["vibrations"]["vibrational_helmholtz_eV"] == pytest.approx(
        plain.data["vibrations"]["vibrational_internal_energy_eV"] - 300.0 * expected_s
    )

    # Zero and imaginary modes MUST still be blocked even with cutoff enabled
    still_blocked = wb.call(HARMONIC, workspace_id="test", temperature_k=300.0, low_frequency_cutoff_cm_inverse=100.0)
    assert still_blocked.status.value == "unknown"
    assert {"imaginary_modes_remaining", "zero_modes_remaining"} <= set(still_blocked.data["blocking_reasons"])

    # Also works on ideal_gas
    gas_clamped = wb.call(
        IDEAL, workspace_id="test", temperature_k=298.15, pressure_pa=100000.0,
        geometry="linear", symmetry_number=2, electronic_degeneracy=1,
        rigid_modes=[2, 3, 4, 5, 6], low_frequency_cutoff_cm_inverse=100.0,
    )
    assert gas_clamped.status.value == "partial"
    assert gas_clamped.data["gibbs_correction_eV"] is not None


def test_catalysis_free_energy_adsorption_and_errors(env: tuple[Workbench, Path], config: Config) -> None:
    wb, root = env
    _v2_case(root, "clean", ["Fe", "Si"], -12.0, request={"IVDW": 12}, ivdw_outcar=12)
    _v2_case(root, "ads", ["Fe", "Si", "H"], -15.5, request={"IVDW": 12}, ivdw_outcar=12)
    _v2_case(root, "gas", ["H", "H"], -6.0, mesh="1 1 1", request={"IVDW": 12}, ivdw_outcar=12)

    ads_vib = root / "ads_vib"
    ads_vib.mkdir()
    (ads_vib / "POSCAR").write_text((root / "ads" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (ads_vib / "OUTCAR").write_text(
        modes_text([200.0, 50.0, 3.0], sites=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], vectors=[[1, 0, 0, -1, 0, 0, 0, 0, 0], [0, 1, 0, 0, -1, 0, 0, 0, 0], [0, 0, 1, 0, 0, -1, 0, 0, 0]], masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)),
        encoding="utf-8",
    )
    gas_vib = root / "gas_vib"
    gas_vib.mkdir()
    (gas_vib / "POSCAR").write_text((root / "gas" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (gas_vib / "OUTCAR").write_text(modes_text(), encoding="utf-8")

    # Independent manual references
    h_ads = wb.call(HARMONIC, workspace_id="test", calculation_path="ads_vib", temperature_k=298.15, low_frequency_cutoff_cm_inverse=100.0).data
    g_h2 = wb.call(
        IDEAL, workspace_id="test", calculation_path="gas_vib", temperature_k=298.15, pressure_pa=100000.0,
        geometry="linear", symmetry_number=2, electronic_degeneracy=1, rigid_modes=[2, 3, 4, 5, 6],
        low_frequency_cutoff_cm_inverse=100.0,
    ).data

    res = wb.call(
        FREE, workspace_id="test",
        calculation_paths=["ads", "clean", "gas"],
        roles=["periodic", "periodic", "isolated"],
        coefficients=[2, -2, -1],
        temperature_k=298.15,
        thermal_models=["harmonic", "none", "ideal_gas"],
        vibration_paths=["ads_vib", None, "gas_vib"],
        excluded_modes_specs=["", "", "2,3,4,5,6"],
        pressures_pa=[None, None, 100000.0],
        geometries=[None, None, "linear"],
        symmetry_numbers=[None, None, 2],
        electronic_degeneracies=[None, None, 1],
        protocol=V2,
        low_frequency_cutoff_cm_inverse=100.0,
    )
    assert res.status.value == "partial", res.data
    data = res.data
    assert data["solvation_correction_eV"] is None
    assert data["electronic_reaction_energy_eV"] == pytest.approx(2 * (-15.5) - 2 * (-12.0) - (-6.0))
    expected_g_corr = 2 * h_ads["vibrations"]["vibrational_helmholtz_eV"] - g_h2["gibbs_correction_eV"]
    assert data["thermal_free_energy_correction_eV"] == pytest.approx(expected_g_corr)
    assert data["reaction_free_energy_eV"] == pytest.approx(data["electronic_reaction_energy_eV"] + expected_g_corr)
    assert data["thermal_terms"][1]["explicitly_omitted"] is True
    assert any("thermal_model='none'" in w for w in res.warnings)

    # Unresolved imaginary mode in one term blocks entire reaction free energy
    (ads_vib / "OUTCAR").write_text(
        modes_text([-20.0, 50.0, 3.0], sites=[(0, 0, 0), (1, 0, 0), (0, 1, 0)], vectors=[[1, 0, 0, -1, 0, 0, 0, 0, 0], [0, 1, 0, 0, -1, 0, 0, 0, 0], [0, 0, 1, 0, 0, -1, 0, 0, 0]], masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)),
        encoding="utf-8",
    )
    blocked = wb.call(
        FREE, workspace_id="test",
        calculation_paths=["ads", "clean", "gas"],
        roles=["periodic", "periodic", "isolated"],
        coefficients=[2, -2, -1],
        temperature_k=298.15,
        thermal_models=["harmonic", "none", "ideal_gas"],
        vibration_paths=["ads_vib", None, "gas_vib"],
        excluded_modes_specs=["", "", "2,3,4,5,6"],
        pressures_pa=[None, None, 100000.0],
        geometries=[None, None, "linear"],
        symmetry_numbers=[None, None, 2],
        electronic_degeneracies=[None, None, 1],
        protocol=V2,
    )
    assert blocked.status.value == "unknown"
    assert blocked.data["reaction_free_energy_eV"] is None

    # ideal_gas on periodic role → ARGUMENT_INVALID
    bad_role = wb.call(
        FREE, workspace_id="test",
        calculation_paths=["ads", "clean", "gas"],
        roles=["periodic", "periodic", "isolated"],
        coefficients=[2, -2, -1],
        temperature_k=298.15,
        thermal_models=["ideal_gas", "none", "none"],
        vibration_paths=["ads_vib", None, None],
        excluded_modes_specs=["1,2,3,4,5", "", ""],
        pressures_pa=[100000.0, None, None],
        geometries=["linear", None, None],
        symmetry_numbers=[2, None, None],
        electronic_degeneracies=[1, None, None],
    )
    assert bad_role.errors[0].code == "ARGUMENT_INVALID"

    # thermodynamics plugin disabled → PLUGIN_DEPENDENCY_MISSING
    config.set_enabled_plugins(["vasp", "catalysis"])
    wb_no_thermo = Workbench(config)
    missing = wb_no_thermo.call(
        FREE, workspace_id="test",
        calculation_paths=["ads", "clean", "gas"],
        roles=["periodic", "periodic", "isolated"],
        coefficients=[2, -2, -1],
        temperature_k=298.15,
        thermal_models=["harmonic", "none", "none"],
        vibration_paths=["ads_vib", None, None],
    )
    assert missing.errors[0].code == "PLUGIN_DEPENDENCY_MISSING"


def test_catalysis_free_energy_activation_barrier_and_geometry_mismatch(env: tuple[Workbench, Path]) -> None:
    wb, root = env
    _v2_case(
        root, "ini_ts", ["Fe", "Si", "H"], -15.0,
        request={"ISPIN": 2, "IVDW": 12}, report={"ISPIN": 2}, total_mag=2.0, ivdw_outcar=12,
    )
    _v2_case(
        root, "ts_act", ["Fe", "Si", "H"], -13.8, shift=0.05,
        request={"ISPIN": 2, "IVDW": 12}, report={"ISPIN": 2}, total_mag=2.0, ivdw_outcar=12,
    )
    sites = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    vecs = [[1, 0, 0, -1, 0, 0, 0, 0, 0], [0, 1, 0, 0, -1, 0, 0, 0, 0], [0, 0, 1, 0, 0, -1, 0, 0, 0]]
    ini_vib = root / "ini_vib"
    ini_vib.mkdir()
    (ini_vib / "POSCAR").write_text((root / "ini_ts" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (ini_vib / "OUTCAR").write_text(
        modes_text([200.0, 50.0, 3.0], sites=sites, vectors=vecs, masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)),
        encoding="utf-8",
    )
    ts_vib = root / "ts_vib_act"
    ts_vib.mkdir()
    (ts_vib / "POSCAR").write_text((root / "ts_act" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (ts_vib / "OUTCAR").write_text(
        modes_text([-30.0, 50.0, 4.0], sites=sites, vectors=vecs, masses=(55.845, 28.085, 1.008), counts=(1, 1, 1)),
        encoding="utf-8",
    )

    h_ini = wb.call(
        HARMONIC, workspace_id="test", calculation_path="ini_vib", temperature_k=298.15,
        low_frequency_cutoff_cm_inverse=100.0,
    ).data
    h_ts = wb.call(
        HARMONIC, workspace_id="test", calculation_path="ts_vib_act", temperature_k=298.15,
        reaction_coordinate=1, low_frequency_cutoff_cm_inverse=100.0,
    ).data

    res = wb.call(
        FREE, workspace_id="test",
        calculation_paths=["ini_ts", "ts_act"],
        roles=["periodic", "periodic"],
        coefficients=[-1, 1],
        temperature_k=298.15,
        thermal_models=["harmonic", "harmonic"],
        vibration_paths=["ini_vib", "ts_vib_act"],
        reaction_coordinates=[None, 1],
        protocol=V2,
        low_frequency_cutoff_cm_inverse=100.0,
    )
    assert res.status.value == "partial", res.data
    expected_dg = (-13.8 + h_ts["vibrations"]["vibrational_helmholtz_eV"]) - (-15.0 + h_ini["vibrations"]["vibrational_helmholtz_eV"])
    assert res.data["reaction_free_energy_eV"] == pytest.approx(expected_dg)
    assert res.data["solvation_correction_eV"] is None

    # Vibration geometry mismatch triggers chemistry conflict and withholds reaction_free_energy_eV
    (ts_vib / "POSCAR").write_text((root / "ini_ts" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    mismatch = wb.call(
        FREE, workspace_id="test",
        calculation_paths=["ini_ts", "ts_act"],
        roles=["periodic", "periodic"],
        coefficients=[-1, 1],
        temperature_k=298.15,
        thermal_models=["harmonic", "harmonic"],
        vibration_paths=["ini_vib", "ts_vib_act"],
        reaction_coordinates=[None, 1],
        protocol=V2,
    )
    assert mismatch.status.value == "unknown"
    assert "vibration_geometry_mismatch" in mismatch.data["chemistry_conflicts"]
    assert mismatch.data["reaction_free_energy_eV"] is None


def test_v2_large_slab_lreal_auto_and_oszicar_e168_round_trip(env: tuple[Workbench, Path]) -> None:
    wb, root = env
    slab_a = _v2_case(
        root,
        "slab_a",
        ["Si", "Si"],
        -1199.20682649,
        request={"IVDW": 12, "LREAL": "Auto"},
        report={"LREAL": True},
        ivdw_outcar=12,
    )
    slab_b = _v2_case(
        root,
        "slab_b",
        ["Si", "Si"],
        -1198.53755300,
        shift=0.1,
        request={"IVDW": 12, "LREAL": "Auto"},
        report={"LREAL": True},
        ivdw_outcar=12,
    )
    slab_on = _v2_case(
        root,
        "slab_on",
        ["Si", "Si"],
        -1198.53755300,
        shift=0.1,
        request={"IVDW": 12, "LREAL": "On"},
        report={"LREAL": True},
        ivdw_outcar=12,
    )
    (slab_a / "OSZICAR").write_text(" 1 F= -.11992088E+04 E0= -.11992068E+04 d E =-.30E-01\n", encoding="utf-8")
    (slab_b / "OSZICAR").write_text(" 1 F= -.11985396E+04 E0= -.11985376E+04 d E =-.25E-01\n", encoding="utf-8")
    (slab_on / "OSZICAR").write_text(" 1 F= -.11985396E+04 E0= -.11985376E+04 d E =-.25E-01\n", encoding="utf-8")

    audit = wb.call(
        AUDIT,
        workspace_id="test",
        calculation_paths=["slab_a", "slab_b"],
        roles=["periodic", "periodic"],
        protocol=V2,
    )
    assert audit.status.value == "partial", audit.data
    assert audit.data["protocol_status"] == "conditional"
    assert audit.data["conflicts"] == []
    assert audit.data["unknowns"] == []
    assert audit.data["comparison_policy"] == "vasp-comparison-r1.10"
    assert all(term["energy_alignment"] == "aligned_agree" for term in audit.data["terms"])

    rxn = wb.call(
        "catalysis.reaction_energy",
        workspace_id="test",
        calculation_paths=["slab_a", "slab_b"],
        roles=["periodic", "periodic"],
        coefficients=[-1, 1],
        protocol=V2,
    )
    assert rxn.status.value == "partial", rxn.data
    assert rxn.data["reaction_energy_eV"] == pytest.approx(-1198.53755300 - (-1199.20682649), abs=1e-12)

    conflict = wb.call(
        AUDIT,
        workspace_id="test",
        calculation_paths=["slab_a", "slab_on"],
        roles=["periodic", "periodic"],
        protocol=V2,
    )
    assert conflict.data["protocol_status"] == "inconsistent"
    assert any(item["code"] == "parameter.LREAL" for item in conflict.data["conflicts"])
    assert not any(item["code"] == "source_disagreement.LREAL" for item in conflict.data["conflicts"])
