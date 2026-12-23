"""Source-bound audit for neutral static energy terms with different compositions."""

from __future__ import annotations

import hashlib
import itertools
import math
import stat
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import PAGE_BYTES
from ...core.provenance import source_file
from .comparison_policy import (
    LATTICE_TOLERANCE_ANGSTROM,
    POLICY_FIELDS,
    POLICY_VERSION,
    UNSUPPORTED_ACTIVE_FIELDS,
    _coordinates,
    _finite_number,
    _fractional_equal,
    _matrix,
    _verified_default_pbe_xc_projection,
    _version_state,
    evaluate_term_settings,
    parameter_values_equal,
    regular_gamma_mesh,
    values_equal,
)
from .services import P0_FILES, VaspService
from .stage_handoff import _guard_calculation
from .static_geometry import MatchBudget, same_static_geometry

COMMAND = "vasp.audit_static_terms"
POLICY = "neutral-static-pbe-v1"
_MAX_GROUP_BYTES = 256 * 1024 * 1024
_REQUIRED_FILES = {"POSCAR", "INCAR", "OUTCAR", "vasprun.xml", "KPOINTS"}
_EXPECTED = {
    "NSW": 0, "IBRION": -1, "LHFCALC": False, "LDAU": False, "LSORBIT": False,
    "LNONCOLLINEAR": False, "ISPIN": 1, "ISMEAR": 0, "LUSE_VDW": False,
    "LDIPOL": False, "IDIPOL": 0, "EFIELD": 0, "I_CONSTRAINED_M": 0,
    "IALGO": 38,
}
_UNSUPPORTED_REQUESTS = {
    "EFIELD_PEAD", "DIPOL", "LSOL", "LVDW", "LSPIRAL", "QSPIRAL",
    "KSPACING", "ML_LMLFF", "I_CONSTRAINED_M_SLOW", "LDAUTYPE", "LDAUL", "LDAUJ", "LDAUU",
}


@dataclass
class Findings:
    """Accumulate finite policy codes without leaking parser text or raw values."""

    conflicts: dict[str, set[int]] = field(default_factory=dict)
    unknowns: dict[str, set[int]] = field(default_factory=dict)

    def conflict(self, code: str, *indices: int) -> None:
        self.conflicts.setdefault(code, set()).update(indices)

    def unknown(self, code: str, *indices: int) -> None:
        self.unknowns.setdefault(code, set()).update(indices)

    @staticmethod
    def rows(items: dict[str, set[int]]) -> list[dict[str, Any]]:
        return [{"code": code, "input_indices": sorted(items[code])} for code in sorted(items)]


def _valid_lattice(lattice: Any) -> bool:
    rows = _matrix(lattice)
    if rows is None or any(abs(value) > 1e6 for row in rows for value in row):
        return False
    (a, b, c), (d, e, f), (g, h, i) = rows
    determinant = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return abs(determinant) > max(1e-12, 1e-9 * math.prod(math.hypot(*row) for row in rows))


def _geometry(record: dict, xml: dict, outcar: dict, issues: Findings) -> dict:
    index = record["requested_index"]
    initial = record.get("structure_initial") or {}
    structures = xml.get("structures") or []
    if initial.get("source_file") != "POSCAR" or len(structures) != 1:
        issues.unknown("geometry.static_pair", index)
        return {}
    species = initial.get("species")
    positions = _coordinates(initial.get("fractional_coordinates"))
    if (not species or not positions or len(species) != len(positions)
            or not _valid_lattice(initial.get("lattice"))):
        issues.unknown("geometry.invalid", index)
        return {}
    if outcar.get("nions") != len(species):
        issues.unknown("geometry.nions", index)
    if record["files"]["CONTCAR"]["present"]:
        final = record.get("structure_final") or {}
        if final.get("source_file") != "CONTCAR":
            issues.unknown("geometry.contcar_unreadable", index)
        else:
            structures = [*structures, final]
    for other in structures:
        if (other.get("species") != species
                or not values_equal(initial["lattice"], other.get("lattice"), LATTICE_TOLERANCE_ANGSTROM)
                or not _fractional_equal(positions, other.get("fractional_coordinates"))):
            issues.conflict("geometry.static_disagreement", index)
    return initial


def _potentials(
    record: dict, structure: dict, xml: dict, outcar: dict, issues: Findings
) -> dict[str, dict]:
    """Bind each potential to one unique, contiguous species group and neutral valence."""
    index = record["requested_index"]
    metadata = record.get("potcar_metadata") or {}
    neutral = outcar.get("neutral_cell") or {}
    valence, counts = neutral.get("valence"), neutral.get("counts")
    species = structure.get("species") or []
    groups = [(name, len(list(group))) for name, group in itertools.groupby(species)]
    if (metadata.get("evidence_kind") != "outcar_potcar_headers_weak"
            or not groups or len(groups) != len(metadata["titel"])
            or not valence or len(valence) != len(groups) or not counts
            or not xml.get("potential_titles")):
        issues.unknown("potential.mapping", index)
        return {}
    if not all(title.startswith("PAW_PBE ") for title in metadata["titel"]):
        issues.unknown("potential.unreviewed_family", index)
    if metadata["titel"] != [" ".join(item.split()) for item in xml["potential_titles"]]:
        issues.conflict("potential.xml_disagreement", index)
        return {}
    if counts != [count for _, count in groups]:
        issues.conflict("potential.atom_counts", index)
        return {}
    electrons = xml["parameters"].get("NELECT")
    observed = (outcar.get("magnetization") or {}).get("number_of_electron")
    if (not _finite_number(electrons) or not _finite_number(observed)
            or any(charge > 118 for charge in valence)):
        issues.unknown("charge.electrons", index)
    elif not values_equal(electrons, math.sumprod(counts, valence), 1e-6):
        issues.conflict("charge.non_neutral", index)
    elif not values_equal(observed, electrons, 1e-4):
        issues.conflict("charge.outcar_disagreement", index)
    return {
        element: {
            "titel": metadata["titel"][pos],
            "enmax_eV": metadata["enmax"][pos],
            "valence_electrons": valence[pos],
        }
        for pos, (element, _) in enumerate(groups)
    }


def _settings(record: dict, xml: dict, outcar: dict, issues: Findings) -> None:
    index = record["requested_index"]
    _, version = _version_state(record)
    if outcar.get("vasp_version_marker_count") != 1:
        issues.unknown("version.single_run", index)
    if not xml.get("vasp_version"):
        issues.unknown("version.xml_unavailable", index)
    request = record["parameters"] if record["parameters_source"] == "INCAR" else {}
    echoed = xml.get("requested") or {}
    reported = xml.get("parameters") or {}
    if (not _verified_default_pbe_xc_projection(record, version)
            or not isinstance(reported.get("GGA"), str) or reported["GGA"].casefold() != "pe"):
        issues.unknown("method.default_pbe", index)
    if not request or not echoed:
        issues.unknown("request.echo_missing", index)
    else:
        for key in POLICY_FIELDS | set(UNSUPPORTED_ACTIVE_FIELDS):
            if (key in request) != (key in echoed) or not parameter_values_equal(key, request.get(key), echoed.get(key)):
                issues.conflict(f"request.xml_disagreement.{key}", index)
    if _UNSUPPORTED_REQUESTS.intersection(request.keys() | echoed.keys()):
        issues.unknown("method.unsupported_request", index)
    for key, expected in _EXPECTED.items():
        if key not in reported:
            issues.unknown(f"method.missing.{key}", index)
        elif not values_equal(reported[key], expected):
            if key in {"NSW", "IBRION"}:
                issues.conflict("ionic_protocol.not_static", index)
            else:
                issues.unknown(f"method.unsupported.{key}", index)
    for key in ("NSW", "IBRION"):
        if key in outcar.get("parameter_conflicts", []) or (key in outcar.get("parameters", {})
                and key in reported and not values_equal(outcar["parameters"][key], reported[key])):
            issues.conflict(f"method.outcar_disagreement.{key}", index)
    if request.get("ALGO") != "Normal":
        issues.unknown("method.normal_required", index)
    for key in ("SIGMA", "EDIFF", "NELM", "NELECT", "ENMAX"):
        if not _finite_number(reported.get(key)) or reported[key] <= 0:
            issues.unknown(f"method.positive.{key}", index)
    if not _finite_number(request.get("ENCUT")) or not _finite_number(reported.get("ENMAX")):
        issues.unknown("method.effective_encut", index)
    elif not values_equal(request["ENCUT"], reported["ENMAX"]):
        issues.conflict("method.effective_encut", index)
    for key in ("ADDGRID", "LASPH", "LREAL"):
        if type(reported.get(key)) is not bool:
            issues.unknown(f"method.boolean.{key}", index)
    for key in ("ICHARG", "LMAXMIX", "NELM"):
        if type(reported.get(key)) is not int:
            issues.unknown(f"method.integer.{key}", index)
    if reported.get("PREC") not in ("Accurate", "Accura", "Normal"):
        issues.unknown("method.precision", index)
    if not _finite_number(reported.get("NUPDOWN")) or reported["NUPDOWN"] != -1:
        issues.unknown("method.nupdown", index)


def _energy(record: dict, xml: dict, outcar: dict, quantity: str, issues: Findings) -> None:
    index = record["requested_index"]
    conv = record["convergence"]
    if outcar.get("warnings"):
        issues.unknown("state.outcar_diagnostics", index)
    if conv["evidence_conflicts"]:
        issues.conflict("state.source_disagreement", index)
    if (outcar.get("electronic_converged") is not True or xml.get("converged_electronic") is not True
            or conv["ionic"] != "not_applicable" or conv["completed"] != "converged"):
        issues.unknown("state.static_convergence", index)
    if outcar.get("energy_summary_block_count") != 1 or xml.get("ionic_step_count") != 1:
        issues.unknown("energy.single_step", index)
    energy = record["energy_evidence"][quantity]
    alignment = energy["alignment"]
    roles = {row["role"] for row in energy["observations"]
             if row["is_final_record"] and row["ionic_step_count"] == 1 and row["sha256"]}
    if (alignment["status"] != "aligned_agree" or alignment["selected_record_matches_final"] is not True
            or not {"OUTCAR", "vasprun.xml"} <= roles):
        issues.unknown("energy.outcar_xml_alignment", index)
    if alignment["status"] == "contradictory":
        issues.conflict("energy.contradictory", index)
    if record["files"]["OSZICAR"]["present"] and quantity != "energy_without_entropy_eV" and "OSZICAR" not in roles:
        issues.unknown("energy.oszicar_incomplete", index)


def _term(record: dict, role: str, quantity: str, issues: Findings) -> dict:
    index = record["requested_index"]
    xml, outcar = record["_execution"]["xml"], record["_execution"]["outcar"]
    missing = _REQUIRED_FILES.difference(item["role"] for item in record["source_files"])
    if missing:
        issues.unknown("input.required_files", index)
    _settings(record, xml, outcar, issues)
    _energy(record, xml, outcar, quantity, issues)
    structure = _geometry(record, xml, outcar, issues)
    potentials = _potentials(record, structure, xml, outcar, issues)
    mesh = regular_gamma_mesh(record["kpoints"])
    if mesh is None or not xml.get("kpoints"):
        issues.unknown("kpoints.regular_gamma", index)
    else:
        if not values_equal(xml["kpoints"], {key: record["kpoints"][key] for key in ("style", "kpts", "kpts_shift")}):
            issues.conflict("kpoints.xml_disagreement", index)
        if role == "isolated" and mesh != [1, 1, 1]:
            issues.conflict("kpoints.isolated_gamma_only", index)
    species = structure.get("species") or []
    selected = record["energy_evidence"][quantity]
    _, version = _version_state(record)
    parameters = xml.get("parameters") or {}
    return {
        "input_index": index,
        "calculation_path": record["calculation_path"],
        "role": role,
        "version": version,
        "composition": dict(sorted(Counter(species).items())) or None,
        "species_order_sha256": hashlib.sha256(" ".join(species).encode()).hexdigest() if species else None,
        "lattice_angstrom": structure.get("lattice"),
        "gamma_mesh": mesh,
        "potentials": potentials or None,
        "settings": {
            name: parameters[key] if _finite_number(parameters.get(key)) else None
            for name, key in (
                ("encut_eV", "ENMAX"), ("sigma_eV", "SIGMA"), ("ismear", "ISMEAR"), ("ispin", "ISPIN"),
                ("ediff_eV", "EDIFF"), ("electron_count", "NELECT"),
            )
        },
        "convergence": {axis: record["convergence"][axis] for axis in ("electronic", "ionic", "completed")},
        "energy_eV": selected["value"] if _finite_number(selected["value"]) else None,
        "energy_source": selected["selected_source"],
        "energy_alignment": selected["alignment"]["status"],
        "source_files": record["source_files"],
    }


def _relative_sites(record: dict) -> list[list[float]]:
    # A uniform translation, including a wrap through a cell boundary,
    # does not define a distinct static state under this zero-field policy.
    positions = record["structure_initial"]["fractional_coordinates"]
    return [[x - y for x, y in zip(site, positions[0], strict=True)] for site in positions]


def _pairs(terms: list[dict], records: list[dict], issues: Findings) -> None:
    budget = MatchBudget()
    for left, right in itertools.combinations(terms, 2):
        i, j = left["input_index"], right["input_index"]
        a, b = left["potentials"] or {}, right["potentials"] or {}
        for name in a.keys() & b.keys():
            if not values_equal(a[name], b[name]):
                issues.conflict("potential.shared_element", i, j)
        if left["role"] == right["role"] == "periodic" and left["gamma_mesh"] and right["gamma_mesh"]:
            if left["gamma_mesh"] != right["gamma_mesh"]:
                issues.conflict("kpoints.periodic", i, j)
        if left["lattice_angstrom"] is None or right["lattice_angstrom"] is None:
            continue
        if not values_equal(left["lattice_angstrom"], right["lattice_angstrom"], LATTICE_TOLERANCE_ANGSTROM):
            if left["role"] == right["role"] == "periodic":
                issues.conflict("geometry.periodic_cell", i, j)
        elif left["species_order_sha256"] == right["species_order_sha256"] and _fractional_equal(
            _relative_sites(records[i - 1]), _relative_sites(records[j - 1]),
        ):
            issues.conflict("geometry.repeated_state", i, j)
        elif left["composition"] == right["composition"]:
            repeated = same_static_geometry(
                records[i - 1]["structure_initial"], records[j - 1]["structure_initial"], budget,
            )
            if repeated is None:
                issues.unknown("geometry.match_limit", i, j)
            elif repeated:
                issues.conflict("geometry.repeated_state", i, j)


def _sources(root: Path, files: dict[str, Path | None]) -> list[dict]:
    return [
        source_file(root, path, name).model_dump(mode="json")
        for name in P0_FILES if (path := files[name]) is not None
    ]


def _changed() -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, "The static calculation file set changed during the audit.")


def _identities(base: Path, files: dict[str, Path | None]) -> dict[str, tuple[int, int, int, int]]:
    result = {}
    for name, path in files.items():
        if path is None:
            continue
        if path != base / name:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Static inputs must not alias a different file.")
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise _changed() from None
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Static inputs require unambiguous regular files.")
        result[name] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return result


def _read(context: PluginContext, workspace: str, paths: list[str]) -> list[dict]:
    service = VaspService(context)
    root = context.workspaces.get(workspace).root
    inputs = [_guard_calculation(context, workspace, path) for path in paths]
    if len({base for base, _, _ in inputs}) != len(inputs):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Duplicate calculation directories are not allowed.")
    identities = [_identities(base, files) for base, _, files in inputs]
    if sum(info[2] for group in identities for info in group.values()) > _MAX_GROUP_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Static terms exceed the 256 MiB combined input limit.")

    def check(index: int) -> None:
        current = _guard_calculation(context, workspace, paths[index])
        if current != inputs[index] or _identities(current[0], current[2]) != identities[index]:
            raise _changed()

    # Bind the entire set before any parser runs. A later term cannot quietly
    # adopt new contents while an earlier one is being parsed.
    before = []
    for index, (_, _, files) in enumerate(inputs):
        check(index)
        before.append(_sources(root, files))
    records = []
    for index, (base, _, files) in enumerate(inputs):
        check(index)
        record = service.inspect_files(workspace, base, files, static_terms=True).data
        if before[index] != record["source_files"]:
            raise _changed()
        record["requested_index"] = index + 1
        records.append(record)

    # Recheck optional arrivals/removals, replacements and same-size edits,
    # including changes with restored mtime. This is not an atomic filesystem snapshot.
    for index, (_, _, files) in enumerate(inputs):
        check(index)
        if before[index] != _sources(root, files):
            raise _changed()
    return records


def audit_static_terms(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    paths, roles = params["calculation_paths"], params["roles"]
    if len(roles) != len(paths):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Supply exactly one role for each calculation path.")
    workspace, quantity = params["workspace_id"], params["energy_quantity"]
    try:
        records = _read(context, workspace, paths)
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "A static term could not be read.") from None
    common = evaluate_term_settings(records, quantity)
    issues = Findings()
    for item in common["conflicts"]:
        issues.conflict(item["code"], *item["input_indices"])
    for item in common["unknowns"]:
        issues.unknown(item["code"], *item["input_indices"])
    terms = [_term(record, role, quantity, issues) for record, role in zip(records, roles, strict=True)]
    _pairs(terms, records, issues)
    state = "inconsistent" if issues.conflicts else "unknown" if issues.unknowns else "conditional"
    warnings = ["This audit does not establish chemical balance, physical reference states or energy rankings."]
    if state == "conditional":
        warnings.append("Shared TITEL, ENMAX and valence are weak identity evidence. Check numerical convergence and electronic states.")
    else:
        warnings.append("Do not combine these energies. Resolve the conflicts and missing evidence.")
    result = ResultEnvelope(
        command=COMMAND, status=Status.PARTIAL if state == "conditional" else Status.UNKNOWN,
        data={
            "workspace_id": workspace, "policy": POLICY, "comparison_policy": POLICY_VERSION,
            "protocol_status": state, "energy_quantity": quantity, "terms": terms,
            "conflicts": issues.rows(issues.conflicts), "unknowns": issues.rows(issues.unknowns),
        },
        warnings=warnings,
    )
    if len(result.model_dump_json().encode()) > PAGE_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Static evidence exceeds 192 KiB. Reduce the input set.")
    return result
