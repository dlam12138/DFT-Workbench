"""Pure line-path and band-edge algorithms for VASP electronic data."""

from __future__ import annotations

import math
from itertools import islice
from typing import Any

ENERGY_DEGENERACY_TOL = 1e-5
K_DEGENERACY_TOL = 1e-6
OCCUPATION_EPS = 1e-6
HOT_TAIL_EPS = 1e-3


def _close_fractional(left: list[float], right: list[float], tolerance: float = 1e-5) -> bool:
    return len(left) == 3 and len(right) == 3 and all(
        abs(a - b) <= tolerance for a, b in zip(left, right, strict=True)
    )


def _fractional(row: dict[str, Any]) -> list[float]:
    return [row["kx_fractional"], row["ky_fractional"], row["kz_fractional"]]


def _reciprocal_matrix(lattice: list[list[float]]) -> list[list[float]]:
    # Lattice vectors are rows. B = 2π A⁻ᵀ; a reciprocal fractional row
    # vector is transformed as delta @ B.
    matrix = [[float(lattice[row][column]) for column in range(3)] for row in range(3)]
    det = (
        matrix[0][0] * (matrix[1][1] * matrix[2][2] - matrix[1][2] * matrix[2][1])
        - matrix[0][1] * (matrix[1][0] * matrix[2][2] - matrix[1][2] * matrix[2][0])
        + matrix[0][2] * (matrix[1][0] * matrix[2][1] - matrix[1][1] * matrix[2][0])
    )
    if not math.isfinite(det) or abs(det) < 1e-18:
        raise ValueError("singular lattice")
    inverse = [
        [
            (matrix[(column + 1) % 3][(row + 1) % 3] * matrix[(column + 2) % 3][(row + 2) % 3]
             - matrix[(column + 1) % 3][(row + 2) % 3] * matrix[(column + 2) % 3][(row + 1) % 3]) / det
            for column in range(3)
        ]
        for row in range(3)
    ]
    scale = 2.0 * math.pi
    return [[scale * inverse[column][row] for column in range(3)] for row in range(3)]


def _reciprocal_distance_matrix(delta: list[float], b: list[list[float]]) -> float:
    b0, b1, b2 = b
    d0, d1, d2 = delta
    cx = d0 * b0[0] + d1 * b1[0] + d2 * b2[0]
    cy = d0 * b0[1] + d1 * b1[1] + d2 * b2[1]
    cz = d0 * b0[2] + d1 * b1[2] + d2 * b2[2]
    value = math.sqrt(cx * cx + cy * cy + cz * cz)
    if not math.isfinite(value):
        raise ValueError("non-finite reciprocal distance")
    return value


def _reciprocal_distance(delta: list[float], lattice: list[list[float]]) -> float:
    return _reciprocal_distance_matrix(delta, _reciprocal_matrix(lattice))


def line_path_rows(
    states: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    points_per_segment: int,
    lattice: list[list[float]],
) -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Validate line-mode KPOINTS against EIGENVAL and attach path distances."""
    if not segments or not 1 <= len(segments) <= 256 or type(points_per_segment) is not int or points_per_segment < 2:
        raise ValueError("unsupported line-mode KPOINTS")
    b_matrix = _reciprocal_matrix(lattice)
    unique: dict[int, tuple[int, float, float, float, float]] = {}
    for row in states:
        k_index = row.get("k_index")
        if type(k_index) is not int or k_index < 1:
            raise ValueError("invalid k index")
        sig = (
            k_index,
            row["kx_fractional"],
            row["ky_fractional"],
            row["kz_fractional"],
            row["k_weight"],
        )
        existing = unique.get(k_index)
        if existing is None:
            unique[k_index] = sig
        elif existing != sig:
            raise ValueError("inconsistent EIGENVAL k-point")
    expected_count = len(segments) * points_per_segment
    if len(unique) != expected_count or sorted(unique) != list(range(1, expected_count + 1)):
        raise ValueError("KPOINTS and EIGENVAL dimensions differ")
    annotated: dict[int, dict[str, Any]] = {}
    segment_metadata: list[dict[str, Any]] = []
    cumulative = 0.0
    for segment_index, segment in enumerate(segments, start=1):
        start = segment.get("start", {}).get("coordinates")
        end = segment.get("end", {}).get("coordinates")
        count = segment.get("points")
        if (
            type(start) is not list or type(end) is not list or len(start) != 3 or len(end) != 3
            or count != points_per_segment
            or any(type(value) not in {int, float} or not math.isfinite(value) for value in [*start, *end])
        ):
            raise ValueError("invalid line segment")
        start = [float(value) for value in start]
        end = [float(value) for value in end]
        segment_rows: list[dict[str, Any]] = []
        for local_index in range(points_per_segment):
            k_index = (segment_index - 1) * points_per_segment + local_index + 1
            fraction = local_index / (points_per_segment - 1)
            expected = [start[axis] + fraction * (end[axis] - start[axis]) for axis in range(3)]
            u_cur = unique[k_index]
            actual = [u_cur[1], u_cur[2], u_cur[3]]
            if not _close_fractional(expected, actual):
                raise ValueError("KPOINTS line does not match EIGENVAL order")
            if local_index:
                u_prev = unique[k_index - 1]
                cumulative += _reciprocal_distance_matrix(
                    [actual[0] - u_prev[1], actual[1] - u_prev[2], actual[2] - u_prev[3]],
                    b_matrix,
                )
            point = {
                "segment_index": segment_index,
                "k_index": k_index,
                "distance_inv_A": cumulative,
            }
            annotated[k_index] = point
            segment_rows.append(point)
        segment_metadata.append({
            "segment_index": segment_index,
            "start": {"coordinates": start, "label": segment.get("start", {}).get("label", "")},
            "end": {"coordinates": end, "label": segment.get("end", {}).get("label", "")},
            "points": points_per_segment,
            "k_first": segment_rows[0]["k_index"],
            "k_last": segment_rows[-1]["k_index"],
        })
    return annotated, segment_metadata


def _occupation(value: Any, spin: str) -> str:
    if spin not in {"sum", "up", "down"}:
        raise ValueError("unsupported EIGENVAL spin channel")
    if type(value) not in {int, float} or not math.isfinite(value) or value < -1e-6 or value > 1.0 + 1e-6:
        raise ValueError("unsupported EIGENVAL occupation")
    if value > 0.5 + OCCUPATION_EPS:
        return "occupied"
    if value < 0.5 - OCCUPATION_EPS:
        return "empty"
    return "partial"


def _same_k(left: list[float], right: list[float]) -> bool:
    return all(abs(a - b - round(a - b)) <= K_DEGENERACY_TOL for a, b in zip(left, right, strict=True))


def _edge(energy: float | None, positions: list[dict[str, Any]]) -> dict[str, Any]:
    positions = sorted(positions, key=lambda item: (item["k_index"], item["spin"], item["band_index"]))
    return {"energy_eV": energy, "count": len(positions), "positions": positions[:8], "truncated": len(positions) > 8}


def _occupied_band_count_summary(k_indices: list[int], counts: list[int]) -> dict[str, Any]:
    sample_limit = 8
    distinct = sorted(set(counts))
    inconsistent_count = 0
    inconsistent_samples = []
    for k_index, count in zip(k_indices, counts, strict=True):
        if counts and count != counts[0]:
            inconsistent_count += 1
            if len(inconsistent_samples) < sample_limit:
                inconsistent_samples.append({"k_index": k_index, "count": count})
    return {
        "k_point_count": len(counts),
        "min": min(counts) if counts else None,
        "max": max(counts) if counts else None,
        "distinct_counts": distinct[:16],
        "distinct_counts_truncated": len(distinct) > 16,
        "samples": [
            {"k_index": k_index, "count": count}
            for k_index, count in islice(zip(k_indices, counts, strict=True), sample_limit)
        ],
        "inconsistent_count": inconsistent_count,
        "inconsistent_samples": inconsistent_samples,
        "truncated": len(counts) > sample_limit or len(distinct) > 16 or inconsistent_count > sample_limit,
    }


def analyze_band_gap(
    rows: list[dict[str, Any]],
    path_by_k: dict[int, dict[str, Any]],
    *,
    fermi_raw_eV: float | None,
    zero_eV: float | None,
    fermi_tolerance_eV: float = ENERGY_DEGENERACY_TOL,
) -> dict[str, Any]:
    """Apply the fixed majority_v1 occupancy and sampled-path edge policy."""
    if not rows or not path_by_k:
        raise ValueError("band states or path are missing")
    if (fermi_raw_eV is not None and (type(fermi_raw_eV) not in {int, float} or not math.isfinite(fermi_raw_eV))
            or type(fermi_tolerance_eV) not in {int, float} or not math.isfinite(fermi_tolerance_eV)
            or fermi_tolerance_eV < 0):
        raise ValueError("invalid Fermi partition evidence")
    prepared: list[dict[str, Any]] = []
    hot_tail_count = 0
    occupancy_counts = {"occupied": 0, "empty": 0, "partial": 0}
    for row in rows:
        energy = row.get("energy_eV")
        occupation = row.get("occupation_raw")
        if (type(energy) not in {int, float} or not math.isfinite(energy)
                or type(row.get("k_index")) is not int or type(row.get("band_index")) is not int):
            raise ValueError("non-finite eigenvalue")
        classification = _occupation(occupation, row.get("spin"))
        occupancy_counts[classification] += 1
        if ((classification == "occupied" and occupation < 1.0 - HOT_TAIL_EPS)
                or (classification == "empty" and occupation > HOT_TAIL_EPS)):
            hot_tail_count += 1
        path = path_by_k.get(row.get("k_index"))
        if path is None:
            raise ValueError("k-point is outside the validated path")
        item = {**row, "raw_energy_eV": float(energy), "classification": classification, **path}
        if zero_eV is not None:
            item["energy_eV"] = float(energy) - zero_eV
        else:
            item["energy_eV"] = None
        prepared.append(item)

    spins = list(dict.fromkeys(item["spin"] for item in prepared))
    by_key: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for item in prepared:
        by_key.setdefault((item["k_index"], item["spin"]), []).append(item)
    for group in by_key.values():
        group.sort(key=lambda item: item["band_index"])
        if [item["band_index"] for item in group] != list(range(1, len(group) + 1)):
            raise ValueError("band indices are incomplete")

    per_spin: dict[str, Any] = {}
    all_valence: list[dict[str, Any]] = []
    all_conduction: list[dict[str, Any]] = []
    direct_candidates: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    metal_crossings: list[dict[str, Any]] = []
    spin_validity: dict[str, bool] = {}
    spin_partition: dict[str, bool | None] = {}
    spin_reasons_by_name: dict[str, list[str]] = {}
    expected_k_indices = sorted(path_by_k)
    for spin in spins:
        selected = [item for item in prepared if item["spin"] == spin]
        spin_counts = {"occupied": 0, "empty": 0, "partial": 0}
        spin_hot_tail = 0
        for item in selected:
            classification = item["classification"]
            spin_counts[classification] += 1
            if ((classification == "occupied" and item["occupation_raw"] < 1.0 - HOT_TAIL_EPS)
                    or (classification == "empty" and item["occupation_raw"] > HOT_TAIL_EPS)):
                spin_hot_tail += 1
        spin_ambiguous = spin_counts["partial"] > 0
        valence = [item for item in selected if item["classification"] == "occupied"]
        conduction = [item for item in selected if item["classification"] == "empty"]
        spin_groups = [by_key.get((k_index, spin), []) for k_index in expected_k_indices]
        group_band_counts = [len(group) for group in spin_groups]
        occupied_counts = [sum(item["classification"] == "occupied" for item in group) for group in spin_groups]
        band_order_complete = (
            len(spin_groups) == len(expected_k_indices)
            and all(group and [item["band_index"] for item in group] == list(range(1, len(group) + 1))
                    for group in spin_groups)
            and len(set(group_band_counts)) == 1
        )
        occupied_counts_consistent = bool(occupied_counts) and len(set(occupied_counts)) == 1
        both_sides_covered = band_order_complete and all(
            0 < count < band_count for count, band_count in zip(occupied_counts, group_band_counts, strict=True)
        )
        if fermi_raw_eV is None:
            partition_consistent: bool | None = None
        else:
            partition_consistent = all(
                (item["classification"] != "occupied" or item["raw_energy_eV"] < fermi_raw_eV - fermi_tolerance_eV)
                and (item["classification"] != "empty" or item["raw_energy_eV"] > fermi_raw_eV + fermi_tolerance_eV)
                for item in selected
            )
        spin_is_valid = (
            band_order_complete and occupied_counts_consistent and both_sides_covered
            and not spin_ambiguous and partition_consistent is True
        )
        spin_reasons = []
        if not band_order_complete:
            spin_reasons.append("band_order_incomplete")
        if not occupied_counts_consistent:
            spin_reasons.append("occupied_band_count_inconsistent")
        if band_order_complete and not both_sides_covered:
            spin_reasons.append("valence_or_conduction_coverage_missing")
        if spin_ambiguous:
            spin_reasons.append("partial_occupations_ambiguous")
        if partition_consistent is None:
            spin_reasons.append("fermi_missing_for_occupation_partition")
        elif not partition_consistent:
            spin_reasons.append("fermi_partition_inconsistent")
        spin_reasons_by_name[spin] = spin_reasons
        spin_validity[spin] = spin_is_valid
        spin_partition[spin] = partition_consistent
        if valence:
            v_energy = max(item["raw_energy_eV"] for item in valence)
            v_edges = [item for item in valence if abs(item["raw_energy_eV"] - v_energy) <= ENERGY_DEGENERACY_TOL]
        else:
            v_energy, v_edges = None, []
        if conduction:
            c_energy = min(item["raw_energy_eV"] for item in conduction)
            c_edges = [item for item in conduction if abs(item["raw_energy_eV"] - c_energy) <= ENERGY_DEGENERACY_TOL]
        else:
            c_energy, c_edges = None, []
        if spin_is_valid:
            all_valence.extend(v_edges)
            all_conduction.extend(c_edges)
        for group in spin_groups:
            occupied = [item for item in group if item["classification"] == "occupied"]
            empty = [item for item in group if item["classification"] == "empty"]
            if occupied and empty:
                local_v = max(occupied, key=lambda item: item["raw_energy_eV"])
                local_c = min(empty, key=lambda item: item["raw_energy_eV"])
                direct_candidates.append((local_c["raw_energy_eV"] - local_v["raw_energy_eV"], local_v, local_c))
        if fermi_raw_eV is not None:
            by_segment_band: dict[tuple[int, int], list[dict[str, Any]]] = {}
            for item in selected:
                by_segment_band.setdefault((item["segment_index"], item["band_index"]), []).append(item)
            for (_, _band), curve in by_segment_band.items():
                curve.sort(key=lambda item: item["k_index"])
                for left, right in zip(curve, curve[1:], strict=False):
                    if right["k_index"] != left["k_index"] + 1:
                        continue
                    if left["classification"] == right["classification"] or "partial" in {
                        left["classification"], right["classification"]
                    }:
                        continue
                    a = left["raw_energy_eV"] - fermi_raw_eV
                    b = right["raw_energy_eV"] - fermi_raw_eV
                    if a == 0.0 or b == 0.0 or a * b < 0.0:
                        metal_crossings.append({
                            "spin": spin,
                            "band_index": left["band_index"],
                            "k_first": left["k_index"],
                            "k_last": right["k_index"],
                            "segment_index": left["segment_index"],
                        })
        spin_status = "unknown" if not spin_is_valid else "partial" if spin_hot_tail else "ok"
        trusted_v_energy = v_energy if spin_is_valid else None
        trusted_c_energy = c_energy if spin_is_valid else None
        trusted_v_edges = v_edges if spin_is_valid else []
        trusted_c_edges = c_edges if spin_is_valid else []
        per_spin[spin] = {
            "status": spin_status,
            "vbm": _edge(None if trusted_v_energy is None or zero_eV is None else trusted_v_energy - zero_eV,
                         [_public_position(item) for item in trusted_v_edges]),
            "cbm": _edge(None if trusted_c_energy is None or zero_eV is None else trusted_c_energy - zero_eV,
                         [_public_position(item) for item in trusted_c_edges]),
            "band_gap_eV": None if trusted_v_energy is None or trusted_c_energy is None else trusted_c_energy - trusted_v_energy,
            "minimum_direct_gap_eV": min(
                (value for value, _v, _c in direct_candidates if _v["spin"] == spin), default=None
            ) if spin_is_valid else None,
            "occupation_counts": {**spin_counts, "thermal_tail": spin_hot_tail},
            "occupied_band_count_by_k": _occupied_band_count_summary(expected_k_indices, occupied_counts),
            "band_order_complete": band_order_complete,
            "occupied_band_counts_consistent": occupied_counts_consistent,
            "fermi_partition_consistent": partition_consistent,
            "reasons": spin_reasons,
        }

    all_complete = all(spin_validity.values())
    if all_valence:
        v_energy_all = max(item["raw_energy_eV"] for item in all_valence)
        v_edges_all = [item for item in all_valence if abs(item["raw_energy_eV"] - v_energy_all) <= ENERGY_DEGENERACY_TOL]
    else:
        v_energy_all, v_edges_all = None, []
    if all_conduction:
        c_energy_all = min(item["raw_energy_eV"] for item in all_conduction)
        c_edges_all = [item for item in all_conduction if abs(item["raw_energy_eV"] - c_energy_all) <= ENERGY_DEGENERACY_TOL]
    else:
        c_energy_all, c_edges_all = None, []
    signed_gap = None if not all_complete or v_energy_all is None or c_energy_all is None else c_energy_all - v_energy_all
    metal = None if fermi_raw_eV is None else bool(metal_crossings)
    overlap = None if signed_gap is None else signed_gap < -ENERGY_DEGENERACY_TOL
    touching = None if signed_gap is None else abs(signed_gap) <= ENERGY_DEGENERACY_TOL and not metal
    gap = 0.0 if metal is True and all_complete else signed_gap
    direct_gap = min((item[0] for item in direct_candidates), default=None) if all_complete else None
    direct_edge_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if v_edges_all and c_edges_all:
        if len(v_edges_all) * len(c_edges_all) <= 64 or K_DEGENERACY_TOL >= 0.25 or K_DEGENERACY_TOL <= 0.0:
            for valence in v_edges_all:
                val_frac = _fractional(valence)
                for conduction in c_edges_all:
                    if _same_k(val_frac, _fractional(conduction)):
                        direct_edge_pairs.append((valence, conduction))
        else:
            n_bins = max(4, min(10_000, int(0.5 / K_DEGENERACY_TOL)))
            c_grid: dict[tuple[int, int, int], list[tuple[list[float], dict[str, Any]]]] = {}
            for conduction in c_edges_all:
                c_frac = _fractional(conduction)
                b_key = (
                    math.floor((c_frac[0] % 1.0) * n_bins) % n_bins,
                    math.floor((c_frac[1] % 1.0) * n_bins) % n_bins,
                    math.floor((c_frac[2] % 1.0) * n_bins) % n_bins,
                )
                c_grid.setdefault(b_key, []).append((c_frac, conduction))
            for valence in v_edges_all:
                val_frac = _fractional(valence)
                vx = math.floor((val_frac[0] % 1.0) * n_bins) % n_bins
                vy = math.floor((val_frac[1] % 1.0) * n_bins) % n_bins
                vz = math.floor((val_frac[2] % 1.0) * n_bins) % n_bins
                for dx in (-1, 0, 1):
                    bx = (vx + dx) % n_bins
                    for dy in (-1, 0, 1):
                        by = (vy + dy) % n_bins
                        for dz in (-1, 0, 1):
                            bucket = c_grid.get((bx, by, (vz + dz) % n_bins))
                            if not bucket:
                                continue
                            for c_frac, conduction in bucket:
                                if _same_k(val_frac, c_frac):
                                    direct_edge_pairs.append((valence, conduction))
    direct = bool(direct_edge_pairs) if all_complete else False
    spin_conserving = any(valence["spin"] == conduction["spin"] for valence, conduction in direct_edge_pairs)
    if not all_complete or zero_eV is None:
        state = "unknown"
    elif hot_tail_count:
        state = "partial"
    else:
        state = "ok"
    fermi_partition_consistent: bool | None
    partition_values = list(spin_partition.values())
    fermi_partition_consistent = (
        None if any(value is None for value in partition_values)
        else all(value is True for value in partition_values)
    )
    overall_counts = {
        **occupancy_counts,
        "thermal_tail": hot_tail_count,
    }
    reasons = sorted({reason for values in spin_reasons_by_name.values() for reason in values})
    return {
        "status": state,
        "occupation_policy": "majority_v1",
        "reasons": reasons,
        "occupation_counts": overall_counts,
        "fermi_partition_consistent": fermi_partition_consistent,
        "scope": "sampled_path",
        "interpretation": "Extrema are along the sampled k path and are not extrapolated to the full Brillouin zone.",
        "vbm": _edge(None if not all_complete or v_energy_all is None or zero_eV is None else v_energy_all - zero_eV,
                     [_public_position(item) for item in v_edges_all] if all_complete else []),
        "cbm": _edge(None if not all_complete or c_energy_all is None or zero_eV is None else c_energy_all - zero_eV,
                     [_public_position(item) for item in c_edges_all] if all_complete else []),
        "signed_separation_eV": signed_gap,
        "band_gap_eV": gap,
        "minimum_direct_gap_eV": direct_gap,
        "directness": "unknown" if not all_complete or direct_gap is None else "direct" if direct else "indirect",
        "spin_conserving_direct": spin_conserving if direct_gap is not None else None,
        "metal_on_path": metal,
        "overlap": overlap,
        "touching": touching,
        "crossings": metal_crossings[:8],
        "crossing_count": len(metal_crossings),
        "per_spin": per_spin,
    }


def _public_position(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "k_index": item["k_index"],
        "band_index": item["band_index"],
        "spin": item["spin"],
        "segment_index": item["segment_index"],
        "kx_fractional": item["kx_fractional"],
        "ky_fractional": item["ky_fractional"],
        "kz_fractional": item["kz_fractional"],
    }


__all__ = ["analyze_band_gap", "line_path_rows"]
