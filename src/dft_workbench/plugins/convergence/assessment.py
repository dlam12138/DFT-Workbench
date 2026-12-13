"""Exact Decimal/Fraction trend assessment and five-point local quadratic lattice fitting."""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any


def _finite_number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _decimal_number(value: Any) -> Decimal | None:
    if not _finite_number(value):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _finite_float(value: Decimal | Fraction) -> float | None:
    try:
        result = float(value)
    except (OverflowError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _row_total_energy(row: dict[str, Any]) -> Decimal | None:
    return _decimal_number(row.get("energy_eV"))


def _close_axis(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1e-8, abs_tol=1e-8)


def _set_deltas(rows: list[dict[str, Any]], reference: dict[str, Any]) -> None:
    reference_energy = _row_total_energy(reference)
    atom_count = reference.get("atom_count")
    if reference_energy is None or type(atom_count) is not int or atom_count <= 0:
        return
    for row in rows:
        energy = _row_total_energy(row)
        row["delta_meV_per_atom"] = (
            _finite_float((energy - reference_energy) * Decimal(1000) / Decimal(atom_count))
            if energy is not None
            else None
        )


def _assessment(
    scan_type: str,
    rows: list[dict[str, Any]],
    tolerance: float,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    indices = [row["requested_index"] for row in rows]
    assessment: dict[str, Any] = {
        "outcome": "not_assessed",
        "reason": "evidence_gate_not_met",
        "sorted_input_indices": [],
        "reference_input_index": None,
        "candidate_input_index": None,
        "evidence_count": 0,
        "energy_span_meV_per_atom": None,
        "energy_tolerance_meV_per_atom": tolerance,
    }
    issues: list[dict[str, Any]] = []
    if any(row["energy_per_atom_eV"] is None or row["scan_value"] is None for row in rows):
        return assessment, issues

    if scan_type in {"encut", "lattice"}:
        sorted_rows = sorted(rows, key=lambda row: (row["scan_value"], row["requested_index"]))
        for left, right in zip(sorted_rows, sorted_rows[1:], strict=False):
            if _close_axis(float(left["scan_value"]), float(right["scan_value"])):
                issues.append({
                    "code": "duplicate_scan_axis",
                    "reason": "axis_values_are_equal_or_near_equal",
                    "input_indices": [left["requested_index"], right["requested_index"]],
                })
        if issues:
            assessment.update(reason="duplicate_scan_axis")
            return assessment, issues
    else:
        sorted_rows = sorted(rows, key=lambda row: (sum(row["scan_value"]), tuple(row["scan_value"])))
        meshes = [tuple(row["scan_value"]) for row in sorted_rows]
        for left, right in zip(meshes, meshes[1:], strict=False):
            if left == right:
                issues.append({"code": "duplicate_kmesh", "reason": "kmesh_values_repeat", "input_indices": []})
            elif not all(a <= b for a, b in zip(left, right, strict=True)):
                issues.append({"code": "cross_refined_kmesh", "reason": "kmeshes_do_not_form_componentwise_chain", "input_indices": []})
        if issues:
            for issue in issues:
                if not issue["input_indices"]:
                    issue["input_indices"] = [row["requested_index"] for row in sorted_rows]
            assessment.update(reason=issues[0]["code"])
            return assessment, issues

    ordered_indices = [row["requested_index"] for row in sorted_rows]
    assessment["sorted_input_indices"] = ordered_indices
    decimal_energies = [_row_total_energy(row) for row in sorted_rows]
    if any(value is None for value in decimal_energies):
        assessment.update(reason="energy_metric_not_finite")
        return assessment, [
            {"code": "energy_metric_not_finite", "reason": "normalized_energy_out_of_range", "input_indices": indices}
        ]
    energies = [value for value in decimal_energies if value is not None]
    reference_position = len(sorted_rows) - 1 if scan_type in {"encut", "kmesh"} else min(
        range(len(sorted_rows)), key=lambda index: energies[index]
    )
    reference = sorted_rows[reference_position]
    assessment["reference_input_index"] = reference["requested_index"]
    assessment["evidence_count"] = len(sorted_rows)
    atom_count = sorted_rows[0]["atom_count"]
    overall_span = _finite_float((max(energies) - min(energies)) * Decimal(1000) / Decimal(atom_count))
    if overall_span is None:
        assessment.update(reason="energy_metric_not_finite")
        return assessment, [
            {"code": "energy_metric_not_finite", "reason": "energy_span_out_of_range", "input_indices": indices}
        ]
    assessment["energy_span_meV_per_atom"] = overall_span

    if scan_type == "lattice":
        minimum = energies[reference_position]
        _set_deltas(rows, reference)
        decimal_tolerance = Decimal(str(tolerance)) * Decimal(atom_count)
        near_minima = [
            index for index, value in enumerate(energies) if (value - minimum) * Decimal(1000) <= decimal_tolerance
        ]
        if len(near_minima) != 1:
            assessment.update(outcome="sampled_minimum_not_unique", reason="multiple_samples_within_energy_tolerance")
            assessment["candidate_input_index"] = None
            return assessment, issues
        assessment["candidate_input_index"] = reference["requested_index"]
        left_higher = reference_position > 0 and energies[reference_position - 1] > minimum
        right_higher = reference_position + 1 < len(energies) and energies[reference_position + 1] > minimum
        if left_higher and right_higher:
            assessment.update(outcome="sampled_minimum_bracketed", reason="adjacent_sampled_volumes_are_higher")
        else:
            assessment.update(outcome="sampled_minimum_unbracketed", reason="minimum_not_bracketed_by_adjacent_volumes")
        return assessment, issues

    if len(sorted_rows) < 3:
        _set_deltas(rows, reference)
        assessment.update(reason="minimum_three_points_required")
        return assessment, issues
    selected_tail: list[dict[str, Any]] | None = None
    selected_span: float | None = None
    for start in range(0, len(sorted_rows) - 2):
        tail = sorted_rows[start:]
        tail_energies = [_row_total_energy(row) for row in tail]
        if any(value is None for value in tail_energies):
            continue
        valid_tail = [value for value in tail_energies if value is not None]
        span_total_mev = (max(valid_tail) - min(valid_tail)) * Decimal(1000)
        if span_total_mev <= Decimal(str(tolerance)) * Decimal(atom_count):
            selected_tail = tail
            selected_span = _finite_float(span_total_mev / Decimal(atom_count))
            break
    if selected_tail is None:
        _set_deltas(rows, reference)
        assessment.update(outcome="condition_not_met", reason="no_sampled_tail_within_energy_tolerance")
        return assessment, issues
    if selected_span is None:
        return assessment, [
            {"code": "energy_metric_not_finite", "reason": "tail_span_out_of_range", "input_indices": indices}
        ]
    _set_deltas(rows, reference)
    assessment.update(
        outcome="condition_met",
        reason="earliest_tail_meets_energy_tolerance",
        candidate_input_index=selected_tail[0]["requested_index"],
        evidence_count=len(selected_tail),
        energy_span_meV_per_atom=selected_span,
    )
    return assessment, issues


def _not_assessed_lattice_fit(
    quantity: str,
    tolerance: float,
    reason: str,
    *,
    sample_indices: list[int] | None = None,
    minimum_index: int | None = None,
    residual: float | None = None,
) -> dict[str, Any]:
    return {
        "status": "not_assessed",
        "reason": reason,
        "method": "five_point_local_quadratic",
        "scope": "five neighboring samples within the submitted lattice scan",
        "energy_quantity": quantity,
        "energy_basis": "eV/atom",
        "sample_input_indices": sample_indices or [],
        "sampled_minimum_input_index": minimum_index,
        "fit_volume_A3_per_cell": None,
        "relative_linear_scale_to_sampled_minimum": None,
        "max_abs_residual_mev_per_atom": residual,
        "residual_tolerance_mev_per_atom": tolerance,
    }


def _dot(left: list[Fraction], right: list[Fraction]) -> Fraction:
    return sum((a * b for a, b in zip(left, right, strict=True)), Fraction(0))


def _quadratic_least_squares(xs: list[Fraction], ys: list[Fraction]) -> tuple[Fraction, Fraction, Fraction] | None:
    """Orthogonalize without normalization to keep the five-point fit exact."""
    columns = [
        [value * value for value in xs],
        xs,
        [Fraction(1) for _ in xs],
    ]
    orthogonal: list[list[Fraction]] = []
    upper = [[Fraction(0) for _ in range(3)] for _ in range(3)]
    squared_norms: list[Fraction] = []
    for column_index, source in enumerate(columns):
        vector = list(source)
        for previous_index, (basis, squared_norm) in enumerate(zip(orthogonal, squared_norms, strict=True)):
            projection = _dot(basis, vector) / squared_norm
            upper[previous_index][column_index] = projection
            vector = [value - projection * basis_value for value, basis_value in zip(vector, basis, strict=True)]
        norm_squared = _dot(vector, vector)
        if norm_squared == 0:
            return None
        squared_norms.append(norm_squared)
        orthogonal.append(vector)
    if min(squared_norms) * 10**24 <= max(squared_norms):
        return None

    coefficients = [_dot(basis, ys) / norm for basis, norm in zip(orthogonal, squared_norms, strict=True)]
    for index in range(2, -1, -1):
        coefficients[index] -= sum(
            (upper[index][column] * coefficients[column] for column in range(index + 1, 3)), Fraction(0)
        )
    return coefficients[0], coefficients[1], coefficients[2]


def _local_lattice_fit(
    rows: list[dict[str, Any]],
    quantity: str,
    tolerance: float,
    assessment: dict[str, Any],
) -> dict[str, Any]:
    minimum_index = assessment.get("reference_input_index")
    if assessment.get("reason") == "multiple_samples_within_energy_tolerance":
        return _not_assessed_lattice_fit(
            quantity, tolerance, "sampled_minimum_not_unique", minimum_index=minimum_index
        )
    if assessment.get("outcome") != "sampled_minimum_bracketed":
        reason = (
            "sampled_minimum_not_bracketed"
            if assessment.get("outcome") == "sampled_minimum_unbracketed"
            else "sampled_minimum_not_assessed"
        )
        return _not_assessed_lattice_fit(quantity, tolerance, reason, minimum_index=minimum_index)

    ordered_indices = assessment.get("sorted_input_indices")
    if not isinstance(ordered_indices, list) or type(minimum_index) is not int or minimum_index not in ordered_indices:
        return _not_assessed_lattice_fit(quantity, tolerance, "sorted_lattice_samples_unavailable")
    minimum_position = ordered_indices.index(minimum_index)
    if minimum_position < 2 or minimum_position + 2 >= len(ordered_indices):
        return _not_assessed_lattice_fit(
            quantity, tolerance, "five_point_stencil_unavailable", minimum_index=minimum_index
        )
    sample_indices = ordered_indices[minimum_position - 2 : minimum_position + 3]
    row_by_index = {row.get("requested_index"): row for row in rows}
    sample_rows = [row_by_index.get(index) for index in sample_indices]
    if any(not isinstance(row, dict) for row in sample_rows):
        return _not_assessed_lattice_fit(
            quantity,
            tolerance,
            "five_point_stencil_unavailable",
            sample_indices=sample_indices,
            minimum_index=minimum_index,
        )

    fit = _not_assessed_lattice_fit(
        quantity, tolerance, "fit_numeric_range_exceeded", sample_indices=sample_indices, minimum_index=minimum_index
    )
    try:
        volumes = [Fraction(str(row["scan_value"])) for row in sample_rows]
        atom_counts = [row.get("atom_count") for row in sample_rows]
        total_energies = [_row_total_energy(row) for row in sample_rows]
        if volumes[0] <= 0 or any(
            type(count) is not int or count <= 0 or energy is None
            for count, energy in zip(atom_counts, total_energies, strict=True)
        ):
            return fit
        if not (volumes[0] < volumes[1] < volumes[2] < volumes[3] < volumes[4]):
            return fit | {"reason": "five_point_stencil_not_strictly_ordered"}
        energies = [Fraction(energy) / count for count, energy in zip(atom_counts, total_energies, strict=True)]
        minimum_energy = energies[2]
        if energies[1] <= minimum_energy or energies[3] <= minimum_energy:
            return fit | {"reason": "sampled_minimum_not_bracketed"}

        center = (volumes[0] + volumes[-1]) / 2
        scale = (volumes[-1] - volumes[0]) / 2
        xs = [(volume - center) / scale for volume in volumes]
        ys = [energy - minimum_energy for energy in energies]
        coefficients = _quadratic_least_squares(xs, ys)
        if coefficients is None:
            return fit | {"reason": "fit_design_ill_conditioned"}
        quadratic, linear, constant = coefficients
        if quadratic <= 0:
            return fit | {"reason": "fit_curvature_not_positive"}
        vertex_volume = center - scale * linear / (2 * quadratic)
        if not volumes[1] <= vertex_volume <= volumes[3]:
            return fit | {"reason": "fit_vertex_outside_adjacent_samples"}
        residual = max(
            abs((quadratic * x * x + linear * x + constant - y) * 1000)
            for x, y in zip(xs, ys, strict=True)
        )
        fit["max_abs_residual_mev_per_atom"] = _finite_float(residual)
        if fit["max_abs_residual_mev_per_atom"] is None:
            return fit
        if residual > Fraction(str(tolerance)):
            return fit | {"reason": "fit_residual_exceeds_tolerance"}
        fit_volume = _finite_float(vertex_volume)
        ratio = _finite_float(vertex_volume / volumes[2])
        if fit_volume is None or ratio is None or ratio <= 0:
            return fit
        return fit | {
            "status": "accepted",
            "reason": "five_point_local_quadratic_passed",
            "fit_volume_A3_per_cell": fit_volume,
            "relative_linear_scale_to_sampled_minimum": math.cbrt(ratio),
        }
    except (TypeError, ValueError, KeyError):
        return fit
