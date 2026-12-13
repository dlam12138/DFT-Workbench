"""Reciprocal line-mode band dispersion, band-gap classification, and PROCAR projection analysis."""

from __future__ import annotations

import math
from typing import Any

from ...core.errors import ErrorCode
from .bands import analyze_band_gap, line_path_rows
from .dos import canonical_orbital, expand_orbitals, finite_number
from .dos_analysis import choose_spins, site_selection
from .reference import (
    ORBITALS,
    SPINS,
    _invalid,
    analysis_gate_reason,
    fermi_tolerance,
    mark_band_gap_untrusted,
    resolve_energy_reference,
    smearing_evidence,
)


def load_validated_eigenval_and_kpath(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    context: dict[str, Any],
) -> tuple[int, int, int, set[str], list[dict[str, Any]], dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Validate EIGENVAL state coverage and reciprocal line-mode KPOINTS ordering."""
    eigen_summary = service._eigen_summary(workspace_id, calculation_path)
    ispin = eigen_summary.get("ispin")
    if ispin not in {1, 2} or eigen_summary.get("header_ispin") != ispin:
        _invalid("EIGENVAL spin evidence is inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
    state_rows, _state_page = service._all_pages(
        "vasp.read_eigenval", {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "states"},
    )
    nkpts, nbands = eigen_summary.get("nkpts"), eigen_summary.get("nbands")
    if type(nkpts) is not int or type(nbands) is not int or len(state_rows) != nkpts * nbands * ispin:
        _invalid("EIGENVAL state dimensions are inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    keys: set[tuple[int, int, str]] = set()
    for row in state_rows:
        key = (row.get("k_index"), row.get("band_index"), row.get("spin"))
        if key in keys:
            _invalid("EIGENVAL contains duplicate state keys.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        keys.add(key)
    expected_spins = {"sum"} if ispin == 1 else set(SPINS)
    expected_keys = {(k, band, spin) for k in range(1, nkpts + 1) for band in range(1, nbands + 1) for spin in expected_spins}
    if keys != expected_keys:
        _invalid("EIGENVAL state coverage is incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")

    kpath_rows, kpath_page = service._all_pages(
        "vasp.read_electronic_context", {"workspace_id": workspace_id,
                                           "calculation_path": calculation_path, "view": "kpath"},
    )
    if str(kpath_page.get("coordinate_system", "")).casefold() not in {"reciprocal", "reciprocal_lattice"}:
        _invalid("Only reciprocal line-mode KPOINTS is supported for band analysis.",
                 code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
    points_per_segment = kpath_page.get("points_per_segment")
    if type(points_per_segment) is not int or not kpath_rows:
        _invalid("KPOINTS does not provide a supported reciprocal line path.",
                 code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
    lattice = context.get("lattice")
    if type(lattice) is not list:
        _invalid("POSCAR lattice is required for reciprocal distance.",
                 code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
    try:
        path_by_k, segments = line_path_rows(state_rows, kpath_rows, points_per_segment, lattice)
    except (KeyError, TypeError, ValueError, OverflowError):
        _invalid("KPOINTS line segments do not match EIGENVAL order or structure.",
                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    return ispin, nkpts, nbands, expected_spins, state_rows, path_by_k, segments


def load_procar_projections(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    params: dict[str, Any],
    nkpts: int,
    nbands: int,
    ispin: int,
    state_rows: list[dict[str, Any]],
) -> tuple[dict[tuple[int, int, str], float], list[dict[str, Any]], list[str]]:
    """Read, cross-verify, and aggregate site/orbital PROCAR weights against EIGENVAL."""
    sites = service._sites(workspace_id, calculation_path)
    selected_sites, selected_elements, _selected_indices = site_selection(
        sites, params.get("elements"), params.get("atom_indices"),
    )
    procar_summary = service._call(
        "vasp.read_procar", workspace_id=workspace_id,
        calculation_path=calculation_path, view="summary",
    )
    if (procar_summary.get("nkpts") != nkpts or procar_summary.get("nbands") != nbands
            or procar_summary.get("nions") != len(sites) or procar_summary.get("ispin") != ispin):
        _invalid("PROCAR and EIGENVAL dimensions or spin layouts differ.",
                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    available_orbitals = procar_summary.get("orbitals")
    if type(available_orbitals) is not list or not available_orbitals:
        _invalid("PROCAR has no usable orbital layout.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
    if params.get("orbitals") is None:
        selected_orbitals = list(available_orbitals)
    else:
        chosen = params["orbitals"]
        if type(chosen) is not list or not 1 <= len(chosen) <= 16 or any(
            type(item) is not str or canonical_orbital(item) not in ORBITALS for item in chosen
        ):
            _invalid("Projection orbitals are invalid.")
        try:
            selected_orbitals, missing_orbitals = expand_orbitals(
                [canonical_orbital(item) for item in chosen], available_orbitals,
            )
        except ValueError:
            _invalid("Projection orbital selectors are duplicated or overlap.")
        if missing_orbitals or not selected_orbitals:
            _invalid("The requested PROCAR orbital components are unavailable.",
                     code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
    procar_rows, _procar_page = service._all_pages(
        "vasp.read_procar", {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "weights"},
    )
    nions = len(sites)
    expected_blocks = nkpts * nbands * ispin
    if len(procar_rows) != expected_blocks * (nions + 1):
        _invalid("PROCAR ion and block-total coverage is incomplete.",
                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    eigen_by_key = {(row["k_index"], row["band_index"], row["spin"]): row for row in state_rows}
    ions_by_key: dict[tuple[int, int, str], dict[int, dict[str, Any]]] = {}
    totals_by_key: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in procar_rows:
        key = (row.get("k_index"), row.get("band_index"), row.get("spin"))
        if key not in eigen_by_key:
            _invalid("PROCAR state keys do not map to EIGENVAL.",
                     code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        if row.get("row_kind") == "block_total":
            if key in totals_by_key:
                _invalid("PROCAR repeats a block total.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            totals_by_key[key] = row
        elif row.get("row_kind") == "ion":
            ion_index = row.get("site_index")
            if type(ion_index) is not int or not 1 <= ion_index <= nions:
                _invalid("PROCAR ion index is invalid.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            bucket = ions_by_key.setdefault(key, {})
            if ion_index in bucket:
                _invalid("PROCAR repeats an ion projection.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            bucket[ion_index] = row
        else:
            _invalid("PROCAR row kind is unsupported.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    expected_ions = set(range(1, nions + 1))
    if set(totals_by_key) != set(eigen_by_key) or set(ions_by_key) != set(eigen_by_key) or any(
        set(value) != expected_ions for value in ions_by_key.values()
    ):
        _invalid("PROCAR state and ion keys do not completely cover EIGENVAL.",
                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    matches: dict[int, bool] = {1: True, 2: ispin == 1}
    for key, eigen in eigen_by_key.items():
        procar = totals_by_key[key]
        for row in [procar, *ions_by_key[key].values()]:
            for coord_key in ("kx_fractional", "ky_fractional", "kz_fractional"):
                if abs(float(row[coord_key]) - float(eigen[coord_key])) > 1e-5:
                    _invalid("PROCAR and EIGENVAL k coordinates differ.",
                             code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            if abs(float(row["k_weight"]) - float(eigen["k_weight"])) > 1e-6:
                _invalid("PROCAR and EIGENVAL k weights differ.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            if abs(float(row["energy_eV"]) - float(eigen["energy_eV"])) > 5.1e-7:
                _invalid("PROCAR and EIGENVAL energies differ.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            procar_occ = float(row["occupation_raw"])
            eigen_occ = float(eigen["occupation_raw"])
            matches[1] &= abs(procar_occ - eigen_occ) <= 5.1e-7
            if ispin == 1:
                matches[2] &= abs(procar_occ / 2.0 - eigen_occ) <= 5.1e-7
    viable = [scale for scale, matched in matches.items() if matched]
    if len(viable) != 1:
        _invalid("PROCAR occupation normalization is ambiguous or inconsistent.",
                 code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
    projection: dict[tuple[int, int, str], float] = {}
    selected_site_indices = {item["site_index"] for item in selected_sites}
    for key in eigen_by_key:
        values: list[float] = []
        for ion_index, row in ions_by_key[key].items():
            if ion_index not in selected_site_indices:
                continue
            orbital_weights = row.get("orbital_weights")
            if type(orbital_weights) is not dict:
                _invalid("PROCAR orbital weights are malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            for orbital in selected_orbitals:
                value = orbital_weights.get(orbital)
                if not finite_number(value):
                    _invalid("A selected PROCAR orbital component is missing.",
                             code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                values.append(float(value))
        projection[key] = math.fsum(values)
    projection_group = [{
        "group_by": "selection", "group_id": "g0001", "element": None,
        "atom_indices": sorted(selected_site_indices), "orbitals": selected_orbitals,
        "weighting": "ion_projection_sum",
    }]
    return projection, projection_group, selected_elements


def compute_band_gap(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    mode: str,
    scf_path: str | None,
    context: dict[str, Any],
    dos_summary: dict[str, Any] | None,
    reference: dict[str, Any],
    own_fermi: float | None,
    zero: float | None,
    ref_reason: str | None,
    state_rows: list[dict[str, Any]],
    expected_spins: set[str],
    path_by_k: dict[int, dict[str, Any]],
    segments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Classify sampled-path band edges and trust gate under majority_v1."""
    try:
        band_data = analyze_band_gap(
            state_rows, path_by_k, fermi_raw_eV=own_fermi, zero_eV=zero,
            fermi_tolerance_eV=fermi_tolerance(context, dos_summary),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        _invalid("The sampled band states do not satisfy majority_v1 requirements.",
                 code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
    band_data["smearing_evidence"] = smearing_evidence(context)
    gate_reason = analysis_gate_reason(context)
    if gate_reason:
        mark_band_gap_untrusted(band_data, gate_reason)
    warnings = [f"Band-gap classification is untrusted: {reason}." for reason in band_data.get("reasons", [])]
    if gate_reason:
        warnings.append(f"Band-gap analysis is untrusted: {gate_reason}.")
    elif band_data["status"] == "partial":
        warnings.append("Band-edge occupations include thermal tails under majority_v1.")
    elif band_data["status"] == "unknown" and not warnings:
        warnings.append("Band-edge classification is unknown under majority_v1.")
    if ref_reason:
        warnings.append("The requested energy reference is unavailable or uncertain.")
    selection = {"kind": "band_gap", "workspace_id": workspace_id,
                 "calculation_path": calculation_path, "energy_reference": mode,
                 "scf_path": scf_path, "occupation_policy": "majority_v1"}
    metadata = service._analysis_metadata(
        "band_gap", reference, selection, [], segments, [],
        {"row_count": 0, "group_ids": [], "spin_channels": list(expected_spins)},
        "majority_v1", band_data["status"], warnings,
    )
    return {"status": band_data["status"], "rows": [], "units": {"energy_eV": "eV", "gap_eV": "eV"},
            "warnings": warnings, "source_files": list(service.sources), "analysis": metadata,
            "kind": "band_gap", "band_gap": band_data, "energy_reference": reference}


def compute_bands(service: Any, params: dict[str, Any], *, gap_only: bool) -> dict[str, Any]:
    """Compute validated line-mode band dispersion rows or sampled-path band_gap summary."""
    workspace_id = params["workspace_id"]
    calculation_path = params.get("calculation_path", ".")
    mode = params.get("energy_reference", "calculation_fermi")
    scf_path = params.get("scf_path")
    if (mode == "scf_fermi") != (scf_path is not None):
        _invalid("scf_path must be supplied if and only if energy_reference=scf_fermi.")
    context = service._context(workspace_id, calculation_path)
    dos_summary = service._optional_dos_summary(workspace_id, calculation_path)
    zero, own_fermi, reference, _scf_context, ref_reason = resolve_energy_reference(
        service, workspace_id, calculation_path, mode, scf_path, context, dos_summary,
    )
    ispin, nkpts, nbands, expected_spins, state_rows, path_by_k, segments = load_validated_eigenval_and_kpath(
        service, workspace_id, calculation_path, context,
    )
    if gap_only:
        return compute_band_gap(
            service, workspace_id, calculation_path, mode, scf_path, context, dos_summary,
            reference, own_fermi, zero, ref_reason, state_rows, expected_spins, path_by_k, segments,
        )

    spin_selector = params.get("spin", "channels")
    if spin_selector == "sum":
        _invalid("bands accepts channels, up, or down; spin=sum is not supported.")
    output_spins = choose_spins(ispin, spin_selector, allow_sum=False)
    k_first, k_last = params.get("k_first"), params.get("k_last")
    band_first, band_last = params.get("band_first"), params.get("band_last")
    if (k_first is None) != (k_last is None) or (band_first is None) != (band_last is None):
        _invalid("k_first/k_last and band_first/band_last must be supplied in pairs.")
    k_first, k_last = (1, nkpts) if k_first is None else (k_first, k_last)
    band_first, band_last = (1, nbands) if band_first is None else (band_first, band_last)
    if (type(k_first) is not int or type(k_last) is not int or not 1 <= k_first <= k_last <= nkpts
            or type(band_first) is not int or type(band_last) is not int or not 1 <= band_first <= band_last <= nbands):
        _invalid("The selected k-point or band interval is outside the source dimensions.")
    with_projections = params.get("with_projections", False)
    if type(with_projections) is not bool:
        _invalid("with_projections must be a boolean.")
    projection_requested = any(params.get(name) is not None for name in ("elements", "atom_indices", "orbitals"))
    if projection_requested and not with_projections:
        _invalid("Projection selectors require with_projections=true.")
    projection: dict[tuple[int, int, str], float] | None = None
    projection_group: list[dict[str, Any]] = []
    if with_projections:
        projection, projection_group, selected_elements = load_procar_projections(
            service, workspace_id, calculation_path, params, nkpts, nbands, ispin, state_rows,
        )
    else:
        selected_elements = params.get("elements")

    output_rows: list[dict[str, Any]] = []
    for row in state_rows:
        if row["k_index"] < k_first or row["k_index"] > k_last or row["band_index"] < band_first or row["band_index"] > band_last or row["spin"] not in output_spins:
            continue
        path = path_by_k[row["k_index"]]
        output_rows.append({
            "segment_index": path["segment_index"], "k_index": row["k_index"],
            "kx": row["kx_fractional"], "ky": row["ky_fractional"], "kz": row["kz_fractional"],
            "distance_inv_A": path["distance_inv_A"], "k_weight": row["k_weight"],
            "band_index": row["band_index"], "spin": row["spin"],
            "energy_raw_eV": row["energy_eV"],
            "energy_eV": None if zero is None else row["energy_eV"] - zero,
            "occupation_raw": row["occupation_raw"],
            "projection_weight": None if projection is None else projection[(row["k_index"], row["band_index"], row["spin"])],
        })
    if not output_rows:
        _invalid("The requested band ranges contain no states.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
    from .services import MAX_ANALYSIS_ROWS

    if len(output_rows) > MAX_ANALYSIS_ROWS:
        _invalid("The selected band rows exceed the analysis limit.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
    warnings = []
    status = "ok"
    if zero is None:
        status = "unknown"
        warnings.append("The requested energy reference is unavailable or uncertain; shifted energies are null.")
    selection = {"kind": "bands", "workspace_id": workspace_id, "calculation_path": calculation_path,
                 "energy_reference": mode, "scf_path": scf_path, "spin": spin_selector,
                 "with_projections": with_projections, "k_first": k_first, "k_last": k_last,
                 "band_first": band_first, "band_last": band_last,
                 "elements": selected_elements,
                 "atom_indices": params.get("atom_indices"), "orbitals": params.get("orbitals")}
    coverage_segments = []
    for segment in segments:
        first = max(segment["k_first"], k_first)
        last = min(segment["k_last"], k_last)
        if first <= last:
            coverage_segments.append({"segment_index": segment["segment_index"],
                                      "k_first": first, "k_last": last,
                                      "band_first": band_first, "band_last": band_last})
    coverage = {"row_count": len(output_rows), "group_ids": [item["group_id"] for item in projection_group],
                "spin_channels": output_spins, "band_first": band_first, "band_last": band_last,
                "segment_ranges": coverage_segments}
    units = {"kx": "fractional", "ky": "fractional", "kz": "fractional",
             "distance_inv_A": "1/angstrom", "energy_raw_eV": "eV", "energy_eV": "eV",
             "k_weight": "dimensionless", "occupation_raw": "raw VASP occupation",
             "projection_weight": "dimensionless"}
    metadata = service._analysis_metadata("bands", reference, selection, projection_group, segments,
                                          output_rows, coverage, "procar_projection_v1" if with_projections else "eigenval_line_path_v1",
                                          status, warnings)
    return {"status": status, "rows": output_rows, "units": units, "warnings": warnings,
            "source_files": list(service.sources), "analysis": metadata, "kind": "bands"}
