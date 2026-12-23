"""Run the synthetic Si 6.5.0 public demonstration against a temporary Workbench home."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import math
import os
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

SCRIPT_PATH = Path(__file__).resolve()
REPOSITORY_ROOT = SCRIPT_PATH.parents[2]
REPOSITORY_OUTPUT_ROOT = REPOSITORY_ROOT / "output"
CASE_PATH = SCRIPT_PATH.with_name("case.json")
EXPECTED_PATH = SCRIPT_PATH.with_name("expected.json")

# Source-tree demonstrations should not create bytecode beside project source files.
sys.dont_write_bytecode = True
sys.path.insert(0, str(REPOSITORY_ROOT / "src"))

from dft_workbench import Workbench  # noqa: E402
from dft_workbench.core.config import Config  # noqa: E402


class DemoError(RuntimeError):
    """A bounded, user-facing error raised by the demonstration workflow."""


def _load_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise DemoError(f"Expected a JSON object in {path.name}.")
    return value


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _reject_link_chain(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        if _is_link(current):
            raise DemoError("The work directory path contains a symbolic link or junction.")


def _is_git_ignored(relative_path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "check-ignore", "--quiet", "--no-index", "--", relative_path.as_posix()],
            cwd=REPOSITORY_ROOT,
            capture_output=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _is_allowed_repository_output_path(path: Path) -> bool:
    try:
        relative_to_output = path.relative_to(REPOSITORY_OUTPUT_ROOT)
    except ValueError:
        return False
    if not relative_to_output.parts:
        return False
    return _is_git_ignored(Path("output")) and _is_git_ignored(Path("output") / relative_to_output)


def _choose_workdir(value: str | None) -> Path:
    if value is None:
        requested = Path(tempfile.mkdtemp(prefix="dftw-si650-"))
    else:
        requested = Path(value).expanduser()
    requested_path = requested if requested.is_absolute() else Path.cwd() / requested
    _reject_link_chain(requested_path)
    root = requested.resolve()
    try:
        root.relative_to(REPOSITORY_ROOT)
    except ValueError:
        pass
    else:
        if not _is_allowed_repository_output_path(root):
            raise DemoError(
                "Choose a work directory outside the repository checkout or inside its ignored output directory."
            )
    return root


def _prepare_workdir(root: Path) -> tuple[Path, Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    _reject_link_chain(root)
    inbox = root / "inbox"
    home = root / "home"
    output = root / "output"
    for directory in (inbox, home, output):
        _reject_link_chain(directory)
        if directory.exists() and _is_link(directory):
            raise DemoError("The inbox, home, and output directories must not be links.")
        if directory.exists() and any(directory.iterdir()):
            raise DemoError(f"The {directory.name} directory already contains files; choose a fresh work directory.")
        directory.mkdir(parents=True, exist_ok=True)
        _reject_link_chain(directory)
    resolved_directories = [directory.resolve() for directory in (inbox, home, output)]
    for index, directory in enumerate(resolved_directories):
        if any(
            directory.is_relative_to(other) or other.is_relative_to(directory)
            for other_index, other in enumerate(resolved_directories)
            if other_index != index
        ):
            raise DemoError("The inbox, home, and output root must be physically separate.")
    for directory in resolved_directories:
        try:
            directory.resolve().relative_to(REPOSITORY_ROOT)
        except ValueError:
            continue
        if not _is_allowed_repository_output_path(directory):
            raise DemoError("Input, home, and output paths must stay outside tracked repository directories.")
    return inbox, home, output


def _number(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format(value, ".12g")
    return str(value)


def _poscar_text(case: dict[str, Any]) -> str:
    structure = case["structure"]
    rows = ["Synthetic diamond Si primitive cell; data_origin=synthetic", "1.0"]
    rows.extend(" ".join(_number(value) for value in vector) for vector in structure["lattice_vectors_angstrom"])
    rows.extend(["Si", "2", "Direct"])
    rows.extend(" ".join(_number(value) for value in site["fractional"]) for site in structure["sites"])
    return "\n".join(rows) + "\n"


def _incar_text(parameters: dict[str, Any]) -> str:
    rows = []
    for key, value in parameters.items():
        formatted = (".TRUE." if value else ".FALSE.") if isinstance(value, bool) else _number(value)
        rows.append(f"{key} = {formatted}\n")
    return "".join(rows)


def _kpoints_text(specification: dict[str, Any]) -> str:
    if specification["kind"] == "gamma_mesh":
        divisions = " ".join(str(value) for value in specification["divisions"])
        return f"Synthetic Si Gamma mesh\n0\nGamma\n{divisions}\n0 0 0\n"
    rows = [
        "Synthetic Si line-mode path",
        str(specification["points_per_segment"]),
        "Line-mode",
        "Reciprocal",
    ]
    for index, segment in enumerate(specification["segments"]):
        if index:
            rows.append("")
        start = " ".join(_number(value) for value in segment["start"])
        end = " ".join(_number(value) for value in segment["end"])
        rows.extend([f"{start} ! {segment['start_label']}", f"{end} ! {segment['end_label']}"])
    return "\n".join(rows) + "\n"


def _write_vasp_array(parent: ET.Element, name: str, rows: list[list[Any]]) -> ET.Element:
    array = ET.SubElement(parent, "varray", {"name": name})
    for row in rows:
        ET.SubElement(array, "v").text = " ".join(_number(value) for value in row)
    return array


def _write_structure(parent: ET.Element, case: dict[str, Any], *, name: str | None = None) -> ET.Element:
    attributes = {"name": name} if name else {}
    structure = ET.SubElement(parent, "structure", attributes)
    crystal = ET.SubElement(structure, "crystal")
    _write_vasp_array(crystal, "basis", case["structure"]["lattice_vectors_angstrom"])
    _write_vasp_array(structure, "positions", [site["fractional"] for site in case["structure"]["sites"]])
    return structure


def _write_scalar(parent: ET.Element, name: str, value: Any) -> None:
    if isinstance(value, bool):
        kind = "logical"
    elif isinstance(value, int):
        kind = "int"
    elif isinstance(value, float):
        kind = "float"
    else:
        kind = "string"
    ET.SubElement(parent, "i", {"name": name, "type": kind}).text = _number(value)


def _write_atominfo(parent: ET.Element) -> None:
    atominfo = ET.SubElement(parent, "atominfo")
    atoms = ET.SubElement(atominfo, "array", {"name": "atoms"})
    ET.SubElement(atoms, "dimension", {"dim": "1"}).text = "ion"
    ET.SubElement(atoms, "field", {"type": "string"}).text = "element"
    ET.SubElement(atoms, "field", {"type": "int"}).text = "atomtype"
    atom_set = ET.SubElement(atoms, "set")
    for _ in range(2):
        row = ET.SubElement(atom_set, "rc")
        ET.SubElement(row, "c").text = "Si"
        ET.SubElement(row, "c").text = "1"

    types = ET.SubElement(atominfo, "array", {"name": "atomtypes"})
    ET.SubElement(types, "dimension", {"dim": "1"}).text = "type"
    for label in ("atoms", "element", "mass", "valence", "metadata"):
        ET.SubElement(types, "field", {"type": "string"}).text = label
    type_set = ET.SubElement(types, "set")
    row = ET.SubElement(type_set, "rc")
    for value in ("2", "Si", "28.085", "4", "synthetic metadata only; no POTCAR body"):
        ET.SubElement(row, "c").text = value


def _write_kpoint_data(parent: ET.Element, specification: dict[str, Any]) -> None:
    kpoints = ET.SubElement(parent, "kpoints")
    mode = "Gamma" if specification["kind"] == "gamma_mesh" else "Reciprocal"
    generation = ET.SubElement(kpoints, "generation", {"param": mode})
    if specification["kind"] == "gamma_mesh":
        ET.SubElement(generation, "v", {"name": "divisions"}).text = " ".join(
            str(value) for value in specification["divisions"]
        )
        ET.SubElement(generation, "v", {"name": "usershift"}).text = "0 0 0"
    _write_vasp_array(kpoints, "kpointlist", specification["points_fractional"])
    _write_vasp_array(kpoints, "weights", [[value] for value in specification["weights"]])


def _write_eigenvalues(parent: ET.Element, states: list[dict[str, Any]]) -> None:
    eigenvalues = ET.SubElement(parent, "eigenvalues")
    array = ET.SubElement(eigenvalues, "array")
    for index, label in enumerate(("spin", "kpoint", "band"), start=1):
        ET.SubElement(array, "dimension", {"dim": str(index)}).text = label
    ET.SubElement(array, "field").text = "energy"
    ET.SubElement(array, "field").text = "occ."
    outer = ET.SubElement(array, "set")
    spin = ET.SubElement(outer, "set", {"comment": "spin 1"})
    for state in states:
        kset = ET.SubElement(spin, "set", {"comment": f"kpoint {state['index']}"})
        for energy, occupation in zip(state["energies_eV"], state["occupations"], strict=True):
            ET.SubElement(kset, "r").text = f"{_number(energy)} {_number(occupation)}"


def _write_dos(parent: ET.Element, case: dict[str, Any]) -> None:
    data = case["electronic_structure"]["dos"]
    dos = ET.SubElement(parent, "dos")
    ET.SubElement(dos, "i", {"name": "efermi", "type": "float"}).text = _number(
        case["electronic_structure"]["fermi_energy_eV"]
    )
    total = ET.SubElement(dos, "total")
    array = ET.SubElement(total, "array")
    ET.SubElement(array, "dimension", {"dim": "1"}).text = "gridpoints"
    ET.SubElement(array, "dimension", {"dim": "2"}).text = "spin"
    for field in ("energy", "total", "integrated"):
        ET.SubElement(array, "field").text = field
    root_set = ET.SubElement(array, "set")
    spin_set = ET.SubElement(root_set, "set", {"comment": "spin 1"})
    for energy, density, integrated in zip(
        data["energy_grid_eV"], data["total_density_states_per_eV"], data["integrated_states"], strict=True
    ):
        ET.SubElement(spin_set, "r").text = " ".join(_number(value) for value in (energy, density, integrated))

    partial = ET.SubElement(dos, "partial")
    partial_array = ET.SubElement(partial, "array")
    for index, label in enumerate(("gridpoints", "ion", "orbital"), start=1):
        ET.SubElement(partial_array, "dimension", {"dim": str(index)}).text = label
    ET.SubElement(partial_array, "field").text = "energy"
    for orbital in data["projected_orbitals"]:
        ET.SubElement(partial_array, "field").text = orbital
    partial_root = ET.SubElement(partial_array, "set")
    for site_index in range(1, 3):
        site_set = ET.SubElement(partial_root, "set", {"comment": f"ion {site_index}"})
        site_spin = ET.SubElement(site_set, "set", {"comment": "spin 1"})
        for point, energy in enumerate(data["energy_grid_eV"]):
            values = [data["per_site_projection_states_per_eV"][orbital][point] for orbital in data["projected_orbitals"]]
            ET.SubElement(site_spin, "r").text = " ".join(_number(value) for value in [energy, *values])


def _write_vasprun(path: Path, case: dict[str, Any], stage: dict[str, Any]) -> None:
    root = ET.Element("modeling")
    generator = ET.SubElement(root, "generator")
    _write_scalar(generator, "program", "vasp")
    _write_scalar(generator, "version", case["vasp_format_target"])
    incar = ET.SubElement(root, "incar")
    for key, value in stage["incar"].items():
        _write_scalar(incar, key, value)
    parameters = ET.SubElement(root, "parameters")
    reported = ET.SubElement(parameters, "separator", {"name": "electronic"})
    for key, value in stage["incar"].items():
        _write_scalar(reported, key, value)
    _write_kpoint_data(root, stage["kpoints"])
    _write_atominfo(root)
    _write_structure(root, case, name="initialpos")

    for total_energy, scf_energies in zip(
        stage["ionic_energies_eV"], stage["scf_energies_by_ionic_step_eV"], strict=True
    ):
        calculation = ET.SubElement(root, "calculation")
        for scf_energy in scf_energies:
            scstep = ET.SubElement(calculation, "scstep")
            energy = ET.SubElement(scstep, "energy")
            for name in ("e_fr_energy", "e_wo_entrp", "e_0_energy"):
                _write_scalar(energy, name, scf_energy)
        energy = ET.SubElement(calculation, "energy")
        for name in ("e_fr_energy", "e_wo_entrp", "e_0_energy"):
            _write_scalar(energy, name, total_energy)
        _write_structure(calculation, case)
        forces = ET.SubElement(calculation, "varray", {"name": "forces"})
        for vector in ((0.01, 0.0, 0.0), (-0.01, 0.0, 0.0)):
            ET.SubElement(forces, "v").text = " ".join(_number(value) for value in vector)

    _write_structure(root, case, name="finalpos")
    states = case["electronic_structure"]["bands"]["states_by_kpoint"]
    if stage["kpoints"]["kind"] == "gamma_mesh":
        states = states[:1]
        for index, state in enumerate(states, start=1):
            state["index"] = index
    else:
        states = [dict(state, index=index) for index, state in enumerate(states, start=1)]
    _write_eigenvalues(root, states)
    _write_dos(root, case)
    _write_scalar(root, "converged_electronic", True)
    ET.indent(root, space="  ")
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def _write_doscar(path: Path, case: dict[str, Any]) -> None:
    dos = case["electronic_structure"]["dos"]
    energies = dos["energy_grid_eV"]
    fermi = case["electronic_structure"]["fermi_energy_eV"]
    lines = [
        "2 2 1",
        "Synthetic diamond Si primitive cell",
        "Synthetic VASP 6.5.0 DOSCAR header",
        "Synthetic VASP 6.5.0 DOSCAR header",
        "Synthetic VASP 6.5.0 DOSCAR header",
        f"{energies[-1]:g} {energies[0]:g} {len(energies)} {fermi:.12f}",
    ]
    for energy, density, integrated in zip(
        energies, dos["total_density_states_per_eV"], dos["integrated_states"], strict=True
    ):
        lines.append(f"{energy:g} {density:.12g} {integrated:.12g}")
    orbitals = dos["projected_orbitals"]
    for _site in range(2):
        lines.append(f"{energies[-1]:g} {energies[0]:g} {len(energies)} {fermi:.12f}")
        for point, energy in enumerate(energies):
            values = [dos["per_site_projection_states_per_eV"][orbital][point] for orbital in orbitals]
            lines.append(" ".join([f"{energy:g}", *(f"{value:.12g}" for value in values)]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _write_eigenval(path: Path, case: dict[str, Any], stage: dict[str, Any]) -> None:
    bands = case["electronic_structure"]["bands"]
    kpoints = stage["kpoints"]["points_fractional"]
    states = bands["states_by_kpoint"]
    lines = ["8 8 1 1", "Synthetic Si EIGENVAL", "Synthetic VASP 6.5.0", "Synthetic ISPIN=1", "Synthetic bands"]
    lines.append(f"8 {len(kpoints)} {bands['band_count']}")
    for coordinate, state in zip(kpoints, states, strict=True):
        lines.extend(["", " ".join([*(_number(value) for value in coordinate), "0.0"])])
        for band_index, (energy, occupation) in enumerate(
            zip(state["energies_eV"], state["occupations"], strict=True), start=1
        ):
            lines.append(f"{band_index} {_number(energy)} {_number(occupation)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _write_procar(path: Path, case: dict[str, Any]) -> None:
    states = case["electronic_structure"]["bands"]["states_by_kpoint"]
    orbitals = case["electronic_structure"]["dos"]["projected_orbitals"]
    labels = " ".join(orbitals)
    lines = [
        "PROCAR lm decomposed",
        f"# of k-points: {len(states)} # of bands: {case['electronic_structure']['bands']['band_count']} # of ions: 2",
    ]
    for k_index, state in enumerate(states, start=1):
        coordinate = " ".join(_number(value) for value in state["fractional"])
        lines.append(f"k-point {k_index} : {coordinate} weight = 0")
        for band_index, (energy, occupation) in enumerate(
            zip(state["energies_eV"], state["occupations"], strict=True), start=1
        ):
            lines.extend([
                f"band {band_index} # energy {_number(energy)} # occ. {_number(2 * occupation)}",
                "",
                f"ion {labels} tot",
            ])
            totals = [0.0] * len(orbitals)
            for site_index in (1, 2):
                weights = [0.05 / site_index, 0.1 / site_index, 0.1 / site_index, 0.1 / site_index, *([0.0] * 5)]
                totals = [left + right for left, right in zip(totals, weights, strict=True)]
                lines.append(f"{site_index} " + " ".join([*(f"{value:.8g}" for value in weights), f"{sum(weights):.8g}"]))
            lines.append("tot " + " ".join([*(f"{value:.8g}" for value in totals), f"{sum(totals):.8g}"]))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _write_oszicar(path: Path, stage: dict[str, Any]) -> None:
    lines: list[str] = []
    previous = None
    for ionic_step, (ionic_energy, scf_values) in enumerate(
        zip(stage["ionic_energies_eV"], stage["scf_energies_by_ionic_step_eV"], strict=True), start=1
    ):
        for scf_step, scf_energy in enumerate(scf_values, start=1):
            lines.append(f"DAV: {scf_step:3d} {scf_energy: .8f}")
        delta = 0.0 if previous is None else ionic_energy - previous
        lines.append(
            f"{ionic_step:4d} F= {ionic_energy: .8E} E0= {ionic_energy: .8E} d E ={delta: .8E}"
        )
        previous = ionic_energy
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _write_outcar(path: Path, case: dict[str, Any], stage: dict[str, Any]) -> None:
    final_energy = stage["ionic_energies_eV"][-1]
    lines = [
        " vasp.6.5.0 15Apr",
        " NIONS = 2",
        " ISPIN = 1",
        " NELECT = 8.0",
        " ENCUT = 400.0 eV",
        " GGA = PE",
        " ICHARG = 2",
        " LSORBIT = F",
        " LNONCOLLINEAR = F",
        " LHFCALC = F",
        " ISMEAR = 0",
        " SIGMA = 0.05",
        " EDIFF = 0.000001",
        " NELM = 60",
        f" NSW = {stage['incar']['NSW']}",
        f" IBRION = {stage['incar']['IBRION']}",
        f" E-fermi : {case['electronic_structure']['fermi_energy_eV']:.12f} XC(G=0):",
        " aborting loop because EDIFF is reached",
    ]
    if stage["role"] == "ionic_relaxation":
        lines.append(" reached required accuracy - stopping structural energy minimisation")
    lines.extend([
        " Elapsed time (sec): 1.0",
        " General timing and accounting informations for this job:",
        f" free  energy   TOTEN  = {final_energy: .8f} eV",
        f" energy  without entropy= {final_energy: .8f}  energy(sigma->0) = {final_energy: .8f}",
    ])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def _write_stage(inbox: Path, case: dict[str, Any], stage: dict[str, Any], poscar: bytes) -> None:
    directory = inbox / stage["id"]
    directory.mkdir()
    (directory / "POSCAR").write_bytes(poscar)
    (directory / "CONTCAR").write_bytes(poscar)
    (directory / "INCAR").write_text(_incar_text(stage["incar"]), encoding="utf-8", newline="\n")
    (directory / "KPOINTS").write_text(_kpoints_text(stage["kpoints"]), encoding="utf-8", newline="\n")
    _write_oszicar(directory / "OSZICAR", stage)
    _write_outcar(directory / "OUTCAR", case, stage)
    _write_vasprun(directory / "vasprun.xml", case, stage)
    if stage["id"] == "si-static":
        _write_doscar(directory / "DOSCAR", case)
        _write_eigenval(directory / "EIGENVAL", case, stage)
        _write_procar(directory / "PROCAR", case)


def _sha256_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _make_inputs_read_only(inbox: Path) -> None:
    for path in inbox.rglob("*"):
        if path.is_file():
            path.chmod(path.stat().st_mode & ~stat.S_IWRITE)


def _generate_inputs(inbox: Path, case: dict[str, Any]) -> None:
    stages = case["stages"]
    initial_poscar = _poscar_text(case).encode("utf-8")
    _write_stage(inbox, case, stages[0], initial_poscar)
    relaxation_contcar = (inbox / "si-relax" / "CONTCAR").read_bytes()
    _write_stage(inbox, case, stages[1], relaxation_contcar)
    if (inbox / "si-static" / "POSCAR").read_bytes() != relaxation_contcar:
        raise DemoError("si-static/POSCAR does not byte-match si-relax/CONTCAR.")
    for path in inbox.rglob("vasprun.xml"):
        ET.parse(path)
    _make_inputs_read_only(inbox)


def _result(workbench: Workbench, command: str, **parameters: Any):
    result = workbench.call(command, **parameters)
    if result.status.value in {"invalid", "error"}:
        payload = json.dumps(result.to_jsonable(), ensure_ascii=False, sort_keys=True)
        raise DemoError(f"{command} failed: {payload}")
    return result


def _record_warnings(target: list[str], result: Any) -> None:
    target.extend(str(warning) for warning in result.warnings)


def _series_metric(result: Any) -> dict[str, Any]:
    data = result.data
    series = data.get("series") or {}
    values = series.get("y") or []
    return {
        "row_count": len(values),
        "final_energy_eV": values[-1] if values else None,
        "units": series.get("y_unit"),
    }


def _electronic_metrics(workbench: Workbench, workspace_id: str, warnings: list[str]) -> dict[str, Any]:
    dos_result = _result(
        workbench,
        "electronic_structure.dos",
        workspace_id=workspace_id,
        calculation_path="si-static",
        kind="dos",
        energy_reference="calculation_fermi",
        spin="sum",
        limit=256,
    )
    _record_warnings(warnings, dos_result)
    dos_rows = dos_result.data.get("rows", [])
    if not dos_rows:
        raise DemoError("electronic_structure.dos returned no rows.")
    peak = max(dos_rows, key=lambda row: row["dos_states_per_eV"])
    reference = dos_result.data.get("analysis", {}).get("energy_reference", {})
    dos = {
        "point_count": dos_result.data.get("total_rows", len(dos_rows)),
        "energy_reference": reference.get("mode"),
        "fermi_energy_eV": reference.get("value_eV"),
        "peak_energy_eV": peak.get("energy_eV"),
        "peak_density_states_per_eV": peak.get("dos_states_per_eV"),
    }

    pdos_result = _result(
        workbench,
        "electronic_structure.dos",
        workspace_id=workspace_id,
        calculation_path="si-static",
        kind="pdos",
        energy_reference="calculation_fermi",
        spin="sum",
        elements=["Si"],
        orbitals=["s", "p"],
        group_by="orbital",
        limit=256,
    )
    _record_warnings(warnings, pdos_result)
    selection = pdos_result.data.get("analysis", {}).get("selection", {})
    pdos = {
        "point_count": pdos_result.data.get("total_rows", len(pdos_result.data.get("rows", []))),
        "selected_element": (selection.get("elements") or [None])[0],
        "selected_orbitals": selection.get("orbitals"),
    }

    gap_result = _result(
        workbench,
        "electronic_structure.band_gap",
        workspace_id=workspace_id,
        calculation_path="si-static",
        energy_reference="file",
    )
    _record_warnings(warnings, gap_result)
    gap = gap_result.data["band_gap"]
    vbm = gap.get("vbm") or {}
    cbm = gap.get("cbm") or {}
    metal_on_path = gap.get("metal_on_path")
    band_gap = {
        "scope": gap.get("scope"),
        "directness": gap.get("directness"),
        "band_gap_eV": gap.get("band_gap_eV"),
        "minimum_direct_gap_eV": gap.get("minimum_direct_gap_eV"),
        "vbm_eV": vbm.get("energy_eV"),
        "cbm_eV": cbm.get("energy_eV"),
        "is_metal": metal_on_path,
    }
    return {"dos": dos, "pdos": pdos, "band_gap": band_gap}


def _disk_row_count(path: Path, file_format: str) -> int:
    if file_format == "csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            return len(list(csv.DictReader(handle)))
    value = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(value, dict) and isinstance(value.get("rows"), list):
        return len(value["rows"])
    if isinstance(value, list):
        return len(value)
    raise DemoError(f"The exported JSON at {path.name} has no row array.")


def _export(
    workbench: Workbench,
    output_root: Path,
    warnings: list[str],
    *,
    command: str,
    output_path: str,
    file_format: str,
    parameters: dict[str, Any],
) -> dict[str, Any]:
    exported = _result(
        workbench,
        command,
        **parameters,
        format=file_format,
        output_path=output_path,
    )
    _record_warnings(warnings, exported)
    data_path = (output_root / exported.data["output_path"]).resolve()
    manifest_path = exported.data["manifest_path"]
    try:
        data_path.relative_to(output_root.resolve())
    except ValueError as exc:
        raise DemoError("An export resolved outside security.output_root.") from exc
    if not data_path.is_file():
        raise DemoError(f"The {command} data file was not created.")
    disk_rows = _disk_row_count(data_path, file_format)
    validated = _result(workbench, "data_export.validate", manifest_path=manifest_path)
    _record_warnings(warnings, validated)
    return {
        "format": file_format,
        "row_count": exported.data.get("row_count"),
        "disk_row_count": disk_rows,
        "verified": validated.data.get("verified") is True,
        "manifest_path": manifest_path,
        "output_path": exported.data.get("output_path"),
    }


def _sumo_python(value: str | None, *, probe_root: Path) -> Path:
    configured = value or os.environ.get("DFTW_SUMO_PYTHON")
    if configured is None:
        venv = REPOSITORY_ROOT / ".venv-sumo"
        candidates = (venv / "Scripts" / "python.exe", venv / "bin" / "python")
        if os.name != "nt":
            candidates = (venv / "bin" / "python", venv / "Scripts" / "python.exe")
        configured = str(next((candidate for candidate in candidates if candidate.is_file()), candidates[0]))
    path = Path(configured).expanduser()
    path = path.resolve() if os.name == "nt" else (path.parent.resolve() / path.name)
    if not path.is_file():
        raise DemoError("Sumo Python was not found; pass --sumo-python or set DFTW_SUMO_PYTHON.")
    probe = subprocess.run(
        [str(path), "-I", "-c", "import sumo; from pymatgen.io.vasp.outputs import Vasprun"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        raise DemoError("The selected Python environment cannot import Sumo and pymatgen.")
    with tempfile.TemporaryDirectory(prefix="dftw-sumo-write-probe-", dir=probe_root) as probe_directory:
        write_probe = subprocess.run(
            [str(path), "-I", "-c", "from pathlib import Path; Path('write-probe.txt').write_text('ok', encoding='utf-8')"],
            cwd=probe_directory,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    if write_probe.returncode != 0:
        raise DemoError("The selected Sumo Python cannot write to isolated temporary output directories.")
    return path


def _sumo_metrics(workbench: Workbench, output_root: Path, warnings: list[str]) -> dict[str, Any]:
    result = _result(
        workbench,
        "sumo.bandplot",
        workspace_id="si650",
        filenames=["si-static/vasprun.xml"],
        kpoints_files=["si-static/KPOINTS"],
        dos_file="si-relax/vasprun.xml",
        image_format="png",
        total_only=True,
        vbm_cbm_marker=True,
        zero_line=True,
        zero_energy=0.0,
    )
    _record_warnings(warnings, result)
    manifest_path = result.data.get("manifest_path")
    if not isinstance(manifest_path, str):
        raise DemoError("sumo.bandplot returned no manifest path.")
    manifest_file = (output_root / manifest_path).resolve()
    try:
        manifest_file.relative_to(output_root.resolve())
    except ValueError as exc:
        raise DemoError("The Sumo manifest resolved outside security.output_root.") from exc
    if not manifest_file.is_file():
        raise DemoError("sumo.bandplot did not create its manifest.")
    manifest = _load_json(manifest_file)
    output_files = manifest.get("output_files", [])
    png_files = [item for item in output_files if str(item.get("relative_path", "")).lower().endswith(".png")]
    png_paths = [item["relative_path"] for item in png_files]
    png_ok = bool(png_paths)
    for relative in png_paths:
        image_path = (output_root / relative).resolve()
        try:
            image_path.relative_to(output_root.resolve())
        except ValueError as exc:
            raise DemoError("A Sumo image resolved outside security.output_root.") from exc
        png_ok = png_ok and image_path.is_file() and image_path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    validated = _result(workbench, "sumo.validate", manifest_path=manifest_path)
    _record_warnings(warnings, validated)
    return {
        "run_id": result.data.get("run_id"),
        "manifest_path": manifest_path,
        "png_paths": png_paths,
        "png_generated": png_ok,
        "manifest_verified": validated.data.get("verified") is True,
        "verified": result.data.get("verified") is True and validated.data.get("verified") is True,
        "visual_reviewed": result.data.get("visual_reviewed"),
    }


def _mcp_metrics(config: Config, output_root: Path) -> dict[str, Any]:
    """Use the SDK client and two independent stdio servers. Never inherit an operator's config."""
    import asyncio
    from contextlib import asynccontextmanager

    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError as exc:
        raise DemoError("Use a Python environment with the project's mcp extra or omit --with-mcp.") from exc

    stage = "starting the producer"
    table_path = "demo/si-relax/structure.csv"

    @asynccontextmanager
    async def connect(settings: Config):
        server = StdioServerParameters(
            command=sys.executable,
            args=[
                "-B", "-P", "-m", "dft_workbench",
                "--home", str(settings.home), "--config", str(settings.config_path), "mcp", "serve",
            ],
            env={
                "PYTHONPATH": str(REPOSITORY_ROOT / "src"),
                "PYTHONUTF8": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            cwd=REPOSITORY_ROOT,
        )
        async with stdio_client(server) as streams, ClientSession(*streams, read_timeout_seconds=135) as session:
            await session.initialize()
            tools = {tool.name for tool in (await session.list_tools()).tools}
            yield session, tools

    async def call(session: ClientSession, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        nonlocal stage
        stage = name
        result = await session.call_tool(name, arguments)
        payload = result.structured_content
        if not isinstance(payload, dict) or json.loads(result.content[0].text) != payload:
            raise DemoError("MCP response representations disagree.")
        if result.is_error or payload["status"] != "ok":
            raise DemoError("MCP did not return the expected complete result.")
        return payload["data"]

    async def workflow() -> dict[str, Any]:
        nonlocal stage
        workspace = {"workspace_id": "si650"}
        structure = {**workspace, "calculation_path": "si-relax", "source": "CONTCAR"}
        async with connect(config) as (producer, tools):
            if not {"vasp_scan_workspace", "structure_analysis_distance", "data_export_export_table"} <= tools:
                raise DemoError("The producer tool list is incomplete.")
            scan = await call(producer, "vasp_scan_workspace", {**workspace, "fingerprint": "p0_sha256"})
            distance = await call(producer, "structure_analysis_distance", {**structure, "site_a": 1, "site_b": 2})
            exported = await call(
                producer, "data_export_export_table",
                {**structure, "dataset": "structure", "format": "csv", "output_path": table_path},
            )

        stage = "checking the structure export"
        manifest = table_path + ".manifest.json"
        if exported["output_path"] != table_path or exported["manifest_path"] != manifest:
            raise DemoError("Unexpected structure output paths.")
        rows = _disk_row_count(output_root / table_path, "csv")
        stage = "starting the independent reader"
        reader_home = config.home / "mcp-reader"
        reader_home.mkdir()
        reader = Config.load(home=reader_home, config_path=reader_home / "config.toml")
        reader.raw["security"]["output_root"] = str(output_root)
        reader.save()
        async with connect(reader) as (consumer, tools):
            if "structure_analysis_distance" in tools or "data_export_validate" not in tools:
                raise DemoError("The reader tool list is unexpected.")
            stage = "checking source isolation"
            denied = await consumer.call_tool("vasp_scan_workspace", workspace)
            source_denied = denied.is_error and denied.structured_content["errors"][0]["code"] == "WORKSPACE_NOT_FOUND"
            if not source_denied:
                raise DemoError("The reader should have no registered source workspace.")
            verified = await call(consumer, "data_export_validate", {"manifest_path": manifest})
        return {
            "hashed": scan["fingerprints"]["hashed"],
            "skipped": scan["fingerprints"]["skipped"],
            "duplicate_groups": len(scan["fingerprints"]["identical_p0_groups"]),
            "distance_A": distance["distance_A"],
            "row_count": exported["row_count"],
            "disk_row_count": rows,
            "reader_source_denied": source_denied,
            "verified": verified["verified"],
            "scientific_status": verified["status"],
            "manifest_path": manifest,
        }

    try:
        return asyncio.run(workflow())
    except Exception as exc:
        raise DemoError(
            f"MCP demo failed during {stage}. Check the project's mcp extra and use a fresh workdir."
        ) from exc


def _matches(expected: Any, actual: Any, prefix: str = "") -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return [{"field": prefix or "$", "ok": False, "expected": expected, "actual": actual}]
        for key, value in expected.items():
            field = f"{prefix}.{key}" if prefix else key
            if key not in actual:
                checks.append({"field": field, "ok": False, "expected": value, "actual": None})
            else:
                checks.extend(_matches(value, actual[key], field))
        return checks
    if isinstance(expected, list):
        ok = isinstance(actual, list) and len(expected) == len(actual)
        if ok:
            for index, value in enumerate(expected):
                checks.extend(_matches(value, actual[index], f"{prefix}[{index}]"))
            return checks
        return [{"field": prefix, "ok": False, "expected": expected, "actual": actual}]
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        ok = isinstance(actual, (int, float)) and not isinstance(actual, bool) and math.isclose(
            float(expected), float(actual), rel_tol=0.0, abs_tol=1e-12
        )
    else:
        ok = expected == actual
    return [] if ok else [{"field": prefix, "ok": False, "expected": expected, "actual": actual}]


def _run(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    if args.with_mcp and importlib.util.find_spec("mcp") is None:
        raise DemoError("Use a Python environment with the project's mcp extra or omit --with-mcp.")
    case = _load_json(CASE_PATH)
    expected = _load_json(EXPECTED_PATH)
    workdir = _choose_workdir(args.workdir)
    inbox, home, output_root = _prepare_workdir(workdir)
    _generate_inputs(inbox, case)
    before_hashes = _sha256_tree(inbox)

    enabled_plugins = ["vasp", "data_export", "electronic_structure"]
    if args.with_mcp:
        enabled_plugins.append("structure_analysis")
    sumo_python = None
    if args.with_sumo:
        enabled_plugins.append("sumo")
        sumo_python = _sumo_python(args.sumo_python, probe_root=output_root)
    config = Config.load(home=home, config_path=home / "config.toml")
    config.raw["security"]["output_root"] = str(output_root.resolve())
    if sumo_python is not None:
        config.raw.setdefault("plugins", {})["sumo"] = {"python_executable": str(sumo_python)}
    config.save()
    config = Config.load(home=home, config_path=home / "config.toml")
    config.set_enabled_plugins(enabled_plugins)
    workbench = Workbench(config=config)
    workbench.runtime.workspaces.add(name="Synthetic Si 6.5.0", path=inbox, workspace_id="si650")

    basic_warnings: list[str] = []
    started = time.perf_counter()
    scan = _result(workbench, "vasp.scan_workspace", workspace_id="si650")
    _record_warnings(basic_warnings, scan)
    scan_count = scan.data.get("count")

    inspections: dict[str, Any] = {}
    convergences: dict[str, Any] = {}
    series_metrics: dict[str, Any] = {}
    for stage in case["stages"]:
        stage_id = stage["id"]
        inspected = _result(
            workbench,
            "vasp.inspect_calculation",
            workspace_id="si650",
            calculation_path=stage_id,
        )
        inspections[stage_id] = inspected.status.value
        _record_warnings(basic_warnings, inspected)
    for stage in case["stages"]:
        stage_id = stage["id"]
        convergence = _result(
            workbench,
            "vasp.check_convergence",
            workspace_id="si650",
            calculation_path=stage_id,
        )
        convergences[stage_id] = convergence.data["convergence"]
        _record_warnings(basic_warnings, convergence)
    for stage in case["stages"]:
        stage_id = stage["id"]
        series_metrics[stage_id] = {}
        for series_name in ("ionic_energy", "scf_energy"):
            extracted = _result(
                workbench,
                "vasp.extract_series",
                workspace_id="si650",
                calculation_path=stage_id,
                series_name=series_name,
            )
            series_metrics[stage_id][series_name] = _series_metric(extracted)
            _record_warnings(basic_warnings, extracted)

    electronic = _electronic_metrics(workbench, "si650", basic_warnings)
    exports = {
        "ionic_energy_csv": _export(
            workbench,
            output_root,
            basic_warnings,
            command="data_export.export",
            output_path="demo/si-relax/ionic-energy.csv",
            file_format="csv",
            parameters={"workspace_id": "si650", "calculation_path": "si-relax", "series_name": "ionic_energy"},
        ),
        "scf_energy_json": _export(
            workbench,
            output_root,
            basic_warnings,
            command="data_export.export",
            output_path="demo/si-static/scf-energy.json",
            file_format="json",
            parameters={"workspace_id": "si650", "calculation_path": "si-static", "series_name": "scf_energy"},
        ),
        "dos_csv": _export(
            workbench,
            output_root,
            basic_warnings,
            command="data_export.export_electronic",
            output_path="demo/si-static/dos.csv",
            file_format="csv",
            parameters={
                "workspace_id": "si650",
                "calculation_path": "si-static",
                "dataset": "dos",
                "energy_reference": "calculation_fermi",
                "spin": "sum",
            },
        ),
    }
    basic_elapsed = time.perf_counter() - started
    after_basic_hashes = _sha256_tree(inbox)
    basic_hashes_match = before_hashes == after_basic_hashes

    metrics: dict[str, Any] = {
        "workspace_scan": {"calculation_count": scan_count},
        "calculations": {
            stage["id"]: {
                "inspection_status": inspections[stage["id"]],
                "convergence": {
                    key: convergences[stage["id"]].get(key)
                    for key in ("electronic", "ionic", "completed")
                },
                **series_metrics[stage["id"]],
            }
            for stage in case["stages"]
        },
        "electronic_structure": electronic,
        "exports": {
            key: {field: value[field] for field in ("format", "row_count", "disk_row_count", "verified")}
            for key, value in exports.items()
        },
        "input_integrity": {"verified": basic_hashes_match},
    }
    input_integrity = {
        "verified": basic_hashes_match,
        "before_sha256": before_hashes,
        "after_basic_sha256": after_basic_hashes,
    }

    sumo_warnings: list[str] = []
    sumo_data = None
    if args.with_sumo:
        sumo_data = _sumo_metrics(workbench, output_root, sumo_warnings)
        after_sumo_hashes = _sha256_tree(inbox)
        input_integrity["after_sumo_sha256"] = after_sumo_hashes
        input_integrity["verified"] = input_integrity["verified"] and after_sumo_hashes == before_hashes
        metrics["input_integrity"]["verified"] = input_integrity["verified"]
        metrics["sumo"] = sumo_data

    assertion_spec = dict(expected["assertions"])
    if args.with_mcp:
        metrics["mcp"] = _mcp_metrics(config, output_root)
        after_mcp_hashes = _sha256_tree(inbox)
        input_integrity["after_mcp_sha256"] = after_mcp_hashes
        input_integrity["verified"] = input_integrity["verified"] and after_mcp_hashes == before_hashes
        metrics["input_integrity"]["verified"] = input_integrity["verified"]
    else:
        assertion_spec.pop("mcp", None)
    if not args.with_sumo:
        assertion_spec.pop("sumo", None)
    comparisons = _matches(assertion_spec, metrics)
    expected_warning_list = expected.get("expected_warnings", {}).get("basic", [])
    if basic_warnings != expected_warning_list:
        comparisons.append({
            "field": "warnings.basic",
            "ok": False,
            "expected": expected_warning_list,
            "actual": basic_warnings,
        })
    if args.with_sumo:
        expected_sumo_warnings = expected.get("expected_warnings", {}).get("sumo", [])
        if sumo_warnings != expected_sumo_warnings:
            comparisons.append({
                "field": "warnings.sumo",
                "ok": False,
                "expected": expected_sumo_warnings,
                "actual": sumo_warnings,
            })

    summary = {
        "schema_version": "1.0",
        "case_id": case["case_id"],
        "data_origin": case["data_origin"],
        "vasp_format_target": case["vasp_format_target"],
        "success": not comparisons,
        **metrics,
        "warnings": {"basic": basic_warnings, "sumo": sumo_warnings},
        "input_integrity": input_integrity,
        "basic_workflow_elapsed_seconds": round(basic_elapsed, 6),
        "sumo": sumo_data,
        "assertions": comparisons,
        "non_fixed_fields": expected.get("non_fixed_fields", []),
    }
    return summary, 0 if summary["success"] else 1


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workdir",
        help="Fresh work directory outside the repository or inside its ignored output directory; defaults to a system temp directory.",
    )
    parser.add_argument(
        "--with-mcp", action="store_true",
        help="Use two local MCP servers to analyze Si and verify an exported table without the source workspace.",
    )
    parser.add_argument("--with-sumo", action="store_true", help="Run the optional band plus total DOS plot workflow.")
    parser.add_argument("--sumo-python", help="Python executable containing the optional Sumo backend.")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable run summary.")
    args = parser.parse_args(argv)
    if args.sumo_python and not args.with_sumo:
        parser.error("--sumo-python requires --with-sumo.")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        summary, return_code = _run(args)
    except Exception as exc:
        if args.json:
            print(json.dumps({"schema_version": "1.0", "success": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, allow_nan=False, indent=2))
    else:
        print(f"Synthetic Si demonstration {'passed' if summary['success'] else 'failed'}.")
        print(f"Basic workflow: {summary['basic_workflow_elapsed_seconds']} s")
        if args.with_mcp:
            mcp = summary["mcp"]
            print(f"Si distance is {mcp['distance_A']:.6f} angstrom. Independent verification returned {mcp['verified']}.")
            print(f"Manifest under the demo output directory is {mcp['manifest_path']}.")
        if not summary["success"]:
            print(json.dumps(summary["assertions"], ensure_ascii=False, indent=2), file=sys.stderr)
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
