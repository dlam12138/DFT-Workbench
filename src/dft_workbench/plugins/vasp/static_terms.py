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
from .comparison_evidence import _magmom_is_default_for_unpolarized_run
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
from .elements import TRANSITION_METAL_SYMBOLS
from .parser.electronic_common import BoundedLineReader, CallBudget
from .parser.site_magnetization import read_collinear_site_magnetization
from .services import P0_FILES, VaspService
from .stage_handoff import _guard_calculation
from .static_geometry import MatchBudget, same_static_geometry

COMMAND = "vasp.audit_static_terms"
POLICY = "neutral-static-pbe-v1"
POLICY_V2 = "catalysis-static-pbe-v2"
PROTOCOLS = (POLICY, POLICY_V2)
_MAX_GROUP_BYTES = 256 * 1024 * 1024
_MAX_TM_MOMENTS_REPORTED = 128
_REQUIRED_FILES = {"POSCAR", "INCAR", "OUTCAR", "vasprun.xml", "KPOINTS"}
_EXPECTED = {
    "NSW": 0, "IBRION": -1, "LHFCALC": False, "LDAU": False, "LSORBIT": False,
    "LNONCOLLINEAR": False, "ISPIN": 1, "ISMEAR": 0, "LUSE_VDW": False,
    "LDIPOL": False, "IDIPOL": 0, "EFIELD": 0, "I_CONSTRAINED_M": 0,
    "IALGO": 38,
}
_EXPECTED_V2 = {
    "NSW": 0, "IBRION": -1, "LHFCALC": False, "LDAU": False, "LSORBIT": False,
    "LNONCOLLINEAR": False, "LUSE_VDW": False, "EFIELD": 0, "I_CONSTRAINED_M": 0,
}
_ALGO_TO_IALGO = {"Normal": 38, "Fast": 68, "All": 58, "Damped": 53}
_SUPPORTED_IVDW = frozenset({0, 10, 11, 12})
_SUPPORTED_ISMEAR_V2 = frozenset({0, 1, 2})
_UNSUPPORTED_REQUESTS = {
    "EFIELD_PEAD", "DIPOL", "LSOL", "LVDW", "LSPIRAL", "QSPIRAL",
    "KSPACING", "ML_LMLFF", "I_CONSTRAINED_M_SLOW", "LDAUTYPE", "LDAUL", "LDAUJ", "LDAUU",
}
_UNSUPPORTED_REQUESTS_V2 = _UNSUPPORTED_REQUESTS - {"DIPOL"}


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


def _valid_vec3(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(_finite_number(item) for item in value)
    )


def _valid_magmom(value: Any, nions: int | None) -> bool:
    return (
        isinstance(nions, int)
        and nions > 0
        and isinstance(value, (list, tuple))
        and len(value) == nions
        and all(_finite_number(item) for item in value)
    )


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


def _check_ivdw_v2(index: int, request: dict, echoed: dict, reported: dict, outcar: dict, issues: Findings) -> int:
    if "IVDW" in (outcar.get("parameter_conflicts") or []):
        issues.conflict("method.ivdw_disagreement", index)
        return 0
    observed: list[Any] = []
    for mapping in (request, echoed, reported, outcar.get("parameters") or {}):
        if "IVDW" in mapping:
            observed.append(mapping["IVDW"])
    if not observed:
        return 0
    if any(type(val) is not int for val in observed):
        issues.unknown("method.unsupported.IVDW", index)
        return 0
    if any(val != observed[0] for val in observed[1:]):
        issues.conflict("method.ivdw_disagreement", index)
        return observed[0]
    ivdw = observed[0]
    if ivdw not in _SUPPORTED_IVDW:
        issues.unknown("method.unsupported.IVDW", index)
    return ivdw


def _check_dipole_v2(
    index: int, role: str, request: dict, echoed: dict, reported: dict, issues: Findings
) -> tuple[bool | None, int | None]:
    if ("DIPOL" in request) != ("DIPOL" in echoed) or (
        "DIPOL" in request and not values_equal(request.get("DIPOL"), echoed.get("DIPOL"))
    ):
        issues.conflict("request.xml_disagreement.DIPOL", index)
    ldipol = reported.get("LDIPOL")
    idipol = reported.get("IDIPOL")
    if type(ldipol) is not bool:
        issues.unknown("method.missing.LDIPOL", index)
        ldipol = None
    if type(idipol) is not int:
        issues.unknown("method.missing.IDIPOL", index)
        idipol = None
    if ldipol is False:
        if idipol is not None and idipol != 0:
            issues.conflict("dipole.idipol_without_ldipol", index)
        if "DIPOL" in request or "DIPOL" in echoed:
            issues.conflict("dipole.dipol_without_ldipol", index)
    elif ldipol is True and idipol is not None:
        if role == "periodic" and idipol not in {1, 2, 3}:
            issues.conflict("dipole.periodic_idipol_axis", index)
        elif role == "isolated" and idipol not in {1, 2, 3, 4}:
            issues.conflict("dipole.isolated_idipol_axis", index)
        if "DIPOL" in request and not _valid_vec3(request["DIPOL"]):
            issues.unknown("method.invalid.DIPOL", index)
        elif "DIPOL" in echoed and not _valid_vec3(echoed["DIPOL"]):
            issues.unknown("method.invalid.DIPOL", index)
    return ldipol, idipol


def _settings(
    record: dict, role: str, xml: dict, outcar: dict, issues: Findings, *, protocol: str
) -> dict[str, Any]:
    index = record["requested_index"]
    v2 = protocol == POLICY_V2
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
    forbidden = _UNSUPPORTED_REQUESTS_V2 if v2 else _UNSUPPORTED_REQUESTS
    if forbidden.intersection(request.keys() | echoed.keys()):
        issues.unknown("method.unsupported_request", index)

    expected = _EXPECTED_V2 if v2 else _EXPECTED
    for key, exp_val in expected.items():
        if key not in reported:
            issues.unknown(f"method.missing.{key}", index)
        elif not values_equal(reported[key], exp_val):
            if key in {"NSW", "IBRION"}:
                issues.conflict("ionic_protocol.not_static", index)
            else:
                issues.unknown(f"method.unsupported.{key}", index)

    for key in ("NSW", "IBRION"):
        if key in outcar.get("parameter_conflicts", []) or (key in outcar.get("parameters", {})
                and key in reported and not values_equal(outcar["parameters"][key], reported[key])):
            issues.conflict(f"method.outcar_disagreement.{key}", index)

    resolved: dict[str, Any] = {
        "algo": request.get("ALGO") if isinstance(request.get("ALGO"), str) else None,
        "ivdw": 0,
        "ldipol": False,
        "idipol": 0,
        "nupdown": -1.0,
    }

    if v2:
        algo = request.get("ALGO")
        if not isinstance(algo, str) or algo not in _ALGO_TO_IALGO or reported.get("IALGO") != _ALGO_TO_IALGO[algo]:
            issues.unknown("method.algo_ialgo", index)
        ispin = reported.get("ISPIN")
        if type(ispin) is not int or ispin not in {1, 2}:
            issues.unknown("method.unsupported.ISPIN", index)
        nupdown = reported.get("NUPDOWN")
        if not _finite_number(nupdown):
            issues.unknown("method.nupdown", index)
        else:
            nupdown_f = float(nupdown)
            resolved["nupdown"] = nupdown_f
            if ispin == 1 and nupdown_f != -1.0:
                issues.unknown("method.nupdown", index)
            elif ispin == 2 and nupdown_f != -1.0:
                if nupdown_f < 0 or abs(nupdown_f - round(nupdown_f)) > 1e-8:
                    issues.unknown("method.nupdown", index)
        ismear = reported.get("ISMEAR")
        if type(ismear) is not int or ismear not in _SUPPORTED_ISMEAR_V2:
            issues.unknown("method.unsupported.ISMEAR", index)
        elif role == "isolated" and ismear != 0:
            issues.conflict("smearing.isolated_gaussian_required", index)

        resolved["ivdw"] = _check_ivdw_v2(index, request, echoed, reported, outcar, issues)
        ldipol, idipol = _check_dipole_v2(index, role, request, echoed, reported, issues)
        resolved["ldipol"] = ldipol
        resolved["idipol"] = idipol

        nions = outcar.get("nions")
        if ispin == 1:
            if "MAGMOM" in request or "MAGMOM" in echoed:
                issues.unknown("method.unsupported.MAGMOM", index)
            elif "MAGMOM" in reported and not _magmom_is_default_for_unpolarized_run(record, reported["MAGMOM"]):
                issues.unknown("method.unsupported.MAGMOM", index)
        elif ispin == 2:
            for mapping in (request, echoed, reported):
                if "MAGMOM" in mapping and not _valid_magmom(mapping["MAGMOM"], nions):
                    issues.unknown("method.invalid.MAGMOM", index)
                    break
            total_mag = (outcar.get("magnetization") or {}).get("total_magnetization_muB")
            if not _finite_number(total_mag):
                issues.unknown("spin.total_moment_missing", index)
            elif _finite_number(nupdown) and float(nupdown) >= 0 and abs(abs(float(total_mag)) - float(nupdown)) > 0.1:
                issues.conflict("spin.nupdown_mismatch", index)
    else:
        if request.get("ALGO") != "Normal":
            issues.unknown("method.normal_required", index)
        if not _finite_number(reported.get("NUPDOWN")) or reported["NUPDOWN"] != -1:
            issues.unknown("method.nupdown", index)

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
    return resolved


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


def _term(record: dict, role: str, quantity: str, issues: Findings, *, protocol: str) -> dict:
    index = record["requested_index"]
    xml, outcar = record["_execution"]["xml"], record["_execution"]["outcar"]
    missing = _REQUIRED_FILES.difference(item["role"] for item in record["source_files"])
    if missing:
        issues.unknown("input.required_files", index)
    resolved = _settings(record, role, xml, outcar, issues, protocol=protocol)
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
    settings: dict[str, Any] = {
        name: parameters[key] if _finite_number(parameters.get(key)) else None
        for name, key in (
            ("encut_eV", "ENMAX"), ("sigma_eV", "SIGMA"), ("ismear", "ISMEAR"), ("ispin", "ISPIN"),
            ("ediff_eV", "EDIFF"), ("electron_count", "NELECT"),
        )
    }
    term: dict[str, Any] = {
        "input_index": index,
        "calculation_path": record["calculation_path"],
        "role": role,
        "version": version,
        "composition": dict(sorted(Counter(species).items())) or None,
        "species_order_sha256": hashlib.sha256(" ".join(species).encode()).hexdigest() if species else None,
        "lattice_angstrom": structure.get("lattice"),
        "gamma_mesh": mesh,
        "potentials": potentials or None,
        "settings": settings,
        "convergence": {axis: record["convergence"][axis] for axis in ("electronic", "ionic", "completed")},
        "energy_eV": selected["value"] if _finite_number(selected["value"]) else None,
        "energy_source": selected["selected_source"],
        "energy_alignment": selected["alignment"]["status"],
        "source_files": record["source_files"],
    }
    if protocol == POLICY_V2:
        settings.update(
            ivdw=resolved["ivdw"],
            ldipol=resolved["ldipol"],
            idipol=resolved["idipol"],
            nupdown=resolved["nupdown"],
            algo=resolved["algo"],
        )
        total_mag = (outcar.get("magnetization") or {}).get("total_magnetization_muB")
        total_mag_val = float(total_mag) if _finite_number(total_mag) else None
        if settings["ispin"] == 2:
            site_status, site_moments = record["_execution"].get("collinear_site_magnetization", ("absent", None))
            tm_moments: list[dict[str, Any]] = []
            if site_status == "ok" and site_moments is not None and len(site_moments) == len(species):
                for site_idx, (symbol, moment) in enumerate(zip(species, site_moments, strict=True), start=1):
                    if symbol in TRANSITION_METAL_SYMBOLS:
                        tm_moments.append({"site_index": site_idx, "element": symbol, "moment_muB": moment})
                        if len(tm_moments) >= _MAX_TM_MOMENTS_REPORTED:
                            break
            term["magnetization"] = {
                "total_magnetization_muB": total_mag_val,
                "site_moments_status": site_status,
                "transition_metal_moments": tm_moments,
            }
        else:
            term["magnetization"] = {
                "total_magnetization_muB": total_mag_val,
                "site_moments_status": "not_applicable",
                "transition_metal_moments": [],
            }
    return term


def _relative_sites(record: dict) -> list[list[float]]:
    # A uniform translation, including a wrap through a cell boundary,
    # does not define a distinct static state under this zero-field policy.
    positions = record["structure_initial"]["fractional_coordinates"]
    return [[x - y for x, y in zip(site, positions[0], strict=True)] for site in positions]


def _pairs(terms: list[dict], records: list[dict], issues: Findings, *, protocol: str) -> None:
    v2 = protocol == POLICY_V2
    budget = MatchBudget()
    for left, right in itertools.combinations(terms, 2):
        i, j = left["input_index"], right["input_index"]
        a, b = left["potentials"] or {}, right["potentials"] or {}
        for name in a.keys() & b.keys():
            if not values_equal(a[name], b[name]):
                issues.conflict("potential.shared_element", i, j)
        if v2:
            if left["settings"].get("ivdw") != right["settings"].get("ivdw"):
                issues.conflict("parameter.IVDW", i, j)
            if left["role"] == right["role"] == "periodic":
                l_dip = (left["settings"].get("ldipol"), left["settings"].get("idipol"))
                r_dip = (right["settings"].get("ldipol"), right["settings"].get("idipol"))
                if None not in l_dip and None not in r_dip and l_dip != r_dip:
                    issues.conflict("dipole.periodic_mismatch", i, j)
                l_smear = left["settings"].get("ismear")
                r_smear = right["settings"].get("ismear")
                if l_smear is not None and r_smear is not None and l_smear != r_smear:
                    issues.conflict("parameter.ISMEAR", i, j)
                l_sigma = left["settings"].get("sigma_eV")
                r_sigma = right["settings"].get("sigma_eV")
                if _finite_number(l_sigma) and _finite_number(r_sigma) and not values_equal(l_sigma, r_sigma):
                    issues.conflict("parameter.SIGMA", i, j)
            elif left["role"] == right["role"] == "isolated":
                l_sigma = left["settings"].get("sigma_eV")
                r_sigma = right["settings"].get("sigma_eV")
                if _finite_number(l_sigma) and _finite_number(r_sigma) and not values_equal(l_sigma, r_sigma):
                    issues.conflict("parameter.SIGMA", i, j)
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


def _build_spin_audit(
    terms: list[dict], records: list[dict], threshold: float, *, protocol: str
) -> dict[str, Any]:
    active = protocol == POLICY_V2 and any(term["settings"].get("ispin") == 2 for term in terms)
    if not active:
        return {
            "active": False,
            "threshold_muB": threshold,
            "anomalies": [],
            "diagnostics": [],
            "has_anomalies": False,
        }

    anomalies: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []

    for term in terms:
        idx = term["input_index"]
        mag = term.get("magnetization") or {}
        total_mag = mag.get("total_magnetization_muB")
        species = (records[idx - 1].get("structure_initial") or {}).get("species") or []
        if term["role"] == "isolated" and _finite_number(total_mag):
            if abs(float(total_mag) - round(float(total_mag))) > 0.1:
                anomalies.append({
                    "code": "spin.fractional_isolated_moment",
                    "input_indices": [idx],
                    "detail": {"total_magnetization_muB": float(total_mag)},
                })
        site_status = mag.get("site_moments_status")
        if site_status == "corrupted":
            diagnostics.append({"code": "spin.site_moments_corrupted", "input_indices": [idx]})
        elif site_status == "absent" and any(sym in TRANSITION_METAL_SYMBOLS for sym in species):
            diagnostics.append({"code": "spin.site_moments_unavailable", "input_indices": [idx]})

    for left, right in itertools.combinations(terms, 2):
        if not (left["role"] == right["role"] == "periodic"):
            continue
        i, j = left["input_index"], right["input_index"]
        mag_l = (left.get("magnetization") or {}).get("total_magnetization_muB")
        mag_r = (right.get("magnetization") or {}).get("total_magnetization_muB")
        same_comp = left["composition"] == right["composition"] and left["composition"] is not None
        if _finite_number(mag_l) and _finite_number(mag_r):
            delta = abs(float(mag_r) - float(mag_l))
            if delta > threshold:
                anomalies.append({
                    "code": "spin.total_moment_jump" if same_comp else "spin.slab_moment_change",
                    "input_indices": [i, j],
                    "detail": {"delta_muB": delta, "left_muB": float(mag_l), "right_muB": float(mag_r)},
                })

        status_l, moments_l = records[i - 1]["_execution"].get("collinear_site_magnetization", ("absent", None))
        status_r, moments_r = records[j - 1]["_execution"].get("collinear_site_magnetization", ("absent", None))
        if status_l != "ok" or status_r != "ok" or moments_l is None or moments_r is None:
            continue
        spec_l = (records[i - 1].get("structure_initial") or {}).get("species") or []
        spec_r = (records[j - 1].get("structure_initial") or {}).get("species") or []
        if not spec_l or not spec_r:
            continue
        short_len = min(len(spec_l), len(spec_r))
        if spec_l[:short_len] != spec_r[:short_len]:
            continue
        for pos in range(short_len):
            element = spec_l[pos]
            if element not in TRANSITION_METAL_SYMBOLS:
                continue
            m_l = moments_l[pos]
            m_r = moments_r[pos]
            if m_l * m_r < 0 and min(abs(m_l), abs(m_r)) >= 0.25:
                anomalies.append({
                    "code": "spin.transition_metal_spin_flip",
                    "input_indices": [i, j],
                    "detail": {"site_index": pos + 1, "element": element, "left_muB": m_l, "right_muB": m_r},
                })
            elif abs(m_r - m_l) > threshold:
                anomalies.append({
                    "code": "spin.transition_metal_moment_jump",
                    "input_indices": [i, j],
                    "detail": {"site_index": pos + 1, "element": element, "left_muB": m_l, "right_muB": m_r},
                })

    return {
        "active": True,
        "threshold_muB": threshold,
        "anomalies": anomalies,
        "diagnostics": diagnostics,
        "has_anomalies": bool(anomalies),
    }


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


def _read_collinear_moments(
    context: PluginContext, root: Path, outcar_path: Path, nions: int | None
) -> tuple[str, list[float] | None]:
    max_file = min(128 * 1024 * 1024, context.config.security.max_file_size_bytes)
    budget = CallBudget(max_file)
    relative = outcar_path.relative_to(root).as_posix()
    try:
        with BoundedLineReader(outcar_path, budget, relative) as reader:
            status, moments = read_collinear_site_magnetization(reader)
            if reader.byte_count != reader.before[0]:
                raise _changed()
    except WorkbenchError as exc:
        reason = exc.details.get("reason")
        if reason == "source_changed":
            raise _changed() from None
        if reason in {"record_limit"} or exc.code == ErrorCode.FILE_TOO_LARGE:
            raise
        return "corrupted", None
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "A static term could not be read.") from None
    if status == "ok" and (moments is None or nions is None or len(moments) != nions):
        return "corrupted", None
    return status, moments


def _read(context: PluginContext, workspace: str, paths: list[str], *, protocol: str) -> list[dict]:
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
        if protocol == POLICY_V2:
            xml = record["_execution"]["xml"]
            outcar = record["_execution"]["outcar"]
            ispin = (xml.get("parameters") or {}).get("ISPIN")
            if ispin == 2 and files["OUTCAR"] is not None:
                record["_execution"]["collinear_site_magnetization"] = _read_collinear_moments(
                    context, root, files["OUTCAR"], outcar.get("nions"),
                )
            else:
                record["_execution"]["collinear_site_magnetization"] = ("absent", None)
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
    protocol = params.get("protocol", POLICY)
    threshold = float(params.get("magnetization_jump_threshold_mub", 0.5))
    if protocol not in PROTOCOLS:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unsupported static term protocol.")
    try:
        records = _read(context, workspace, paths, protocol=protocol)
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "A static term could not be read.") from None
    common = evaluate_term_settings(records, quantity, protocol=protocol)
    issues = Findings()
    for item in common["conflicts"]:
        issues.conflict(item["code"], *item["input_indices"])
    for item in common["unknowns"]:
        issues.unknown(item["code"], *item["input_indices"])
    terms = [_term(record, role, quantity, issues, protocol=protocol) for record, role in zip(records, roles, strict=True)]
    _pairs(terms, records, issues, protocol=protocol)
    spin_audit = _build_spin_audit(terms, records, threshold, protocol=protocol)
    state = "inconsistent" if issues.conflicts else "unknown" if issues.unknowns else "conditional"
    warnings = ["This audit does not establish chemical balance, physical reference states or energy rankings."]
    if state == "conditional":
        warnings.append("Shared TITEL, ENMAX and valence are weak identity evidence. Check numerical convergence and electronic states.")
        if protocol == POLICY_V2:
            p_smear = {t["settings"].get("ismear") for t in terms if t["role"] == "periodic"}
            i_smear = {t["settings"].get("ismear") for t in terms if t["role"] == "isolated"}
            if p_smear and i_smear and p_smear != i_smear:
                warnings.append("Periodic and isolated terms use different ISMEAR settings. Verify smearing consistency.")
            p_dip = {(t["settings"].get("ldipol"), t["settings"].get("idipol")) for t in terms if t["role"] == "periodic"}
            i_dip = {(t["settings"].get("ldipol"), t["settings"].get("idipol")) for t in terms if t["role"] == "isolated"}
            if p_dip and i_dip and p_dip != i_dip:
                warnings.append("Periodic and isolated terms use different dipole correction settings.")
            if any(_finite_number(t["settings"].get("nupdown")) and float(t["settings"]["nupdown"]) >= 0 for t in terms):
                warnings.append("At least one term fixes NUPDOWN >= 0. Verify that the imposed spin state is physically appropriate.")
    else:
        warnings.append("Do not combine these energies. Resolve the conflicts and missing evidence.")
    if spin_audit["has_anomalies"]:
        warnings.append("Spin/magnetization anomalies were detected. Inspect spin_audit before interpreting energies.")
    if spin_audit["diagnostics"]:
        warnings.append("Projected collinear site moments were unavailable or unreadable for at least one spin-polarized term.")
    result = ResultEnvelope(
        command=COMMAND, status=Status.PARTIAL if state == "conditional" else Status.UNKNOWN,
        data={
            "workspace_id": workspace, "policy": protocol, "comparison_policy": POLICY_VERSION,
            "protocol_status": state, "energy_quantity": quantity, "terms": terms,
            "spin_audit": spin_audit,
            "conflicts": issues.rows(issues.conflicts), "unknowns": issues.rows(issues.unknowns),
        },
        warnings=warnings,
    )
    if len(result.model_dump_json().encode()) > PAGE_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Static evidence exceeds 192 KiB. Reduce the input set.")
    return result
