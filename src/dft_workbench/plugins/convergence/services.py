"""Service orchestration and evidence gates for convergence-scan analysis."""

from __future__ import annotations

import math
import re
from pathlib import PurePosixPath
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode
from ...core.models import ResultEnvelope, Status
from .assessment import (
    _assessment,
    _finite_number,
    _local_lattice_fit,
    _not_assessed_lattice_fit,
)

COMMAND = "convergence.analyze"
COMPARISON_COMMAND = "vasp.compare_calculations"
SCAN_PURPOSES = {
    "encut": "encut_convergence",
    "kmesh": "kmesh_convergence",
    "lattice": "lattice_scan",
}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_VERSION_RE = re.compile(r"^\d+(?:\.\d+){1,3}$")
_ALLOWED_ENERGY_ROLES = {"OUTCAR", "OSZICAR", "vasprun.xml"}
_ALLOWED_AXIS_ROLES = {"INCAR", "vasprun.xml", "KPOINTS", "POSCAR", "CONTCAR"}
_MAX_EVIDENCE_GROUPS = 256
_MAX_WARNINGS = 16


def _safe_path(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 512:
        return None
    if value.startswith(("/", "\\")) or "\\" in value or ":" in value:
        return None
    if any(ord(char) < 32 for char in value):
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts if part != "."):
        return None
    if any(part == ".." for part in path.parts):
        return None
    return path.as_posix()


def _safe_token(value: Any, fallback: str) -> str:
    if isinstance(value, str) and _SAFE_TOKEN_RE.fullmatch(value):
        return value
    return fallback


def _indices(value: Any, count: int) -> list[int]:
    if not isinstance(value, list):
        return []
    result: list[int] = []
    for item in value:
        if type(item) is int and 1 <= item <= count and item not in result:
            result.append(item)
    return sorted(result)


def _aggregate_evidence(items: Any, count: int, *, conflict: bool) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return [{
            "code": "malformed_evidence",
            "reason": "comparison_evidence_not_a_list",
            "input_indices": [],
            "count": 1,
        }]
    grouped: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            code, reason, severity, row_indices = "malformed_evidence", "comparison_evidence_row_invalid", None, []
        else:
            code = _safe_token(item.get("code"), "unclassified_evidence")
            reason = _safe_token(
                item.get("reason"), "known_comparison_conflict" if conflict else "reason_unavailable"
            )
            severity_value = item.get("severity") if conflict else None
            severity = _safe_token(severity_value, "blocking") if severity_value is not None else None
            row_indices = _indices(item.get("input_indices"), count)
        key = (code, reason, severity)
        entry = grouped.get(key)
        if entry is None:
            if len(grouped) >= _MAX_EVIDENCE_GROUPS:
                overflow_key = ("evidence_limit_reached", "additional_evidence_omitted", None)
                overflow = grouped.setdefault(
                    overflow_key,
                    {"code": overflow_key[0], "reason": overflow_key[1], "input_indices": [], "count": 0},
                )
                overflow["count"] += 1
                overflow["input_indices"] = sorted(set(overflow["input_indices"]) | set(row_indices))
                continue
            entry = {"code": code, "reason": reason, "input_indices": [], "count": 0}
            if severity is not None:
                entry["severity"] = severity
            grouped[key] = entry
        entry["count"] += 1
        entry["input_indices"] = sorted(set(entry["input_indices"]) | set(row_indices))
    return list(grouped.values())


def _bounded_warnings(value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        return []
    count = sum(1 for warning in value if isinstance(warning, str) and warning)
    return [f"Upstream comparison warnings were omitted (count={count})."] if count else []


def _coverage(value: Any) -> dict[str, Any]:
    keys = ("requested_count", "readable_count", "failed_count")
    result = {
        key: value.get(key)
        if isinstance(value, dict) and type(value.get(key)) is int and value.get(key) >= 0
        else None
        for key in keys
    }
    result["all_inputs_read"] = value.get("all_inputs_read") if isinstance(value, dict) and type(value.get("all_inputs_read")) is bool else None
    scope = value.get("analysis_scope") if isinstance(value, dict) else None
    result["analysis_scope"] = scope if isinstance(scope, str) and scope in {"full_request", "readable_subset_only"} else None
    return result


def _source(role: Any, path: Any, sha256: Any, *, roles: set[str] | None = None) -> dict[str, Any] | None:
    safe_role = role if isinstance(role, str) and (roles is None or role in roles) else None
    safe_relative = _safe_path(path)
    safe_hash = sha256 if isinstance(sha256, str) and _SHA256_RE.fullmatch(sha256) else None
    if safe_role is None:
        return None
    return {"role": safe_role, "path": safe_relative, "sha256": safe_hash}


def _lattice_volume(value: Any) -> float | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    if any(not isinstance(row, list) or len(row) != 3 or any(not _finite_number(item) for item in row) for row in value):
        return None
    a, b, c = value
    determinant = (
        a[0] * (b[1] * c[2] - b[2] * c[1])
        - a[1] * (b[0] * c[2] - b[2] * c[0])
        + a[2] * (b[0] * c[1] - b[1] * c[0])
    )
    volume = abs(determinant)
    return volume if math.isfinite(volume) and volume > 0 else None


def _axis_value(scan_type: str, point: Any) -> tuple[Any, str, dict[str, Any] | None, bool, bool]:
    """Return axis value/unit/source/valid/conflict from a comparison scan point."""
    if not isinstance(point, dict):
        return None, {"encut": "eV", "kmesh": "grid divisions", "lattice": "Å³"}[scan_type], None, False, False
    if scan_type == "encut":
        value = point.get("encut_eV")
        agreement = point.get("encut_source_agreement")
        is_conflict = point.get("encut_source_conflict") is True or agreement == "conflict"
        source = None
        value = value if _finite_number(value) else None
        valid = (
            point.get("encut_available") is True
            and value is not None
            and isinstance(agreement, str)
            and agreement in {"agree", "single_source"}
        )
        return value, "eV", source, valid, is_conflict
    if scan_type == "kmesh":
        value = point.get("kmesh")
        valid = (
            isinstance(value, list)
            and len(value) == 3
            and all(type(item) is int and item > 0 for item in value)
            and point.get("kmesh_source") == "KPOINTS"
        )
        axis_source = point.get("axis_source")
        source = (
            _source(
                axis_source.get("role"),
                axis_source.get("path"),
                axis_source.get("sha256"),
                roles={"KPOINTS"},
            )
            if isinstance(axis_source, dict)
            else None
        )
        if source is None and point.get("kmesh_source") == "KPOINTS":
            source = {"role": "KPOINTS", "path": None, "sha256": None}
        return value if valid else None, "grid divisions", source, valid, False
    lattice = point.get("lattice_angstrom")
    volume = _lattice_volume(lattice)
    axis_source = point.get("axis_source")
    source = (
        _source(
            axis_source.get("role"),
            axis_source.get("path"),
            axis_source.get("sha256"),
            roles=_ALLOWED_AXIS_ROLES,
        )
        if isinstance(axis_source, dict)
        else None
    )
    return volume, "Å³", source, volume is not None, False


def _calculation_map(value: Any, expected_count: int) -> tuple[dict[int, dict[str, Any]], bool]:
    if not isinstance(value, list):
        return {}, False
    result: dict[int, dict[str, Any]] = {}
    valid = len(value) == expected_count
    for item in value:
        if not isinstance(item, dict):
            valid = False
            continue
        index = item.get("requested_index")
        if type(index) is not int or not 1 <= index <= expected_count or index in result:
            valid = False
            continue
        result[index] = item
    return result, valid and len(result) == expected_count


def _calculation_energy_source(calculation: dict[str, Any], quantity: str) -> tuple[dict[str, Any] | None, str | None]:
    evidence = calculation.get("energy_evidence")
    quantity_evidence = evidence.get(quantity) if isinstance(evidence, dict) else None
    if not isinstance(quantity_evidence, dict):
        return None, None
    alignment = quantity_evidence.get("alignment")
    alignment_status = alignment.get("status") if isinstance(alignment, dict) else None
    selected = quantity_evidence.get("selected_source")
    role = quantity_evidence.get("role")
    if not isinstance(selected, str) or role != selected:
        return None, alignment_status if isinstance(alignment_status, str) else None
    source = _source(
        role,
        quantity_evidence.get("source_file"),
        quantity_evidence.get("sha256"),
        roles=_ALLOWED_ENERGY_ROLES,
    )
    return source, alignment_status if isinstance(alignment_status, str) else None


def _atom_count(calculation: dict[str, Any]) -> int | None:
    value = calculation.get("atom_count")
    if type(value) is int and value > 0:
        return value
    for key in ("structure_final", "structure_initial"):
        structure = calculation.get(key)
        value = structure.get("atom_count") if isinstance(structure, dict) else None
        if type(value) is int and value > 0:
            return value
    return None


def _convergence(calculation: dict[str, Any]) -> dict[str, Any]:
    raw = calculation.get("convergence")
    return {
        axis: raw.get(axis) if isinstance(raw, dict) and isinstance(raw.get(axis), str) else None
        for axis in ("electronic", "ionic", "completed")
    }


def _version_summary(calculation: dict[str, Any] | None) -> dict[str, Any]:
    raw = calculation.get("version_evidence") if isinstance(calculation, dict) else None
    status = raw.get("status") if isinstance(raw, dict) else None
    versions = raw.get("reported_versions") if isinstance(raw, dict) else None
    return {
        "status": status if isinstance(status, str) and _SAFE_TOKEN_RE.fullmatch(status) else "unknown",
        "reported_versions": [
            version for version in versions[:8] if isinstance(version, str) and _VERSION_RE.fullmatch(version)
        ] if isinstance(versions, list) else [],
    }


def _encut_source(calculation: dict[str, Any], scan_point: dict[str, Any]) -> dict[str, Any] | None:
    evidence = calculation.get("parameter_evidence")
    encut = evidence.get("ENCUT") if isinstance(evidence, dict) else None
    if not isinstance(encut, dict):
        return None
    selected = encut.get("comparison_value")
    role = selected.get("selected_source") if isinstance(selected, dict) else None
    if role not in {"INCAR", "vasprun.xml"}:
        return None
    side_name = "incar_request" if role == "INCAR" else "xml_reported"
    side = encut.get(side_name)
    if not isinstance(side, dict) or side.get("available") is not True:
        return None
    if not _finite_number(side.get("value")) or not _finite_number(scan_point.get("encut_eV")):
        return None
    if not math.isclose(float(side["value"]), float(scan_point["encut_eV"]), rel_tol=0, abs_tol=1e-8):
        return None
    return _source(side.get("role"), side.get("source_file"), side.get("sha256"), roles={"INCAR", "vasprun.xml"})


def _point_rows(
    scan_type: str,
    calculation_paths: list[str],
    calculations: dict[int, dict[str, Any]],
    scan_points: dict[int, dict[str, Any]],
    energy_quantity: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    rows: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for index, requested_path in enumerate(calculation_paths, start=1):
        calculation = calculations.get(index)
        scan_point = scan_points.get(index)
        point_path = _safe_path((scan_point or {}).get("calculation_path")) or _safe_path(
            (calculation or {}).get("calculation_path")
        )
        if point_path is None:
            point_path = _safe_path(requested_path)
        axis_value, axis_unit, scan_source, axis_valid, axis_conflict = _axis_value(scan_type, scan_point)
        if scan_type == "encut" and calculation is not None and scan_point is not None:
            scan_source = _encut_source(calculation, scan_point)
        scan_source_complete = (
            isinstance(scan_source, dict) and scan_source.get("path") is not None and scan_source.get("sha256") is not None
        )
        axis_valid = axis_valid and scan_source_complete
        calculation_was_read = isinstance(calculation, dict) and calculation.get("read_status") == "read"
        quantity_evidence_map = calculation.get("energy_evidence") if calculation_was_read else None
        quantity_evidence = quantity_evidence_map.get(energy_quantity) if isinstance(quantity_evidence_map, dict) else None
        alignment_evidence = quantity_evidence.get("alignment") if isinstance(quantity_evidence, dict) else None
        source_availability = quantity_evidence.get("source_availability") if isinstance(quantity_evidence, dict) else None
        selected_record_mismatch = (
            isinstance(alignment_evidence, dict)
            and alignment_evidence.get("selected_record_matches_final") is False
        )
        invalid_final_record = (
            isinstance(alignment_evidence, dict)
            and alignment_evidence.get("reason")
            in {"source_final_record_invalid", "selected_source_final_record_mismatch"}
        )
        invalid_final_record = invalid_final_record or (
            isinstance(source_availability, list)
            and any(
                isinstance(source, dict) and source.get("status") == "invalid_final_record"
                for source in source_availability
            )
        )
        energy_evidence = calculation.get("energies") if calculation_was_read else None
        energy_value = energy_evidence.get(energy_quantity) if isinstance(energy_evidence, dict) else None
        energy = (
            float(energy_value)
            if _finite_number(energy_value) and not invalid_final_record and not selected_record_mismatch
            else None
        )
        scan_energy = scan_point.get("energy_eV") if isinstance(scan_point, dict) else None
        if energy is None:
            unknowns.append({"code": "selected_energy_missing", "reason": "calculation_energy_value_unavailable", "input_indices": [index]})
        elif not _finite_number(scan_energy):
            unknowns.append({"code": "energy_projection_missing", "reason": "scan_point_energy_unavailable", "input_indices": [index]})
        elif not math.isclose(float(scan_energy), energy, rel_tol=0, abs_tol=1e-10):
            conflicts.append({"code": "energy_projection_mismatch", "input_indices": [index], "severity": "blocking"})
        evidence_value = quantity_evidence.get("value") if isinstance(quantity_evidence, dict) else None
        if energy is not None and not _finite_number(evidence_value):
            unknowns.append({"code": "energy_evidence_value_missing", "reason": "selected_energy_evidence_value_unavailable", "input_indices": [index]})
        elif energy is not None and not math.isclose(float(evidence_value), energy, rel_tol=0, abs_tol=1e-10):
            conflicts.append({"code": "energy_evidence_value_mismatch", "input_indices": [index], "severity": "blocking"})

        atom_count = _atom_count(calculation) if calculation is not None else None
        energy_per_atom = energy / atom_count if energy is not None and atom_count else None
        energy_source, alignment = _calculation_energy_source(calculation or {}, energy_quantity) if calculation_was_read else (None, None)
        if energy_source is not None and (not energy_source["path"] or not energy_source["sha256"]):
            energy_source = None
        scan_energy_source = scan_point.get("energy_source") if isinstance(scan_point, dict) else None
        if energy_source is not None and scan_energy_source != energy_source["role"]:
            if isinstance(scan_energy_source, str):
                conflicts.append({"code": "energy_source_projection_mismatch", "input_indices": [index], "severity": "blocking"})
            else:
                unknowns.append({"code": "energy_source_projection_missing", "reason": "scan_point_energy_source_unavailable", "input_indices": [index]})
        convergence = _convergence(calculation or {})
        read_status = calculation.get("read_status") if isinstance(calculation, dict) else None
        read_status = read_status if isinstance(read_status, str) and read_status in {"read", "failed"} else None
        raw_error_code = calculation.get("error_code") if isinstance(calculation, dict) else None
        error_code = _safe_token(raw_error_code, "unclassified_error") if raw_error_code is not None else None
        if calculation is None or scan_point is None or calculation.get("read_status") != "read":
            unknowns.append({"code": "calculation_row_unavailable", "reason": "requested_calculation_not_read", "input_indices": [index]})
        if axis_conflict:
            conflicts.append({"code": "scan_axis_source_conflict", "input_indices": [index], "severity": "blocking"})
        elif not axis_valid:
            unknowns.append({"code": "scan_axis_evidence_missing", "reason": "axis_value_or_source_unavailable", "input_indices": [index]})
        if energy is None or energy_per_atom is None or energy_source is None:
            unknowns.append({"code": "selected_energy_evidence_missing", "reason": "finite_energy_atom_count_or_source_hash_unavailable", "input_indices": [index]})
        if not isinstance(alignment, str) or alignment not in {"single_source", "aligned_agree"}:
            unknowns.append({"code": "energy_alignment_unresolved", "reason": "selected_energy_sources_not_aligned", "input_indices": [index]})
        if convergence != {"electronic": "converged", "ionic": "not_applicable", "completed": "converged"}:
            unknowns.append({"code": "required_convergence_state_missing", "reason": "expected_converged_not_applicable_converged", "input_indices": [index]})
        rows.append(
            {
                "requested_index": index,
                "calculation_path": point_path,
                "read_status": read_status,
                "error_code": error_code,
                "version_evidence": _version_summary(calculation),
                "scan_value": axis_value,
                "scan_unit": axis_unit,
                "scan_source": scan_source,
                "atom_count": atom_count,
                "energy_quantity": energy_quantity,
                "energy_eV": energy,
                "energy_per_atom_eV": energy_per_atom,
                "energy_source": energy_source,
                "energy_alignment": alignment,
                "convergence": convergence,
                "delta_meV_per_atom": None,
            }
        )
    atom_counts = [row["atom_count"] for row in rows]
    if all(type(value) is int and value > 0 for value in atom_counts) and len(set(atom_counts)) > 1:
        conflicts.append({"code": "atom_count_mismatch", "input_indices": list(range(1, len(rows) + 1)), "severity": "blocking"})
    return rows, unknowns, conflicts


def _result_data(
    *,
    scan_type: str,
    quantity: str,
    paths: list[str],
    tolerance: float,
    comparison: Any,
    fit_lattice: bool = False,
) -> tuple[dict[str, Any], Status, list[str]]:
    purpose = SCAN_PURPOSES[scan_type]
    warnings = _bounded_warnings(getattr(comparison, "warnings", []))[: _MAX_WARNINGS - 1]
    if not isinstance(comparison, ResultEnvelope) or not isinstance(comparison.data, dict):
        data = {
            "scan_type": scan_type,
            "purpose": purpose,
            "energy_quantity": quantity,
            "comparability": "unknown",
            "evidence_grade": "NOT_YET_TRUSTED",
            "policy_version": None,
            "coverage": _coverage(None),
            "unknowns": [{"code": "comparison_result_invalid", "reason": "comparison_envelope_unavailable", "input_indices": [], "count": 1}],
            "conflicts": [],
            "scan_points": [],
            "assessment": {
                "outcome": "not_assessed",
                "reason": "comparison_result_invalid",
                "sorted_input_indices": [],
                "reference_input_index": None,
                "candidate_input_index": None,
                "evidence_count": 0,
                "energy_span_meV_per_atom": None,
                "energy_tolerance_meV_per_atom": tolerance,
            },
        }
        if fit_lattice:
            data["lattice_fit"] = _not_assessed_lattice_fit(
                quantity, tolerance, "comparison_result_invalid"
            )
        return data, Status.UNKNOWN, warnings
    if comparison.errors or comparison.status in {Status.INVALID, Status.ERROR}:
        data = {
            "scan_type": scan_type,
            "purpose": purpose,
            "assessment": {"outcome": "not_assessed", "reason": "comparison_command_failed"},
        }
        if fit_lattice:
            data["lattice_fit"] = _not_assessed_lattice_fit(
                quantity, tolerance, "comparison_command_failed"
            )
        return data, comparison.status, warnings

    raw = comparison.data
    count = len(paths)
    unknown_items = raw.get("unknowns")
    conflict_items = raw.get("conflicts")
    coverage = _coverage(raw.get("coverage"))
    gate_unknowns: list[dict[str, Any]] = []
    gate_conflicts: list[dict[str, Any]] = []

    if raw.get("purpose") != purpose or raw.get("energy_quantity") != quantity:
        gate_unknowns.append({"code": "comparison_scope_mismatch", "reason": "purpose_or_energy_quantity_mismatch", "input_indices": list(range(1, count + 1))})
    if (
        coverage["requested_count"] != count
        or coverage["readable_count"] != count
        or coverage["failed_count"] != 0
        or coverage["all_inputs_read"] is not True
        or coverage["analysis_scope"] != "full_request"
    ):
        gate_unknowns.append({"code": "coverage_incomplete", "reason": "requested_group_not_fully_read", "input_indices": list(range(1, count + 1))})
    comparability = raw.get("comparability")
    evidence_grade = raw.get("evidence_grade")
    if comparability == "not_comparable":
        gate_conflicts.append({"code": "comparison_not_comparable", "input_indices": list(range(1, count + 1)), "severity": "blocking"})
    elif comparability != "partially_comparable" or evidence_grade != "CONDITIONALLY_USABLE":
        gate_unknowns.append({"code": "conditional_comparison_required", "reason": "comparison_not_conditionally_usable", "input_indices": list(range(1, count + 1))})
    if not isinstance(unknown_items, list):
        gate_unknowns.append({"code": "comparison_unknowns_invalid", "reason": "comparison_unknowns_not_a_list", "input_indices": []})
    if not isinstance(conflict_items, list):
        gate_unknowns.append({"code": "comparison_conflicts_invalid", "reason": "comparison_conflicts_not_a_list", "input_indices": []})

    calculation_rows, calculation_contract_valid = _calculation_map(raw.get("calculations"), count)
    point_rows, point_contract_valid = _calculation_map(raw.get("scan_points"), count)
    if not calculation_contract_valid or not point_contract_valid:
        gate_unknowns.append({"code": "comparison_rows_incomplete", "reason": "calculation_or_scan_point_rows_misaligned", "input_indices": list(range(1, count + 1))})
    rows, point_unknowns, point_conflicts = _point_rows(scan_type, paths, calculation_rows, point_rows, quantity)
    upstream_unknowns = unknown_items if isinstance(unknown_items, list) else []
    upstream_conflicts = conflict_items if isinstance(conflict_items, list) else []
    unknowns = _aggregate_evidence(upstream_unknowns + gate_unknowns + point_unknowns, count, conflict=False)
    conflicts = _aggregate_evidence(upstream_conflicts + gate_conflicts + point_conflicts, count, conflict=True)
    base_assessment = {
        "outcome": "not_assessed",
        "reason": "required_evidence_unknown",
        "sorted_input_indices": [],
        "reference_input_index": None,
        "candidate_input_index": None,
        "evidence_count": 0,
        "energy_span_meV_per_atom": None,
        "energy_tolerance_meV_per_atom": tolerance,
    }
    if conflicts:
        assessment = {**base_assessment, "outcome": "not_comparable", "reason": "comparison_or_point_conflict"}
    elif unknowns:
        assessment = base_assessment
    else:
        assessment, scan_issues = _assessment(scan_type, rows, tolerance)
        if scan_issues:
            unknowns = _aggregate_evidence(upstream_unknowns + gate_unknowns + point_unknowns + scan_issues, count, conflict=False)
            assessment.update(outcome="not_assessed", reason=scan_issues[0]["code"])

    result = {
        "scan_type": scan_type,
        "purpose": purpose,
        "energy_quantity": quantity,
        "comparability": comparability if isinstance(comparability, str) and comparability in {"comparable", "partially_comparable", "not_comparable", "unknown"} else "unknown",
        "evidence_grade": evidence_grade if isinstance(evidence_grade, str) and evidence_grade in {
            "TRUSTED_FOR_STATED_PURPOSE",
            "CONDITIONALLY_USABLE",
            "NOT_YET_TRUSTED",
            "INVALID_FOR_STATED_PURPOSE",
        } else "NOT_YET_TRUSTED",
        "policy_version": _safe_token(raw.get("policy_version"), "unknown"),
        "coverage": coverage,
        "unknowns": unknowns,
        "conflicts": conflicts,
        "scan_points": rows,
        "assessment": assessment,
    }
    if fit_lattice:
        result["lattice_fit"] = _local_lattice_fit(rows, quantity, tolerance, assessment)
    warnings.extend(
        ["Assessment applies only to the submitted samples and remains conditional; it does not certify scientific convergence."]
    )
    has_valid_short_scan = assessment["reason"] == "minimum_three_points_required" and not unknowns
    status = Status.PARTIAL if conflicts or has_valid_short_scan or (not unknowns and assessment["outcome"] != "not_assessed") else Status.UNKNOWN
    return result, status, warnings[:_MAX_WARNINGS]


def analyze(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    scan_type = params["scan_type"]
    fit_lattice = params.get("fit_lattice", False)
    if type(fit_lattice) is not bool:
        return ResultEnvelope.failure(
            COMMAND,
            status=Status.INVALID,
            code=ErrorCode.ARGUMENT_INVALID,
            message="fit_lattice must be a boolean.",
        )
    if fit_lattice and scan_type != "lattice":
        return ResultEnvelope.failure(
            COMMAND,
            status=Status.INVALID,
            code=ErrorCode.ARGUMENT_INVALID,
            message="fit_lattice is only valid for scan_type='lattice'.",
        )
    quantity = params.get("energy_quantity", "free_energy_TOTEN_eV")
    tolerance = params["energy_tolerance_mev_per_atom"]
    comparison = context.call(
        COMPARISON_COMMAND,
        workspace_id=params["workspace_id"],
        calculation_paths=params["calculation_paths"],
        purpose=SCAN_PURPOSES[scan_type],
        energy_quantity=quantity,
        scan_protocol="uniform_fixed_fractional",
    )
    data, status, warnings = _result_data(
        scan_type=scan_type,
        quantity=quantity,
        paths=params["calculation_paths"],
        tolerance=float(tolerance),
        comparison=comparison,
        fit_lattice=fit_lattice is True,
    )
    if isinstance(comparison, ResultEnvelope) and comparison.errors:
        return ResultEnvelope(command=COMMAND, status=status, errors=comparison.errors, warnings=warnings)
    return ResultEnvelope(command=COMMAND, status=status, data=data, warnings=warnings)
