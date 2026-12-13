"""DOS, site-projected PDOS, and d-band center analysis for VASP electronic data."""

from __future__ import annotations

import math
from typing import Any

from ...core.errors import ErrorCode
from .dos import canonical_orbital, expand_orbitals, finite_number, piecewise_linear_moments
from .reference import ORBITALS, SPINS, _invalid, analysis_gate_reason, resolve_energy_reference


def choose_spins(ispin: int, selector: str, *, allow_sum: bool = True) -> list[str]:
    """Validate and resolve requested output spin channels against ISPIN."""
    if selector not in {"channels", "up", "down", "sum"}:
        _invalid("The spin selector is invalid.")
    available = ["sum"] if ispin == 1 else list(SPINS) if ispin == 2 else []
    if not available:
        _invalid("The source spin layout is unsupported.", code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
    if ispin == 1 and selector in {"up", "down"}:
        _invalid("Spin up/down is not available for ISPIN=1.")
    if selector == "sum":
        if not allow_sum:
            _invalid("Spin sum is not available for this analysis.")
        return available if ispin == 1 else ["sum"]
    if selector in {"up", "down"}:
        if ispin != 2:
            _invalid("Spin up/down requires ISPIN=2.")
        return [selector]
    return available


def shift_rows(rows: list[dict[str, Any]], zero: float | None) -> None:
    """Shift finite raw energies by the resolved E0 energy reference in-place."""
    for row in rows:
        energy = row.get("energy_raw_eV")
        if not finite_number(energy):
            _invalid("A source energy is non-finite.", code=ErrorCode.CALCULATION_INVALID, reason="non_finite")
        row["energy_eV"] = None if zero is None else float(energy) - zero


def site_selection(
    sites: list[dict[str, Any]], elements: Any, atom_indices: Any,
) -> tuple[list[dict[str, Any]], list[str], list[int]]:
    """Intersect bounded element and 1-based atom-index selectors."""
    present_elements = list(dict.fromkeys(str(item.get("element")) for item in sites))
    if elements is not None:
        if type(elements) is not list or not 1 <= len(elements) <= 16 or any(type(item) is not str for item in elements):
            _invalid("elements must contain 1 to 16 element symbols.")
        if len(set(elements)) != len(elements) or any(item not in present_elements for item in elements):
            _invalid("elements contains a duplicate or unavailable element.")
        selected_elements = list(elements)
    else:
        selected_elements = present_elements
    if atom_indices is not None:
        if type(atom_indices) is not list or not 1 <= len(atom_indices) <= 128:
            _invalid("atom_indices must contain 1 to 128 one-based indices.")
        if any(type(item) is not int or not 1 <= item <= len(sites) for item in atom_indices) or len(set(atom_indices)) != len(atom_indices):
            _invalid("atom_indices contains a duplicate or unavailable site.")
        selected_indices = list(atom_indices)
    else:
        selected_indices = [int(item["site_index"]) for item in sites]
    selected = [item for item in sites if item.get("element") in selected_elements and item.get("site_index") in selected_indices]
    if not selected:
        _invalid("The element and atom selectors have an empty intersection.")
    return selected, selected_elements, selected_indices


def energy_window(params: dict[str, Any]) -> tuple[float | None, float | None]:
    """Validate an optional closed [e_min, e_max] energy window."""
    low, high = params.get("e_min"), params.get("e_max")
    if (low is None) != (high is None):
        _invalid("e_min and e_max must be supplied together.")
    if low is None:
        return None, None
    if not finite_number(low) or not finite_number(high) or low >= high:
        _invalid("The energy window must be finite and e_min < e_max.")
    return float(low), float(high)


def groups_for_selection(
    group_by: str, selected_sites: list[dict[str, Any]], orbital_names: list[str],
) -> list[dict[str, Any]]:
    """Expand PDOS or d-band group definitions within the 64-group cap."""
    groups: list[dict[str, Any]] = []
    if group_by == "selection":
        groups = [{"group_by": "selection", "element": None,
                   "atom_indices": [item["site_index"] for item in selected_sites], "orbitals": list(orbital_names)}]
    elif group_by == "element":
        for element in dict.fromkeys(item["element"] for item in selected_sites):
            groups.append({"group_by": "element", "element": element,
                           "atom_indices": [item["site_index"] for item in selected_sites if item["element"] == element],
                           "orbitals": list(orbital_names)})
    elif group_by == "atom":
        groups = [{"group_by": "atom", "element": item["element"],
                   "atom_indices": [item["site_index"]], "orbitals": list(orbital_names)} for item in selected_sites]
    elif group_by == "orbital":
        groups = [{"group_by": "orbital", "element": None,
                   "atom_indices": [item["site_index"] for item in selected_sites], "orbitals": [orbital]}
                  for orbital in orbital_names]
    else:
        _invalid("group_by is invalid.")
    if len(groups) > 64:
        _invalid("The selected data expands to more than 64 groups.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
    for index, group in enumerate(groups, start=1):
        group["group_id"] = f"g{index:04d}"
        group["weighting"] = "each_selected_site_once"
    return groups


def validate_energy_grid(energies: dict[int, float]) -> None:
    """Assert 1-based contiguous indexing and strictly increasing finite DOS energies."""
    if not energies or sorted(energies) != list(range(1, len(energies) + 1)):
        _invalid("The DOS energy grid is incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    ordered = [energies[index] for index in sorted(energies)]
    if any(not math.isfinite(item) for item in ordered) or any(
        right <= left for left, right in zip(ordered, ordered[1:], strict=False)
    ):
        _invalid("The DOS energy grid is not finite and strictly increasing.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")


def coverage_energy(rows: list[dict[str, Any]], groups: list[str] | None = None) -> dict[str, Any]:
    """Summarize energy index span, spin channels, and row count for analysis metadata."""
    indices = sorted({row["energy_index"] for row in rows})
    return {"energy_index_first": indices[0] if indices else None,
            "energy_index_last": indices[-1] if indices else None,
            "energy_index_count": len(indices),
            "group_ids": groups or [],
            "spin_channels": list(dict.fromkeys(row["spin"] for row in rows)),
            "row_count": len(rows)}


def load_total_dos_energy_grid(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    dos_summary: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[int, float]]:
    """Load total DOSCAR rows via public pages and validate spin-consistent energy grid."""
    total_rows, _total_page = service._all_pages(
        "vasp.read_doscar",
        {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "total"},
    )
    if len(total_rows) != dos_summary.get("nedos") * dos_summary.get("ispin"):
        _invalid("DOSCAR total-DOS dimensions are inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    energies: dict[int, float] = {}
    for row in total_rows:
        index = row.get("energy_index")
        energy = row.get("energy_raw_eV")
        if type(index) is not int or not finite_number(energy):
            _invalid("DOSCAR total-DOS rows are malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        previous = energies.setdefault(index, float(energy))
        if previous != energy:
            _invalid("DOSCAR spin channels use different energy grids.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
    validate_energy_grid(energies)
    return total_rows, energies


def load_projected_spectra(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    sites: list[dict[str, Any]],
    selected_sites: list[dict[str, Any]],
    dos_summary: dict[str, Any],
    requested_orbitals: Any,
) -> tuple[dict[int, dict[str, dict[str, dict[int, float]]]], list[str], list[str], dict[str, Any]]:
    """Expand orbital selectors and collect projected DOSCAR spectra per selected site."""
    available = dos_summary.get("orbitals")
    if dos_summary.get("projection_available") is not True or type(available) is not list or not available:
        _invalid("DOSCAR has no usable site-projected spectra.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
    if requested_orbitals is None:
        requested = list(available)
    else:
        if type(requested_orbitals) is not list or not 1 <= len(requested_orbitals) <= 16 or any(
            type(item) is not str or canonical_orbital(item) not in ORBITALS for item in requested_orbitals
        ):
            _invalid("orbitals must contain 1 to 16 supported selectors.")
        requested = [canonical_orbital(item) for item in requested_orbitals]
    try:
        expanded, missing = expand_orbitals(requested, available)
    except ValueError:
        _invalid("The orbital selectors are duplicated, overlap, or are unsupported.")
    if not expanded and not missing:
        _invalid("No requested orbital is available.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
    spectra: dict[int, dict[str, dict[str, dict[int, float]]]] = {}
    n_energy = dos_summary.get("nedos")
    canonical_available = [canonical_orbital(item) for item in available]
    available_set = frozenset(canonical_available)
    for site in selected_sites:
        site_index = site["site_index"]
        rows, page = service._all_pages(
            "vasp.read_doscar",
            {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "site", "site_index": site_index},
        )
        if page.get("total_rows") != n_energy * len(available) * len(dos_summary.get("spin_channels", [])):
            _invalid("DOSCAR projected dimensions are inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        site_spectra: dict[str, dict[str, dict[int, float]]] = {}
        for row in rows:
            orbital = canonical_orbital(row.get("orbital", ""))
            spin = row.get("spin")
            energy_index = row.get("energy_index")
            density = row.get("pdos_states_per_eV")
            if orbital not in available_set or spin not in {"sum", "up", "down"} or type(energy_index) is not int or not finite_number(density):
                _invalid("DOSCAR projected records are malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            site_spectra.setdefault(orbital, {}).setdefault(spin, {})[energy_index] = float(density)
        spectra[site_index] = site_spectra
    return spectra, canonical_available, expanded, {
        "requested_orbitals": requested, "missing_orbitals": missing,
    }


def compute_dos(service: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Compute reference-shifted TDOS or site/orbital-grouped PDOS rows."""
    workspace_id = params["workspace_id"]
    calculation_path = params.get("calculation_path", ".")
    kind = params.get("kind", "dos")
    if kind not in {"dos", "pdos"}:
        _invalid("kind must be dos or pdos.")
    mode = params.get("energy_reference", "calculation_fermi")
    scf_path = params.get("scf_path")
    if (mode == "scf_fermi") != (scf_path is not None):
        _invalid("scf_path must be supplied if and only if energy_reference=scf_fermi.")
    context = service._context(workspace_id, calculation_path)
    dos_summary = service._dos_summary(workspace_id, calculation_path)
    zero, own_fermi, reference, _scf_context, ref_reason = resolve_energy_reference(
        service, workspace_id, calculation_path, mode, scf_path, context, dos_summary,
    )
    low, high = energy_window(params)
    spin_selector = params.get("spin", "channels")
    ispin = dos_summary.get("ispin")
    output_spins = choose_spins(ispin, spin_selector)
    warnings: list[str] = []
    if ref_reason:
        warnings.append("The requested energy reference is unavailable or uncertain; shifted energies are null.")

    if kind == "dos":
        forbidden = any(params.get(name) is not None for name in ("elements", "atom_indices", "orbitals"))
        if forbidden or params.get("group_by", "selection") != "selection":
            _invalid("PDOS selectors are valid only when kind=pdos.")
        raw_rows, energies = load_total_dos_energy_grid(service, workspace_id, calculation_path, dos_summary)
        if spin_selector == "sum" and ispin == 2:
            by_index: dict[int, list[dict[str, Any]]] = {}
            for row in raw_rows:
                by_index.setdefault(row["energy_index"], []).append(row)
            chosen = []
            for index, pair in sorted(by_index.items()):
                if {item["spin"] for item in pair} != set(SPINS):
                    _invalid("DOSCAR spin rows are incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                chosen.append({
                    "energy_index": index, "energy_raw_eV": energies[index], "spin": "sum",
                    "dos_states_per_eV": math.fsum(item["dos_states_per_eV"] for item in pair),
                    "integrated_states": math.fsum(item["integrated_states"] for item in pair),
                })
        else:
            chosen = [row for row in raw_rows if row["spin"] in output_spins]
        shift_rows(chosen, zero)
        if low is not None:
            if zero is None:
                _invalid("An energy window requires a resolved energy reference.", code=ErrorCode.CALCULATION_INVALID, reason="missing_reference")
            chosen = [row for row in chosen if low <= row["energy_eV"] <= high]
        if not chosen:
            _invalid("The requested DOS selection contains no sampled rows.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        groups: list[dict[str, Any]] = []
        units = {"energy_raw_eV": "eV", "energy_eV": "eV", "dos_states_per_eV": "states/eV", "integrated_states": "states"}
        analysis_selection = {"kind": "dos", "workspace_id": workspace_id,
                              "calculation_path": calculation_path, "energy_reference": mode,
                              "scf_path": scf_path, "spin": spin_selector, "e_min": low, "e_max": high}
        rows = [{key: row[key] for key in ("energy_index", "energy_raw_eV", "energy_eV", "spin", "dos_states_per_eV", "integrated_states")} for row in chosen]
        coverage = coverage_energy(rows)
        kind_name = "dos"
    else:
        if params.get("group_by", "selection") not in {"selection", "element", "atom", "orbital"}:
            _invalid("group_by is invalid for PDOS.")
        sites = service._sites(workspace_id, calculation_path)
        selected_sites, selected_elements, selected_indices = site_selection(
            sites, params.get("elements"), params.get("atom_indices"),
        )
        spectra, available, expanded, orbital_meta = load_projected_spectra(
            service, workspace_id, calculation_path, sites, selected_sites, dos_summary, params.get("orbitals"),
        )
        if params.get("orbitals") is None:
            expanded = available
        group_by = params.get("group_by", "selection")
        if group_by == "orbital" and not expanded:
            _invalid("No requested orbital is available for orbital grouping.",
                     code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        groups = groups_for_selection(group_by, selected_sites, expanded)
        for group in groups:
            group["missing_orbitals"] = orbital_meta["missing_orbitals"]
        if spin_selector == "sum" and ispin == 2:
            source_spins = list(SPINS)
            output_spins = ["sum"]
        else:
            source_spins = output_spins
        _total_rows, pdos_energy = load_total_dos_energy_grid(service, workspace_id, calculation_path, dos_summary)
        if low is not None:
            if zero is None:
                _invalid("An energy window requires a resolved energy reference.", code=ErrorCode.CALCULATION_INVALID, reason="missing_reference")
            selected_energy_indices = [idx for idx, energy in pdos_energy.items() if low <= energy - zero <= high]
        else:
            selected_energy_indices = list(sorted(pdos_energy))
        rows = []
        for energy_index in selected_energy_indices:
            raw_energy = pdos_energy[energy_index]
            for group in groups:
                for spin in output_spins:
                    required_spins = source_spins if spin == "sum" else [spin]
                    missing = bool(group["missing_orbitals"])
                    terms: list[float] = []
                    for site_index in group["atom_indices"]:
                        site_spectra = spectra.get(site_index, {})
                        for orbital in group["orbitals"]:
                            for required_spin in required_spins:
                                sample = site_spectra.get(orbital, {}).get(required_spin, {}).get(energy_index)
                                if sample is None:
                                    missing = True
                                else:
                                    terms.append(sample)
                    density = None if missing else math.fsum(terms)
                    rows.append({"energy_index": energy_index, "energy_raw_eV": raw_energy,
                                 "energy_eV": None if zero is None else raw_energy - zero,
                                 "group_id": group["group_id"], "spin": spin,
                                 "pdos_states_per_eV": density})
        if not rows:
            _invalid("The requested PDOS selection contains no sampled rows.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        if any(row["pdos_states_per_eV"] is None for row in rows):
            warnings.append("Some selected PDOS groups lack requested orbital components; their values are null.")
        if zero is None:
            warnings.append("The requested energy reference is unavailable or uncertain; shifted energies are null.")
        units = {"energy_raw_eV": "eV", "energy_eV": "eV", "pdos_states_per_eV": "states/eV per selected site set"}
        analysis_selection = {"kind": "pdos", "workspace_id": workspace_id,
                              "calculation_path": calculation_path, "energy_reference": mode,
                              "scf_path": scf_path, "spin": spin_selector, "group_by": group_by,
                              "elements": selected_elements, "atom_indices": selected_indices,
                              "orbitals": orbital_meta["requested_orbitals"], "e_min": low, "e_max": high}
        coverage = coverage_energy(rows, groups=[item["group_id"] for item in groups])
        kind_name = "pdos"

    status = "partial" if warnings else "ok"
    if zero is None:
        status = "unknown"
    analysis = service._analysis_metadata(
        kind_name, reference, analysis_selection, groups, [], rows, coverage,
        "doscar_sum_v1", status, warnings, units,
    )
    return {"status": status, "rows": rows, "units": units, "warnings": warnings,
            "source_files": list(service.sources), "analysis": analysis, "kind": kind_name,
            "fermi_energy_eV": own_fermi}


def compute_d_band_center(service: Any, params: dict[str, Any]) -> dict[str, Any]:
    """Compute piecewise-linear M0, M1, and d-band center over [e_min, e_max]."""
    if params.get("e_min") is None or params.get("e_max") is None:
        _invalid("e_min and e_max are required for d-band-center analysis.")
    e_min, e_max = params["e_min"], params["e_max"]
    if not finite_number(e_min) or not finite_number(e_max) or e_min >= e_max:
        _invalid("The d-band integration window must be finite and e_min < e_max.")
    workspace_id = params["workspace_id"]
    calculation_path = params.get("calculation_path", ".")
    context = service._context(workspace_id, calculation_path)
    dos_summary = service._dos_summary(workspace_id, calculation_path)
    mode = params.get("energy_reference", "calculation_fermi")
    scf_path = params.get("scf_path")
    if (mode == "scf_fermi") != (scf_path is not None):
        _invalid("scf_path must be supplied if and only if energy_reference=scf_fermi.")
    zero, _own_fermi, reference, _scf_context, ref_reason = resolve_energy_reference(
        service, workspace_id, calculation_path, mode, scf_path, context, dos_summary,
    )
    gate_reason = analysis_gate_reason(context)
    if gate_reason:
        return service._empty_unknown(
            "d_band_center_summary", params, reference, gate_reason,
        )
    if zero is None:
        return service._empty_unknown("d_band_center_summary", params, reference, ref_reason or "missing_reference")
    grid_min = dos_summary.get("emin_eV") - zero
    grid_max = dos_summary.get("emax_eV") - zero
    if e_min < grid_min or e_max > grid_max:
        _invalid("The d-band integration window must lie inside the sampled DOS energy range.")
    if params.get("group_by", "selection") not in {"selection", "element", "atom"}:
        _invalid("d-band group_by must be selection, element, or atom.")
    sites = service._sites(workspace_id, calculation_path)
    selected_sites, selected_elements, selected_indices = site_selection(
        sites, params.get("elements"), params.get("atom_indices"),
    )
    available = dos_summary.get("orbitals") if type(dos_summary.get("orbitals")) is list else []
    d_orbitals, missing = expand_orbitals(["d"], available)
    if d_orbitals and dos_summary.get("projection_available") is True:
        spectra, available, _expanded, _orbital_meta = load_projected_spectra(
            service, workspace_id, calculation_path, sites, selected_sites, dos_summary, ["d"],
        )
    else:
        spectra = {}
        d_orbitals = []
        missing = ["d"]
    spin_selector = params.get("spin", "channels")
    output_spins = choose_spins(dos_summary.get("ispin"), spin_selector)
    source_spins = list(SPINS) if spin_selector == "sum" and dos_summary.get("ispin") == 2 else output_spins
    groups = groups_for_selection(params.get("group_by", "selection"), selected_sites, d_orbitals)
    for group in groups:
        group["missing_orbitals"] = missing
    _total_rows, raw_energy = load_total_dos_energy_grid(service, workspace_id, calculation_path, dos_summary)
    x_grid = {index: energy - zero for index, energy in raw_energy.items()}
    sorted_indices = sorted(raw_energy)
    sorted_x_grid = [x_grid[index] for index in sorted_indices]
    rows: list[dict[str, Any]] = []
    reasons: list[str] = []
    for group in groups:
        for spin in output_spins:
            if missing:
                m0 = m1 = None
                center = None
                sample_count = interval_count = 0
                reason = "missing_d_orbitals"
            else:
                wanted_spins = source_spins if spin == "sum" else [spin]
                grid_density: list[float] = []
                missing_point = False
                for index in sorted_indices:
                    values: list[float] = []
                    for site_index in group["atom_indices"]:
                        site_data = spectra.get(site_index, {})
                        for orbital in d_orbitals:
                            for source_spin in wanted_spins:
                                value = site_data.get(orbital, {}).get(source_spin, {}).get(index)
                                if value is None:
                                    missing_point = True
                                else:
                                    values.append(value)
                    grid_density.append(math.fsum(values))
                if missing_point:
                    m0 = m1 = center = None
                    sample_count = interval_count = 0
                    reason = "missing_d_orbitals"
                else:
                    try:
                        m0, m1, sample_count, interval_count, reason = piecewise_linear_moments(
                            sorted_x_grid, grid_density, float(e_min), float(e_max),
                        )
                    except ValueError:
                        _invalid("The d-band spectrum cannot be integrated on the requested window.",
                                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    if reason == "negative_density":
                        m0 = m1 = None
                    center = None if reason is not None else m1 / m0
            if reason is not None:
                reasons.append(reason)
            rows.append({
                "group_id": group["group_id"], "spin": spin,
                "e_min_eV": float(e_min), "e_max_eV": float(e_max),
                "integral_states": m0, "moment_eV_states": m1,
                "center_eV": center, "reason": reason,
                "sample_count": sample_count, "interval_count": interval_count,
            })
    if len(rows) > 128:
        _invalid("d-band groups exceed 64 groups × 2 spin channels.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
    if rows and all(row["center_eV"] is None for row in rows):
        state = "unknown"
    elif any(row["center_eV"] is None for row in rows):
        state = "partial"
    else:
        state = "ok"
    analysis_selection = {"kind": "d_band_center_summary", "workspace_id": workspace_id,
                          "calculation_path": calculation_path, "e_min": float(e_min), "e_max": float(e_max),
                          "energy_reference": mode, "scf_path": scf_path, "spin": spin_selector,
                          "group_by": params.get("group_by", "selection"), "elements": selected_elements,
                          "atom_indices": selected_indices, "orbitals": ["d"]}
    coverage = {"row_count": len(rows), "group_ids": [item["group_id"] for item in groups],
                "spin_channels": list(dict.fromkeys(row["spin"] for row in rows))}
    warnings = sorted(set(reasons))
    analysis = service._analysis_metadata("d_band_center_summary", reference, analysis_selection, groups, [], rows,
                                          coverage, "piecewise_linear_moments_v1", state, warnings)
    units = {"e_min_eV": "eV", "e_max_eV": "eV", "integral_states": "states",
             "moment_eV_states": "eV·states", "center_eV": "eV"}
    return {"status": state, "rows": rows, "units": units, "warnings": warnings,
            "source_files": list(service.sources), "analysis": analysis, "kind": "d_band_center_summary"}
