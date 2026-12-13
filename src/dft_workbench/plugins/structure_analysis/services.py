"""Periodic distances, radial environments and affine-corrected relaxation changes."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .geometry import ZERO, Image, geometry_error, subtract
from .site_order import check_site_order
from .source import Geometry, read

_DISTANCE = "structure_analysis.distance"
_NEIGHBORS = "structure_analysis.neighbors"
_RELAXATION = "structure_analysis.relaxation"
_MAX_NEIGHBORS = 16_384


def _metadata(params: dict[str, Any], *geometries: Geometry) -> dict[str, Any]:
    return {
        "layout_version": "geometry-1",
        "source_files": [geometry.source for geometry in geometries],
        "source_dataset_ids": [geometry.dataset_id for geometry in geometries],
        "atom_count": len(geometries[0].sites),
        "periodic_axes": params["periodic_axes"],
        "lattice_A": geometries[-1].cell.lattice,
        "source_type": "computed",
    }


def _separation(item: Image) -> dict[str, Any]:
    return {
        "image": item.shift,
        "delta_fractional": item.fractional,
        "vector_A": item.cartesian,
        "distance_A": item.distance,
    }


def distance(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    geometry = read(context, params, params["source"])
    a, b = geometry.site(params["site_a"]), geometry.site(params["site_b"])
    delta = subtract(b.position, a.position)
    if "image" in params:
        shift = tuple(params["image"])
        if any(n and not p for n, p in zip(shift, geometry.cell.periodic, strict=True)):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Nonperiodic image components must be zero.")
        item, ties = geometry.cell.image(delta, shift), None
    else:
        item, ties = geometry.cell.closest(delta)
    if a.index == b.index and item.shift == ZERO:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "For a site's own periodic copy specify a nonzero image.")
    data = {
        **_metadata(params, geometry),
        "site_a": a.index, "element_a": a.element,
        "site_b": b.index, "element_b": b.element,
        "selection": "explicit_image" if ties is None else "minimum_image",
        "nearest_image_count": ties,
        **_separation(item),
    }
    warnings = ["Distinct sites coincide within 1e-12 angstrom. Check the structure."] if item.distance <= 1e-12 else []
    return ResultEnvelope(command=_DISTANCE, status=Status.PARTIAL if warnings else Status.OK, data=data, warnings=warnings)


def neighbors(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    geometry = read(context, params, params["source"])
    cache = context.temporary_storage
    selection = (geometry.dataset_id, params["source"], params["site_index"], params["cutoff_a"], params["periodic_axes"])
    cached = cache.get("neighbors")
    if cached and cached["selection"] == selection:
        return paged_result(
            _NEIGHBORS,
            params,
            cached["metadata"],
            cached["rows"],
            status=Status.PARTIAL if cached["warnings"] else Status.OK,
            warnings=cached["warnings"],
        )
    center = geometry.site(params["site_index"])
    cutoff = params["cutoff_a"]
    rows = []
    for site in geometry.sites:
        delta = subtract(site.position, center.position)
        for item in geometry.cell.within(delta, cutoff):
            if site.index == center.index and item.shift == ZERO:
                continue
            if len(rows) >= _MAX_NEIGHBORS:
                raise geometry_error("neighbor_limit", "Too many neighbors. Reduce cutoff_a.")
            rows.append({"site_index": site.index, "element": site.element, **_separation(item)})
    rows.sort(key=lambda row: (row["distance_A"], row["site_index"], row["image"]))
    metadata = {
        **_metadata(params, geometry),
        "center_index": center.index,
        "center_element": center.element,
        "cutoff_A": cutoff,
        "coordination_number": len(rows),
        "counts_by_element": dict(Counter(row["element"] for row in rows)),
        "nearest_distance_A": rows[0]["distance_A"] if rows else None,
        "definition": "all_images_within_cutoff",
    }
    warnings = []
    if rows and rows[0]["distance_A"] <= 1e-12:
        warnings.append("Distinct sites coincide within 1e-12 angstrom. Check the structure.")
    cache["neighbors"] = {"selection": selection, "metadata": metadata, "rows": rows, "warnings": warnings}
    return paged_result(
        _NEIGHBORS, params, metadata, rows, status=Status.PARTIAL if warnings else Status.OK, warnings=warnings,
    )


def relaxation(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    initial = read(context, params, "POSCAR")
    final = read(context, params, "CONTCAR")
    if [site.element for site in initial.sites] != [site.element for site in final.sites]:
        raise geometry_error("site_order_mismatch", "Both structures require identical element order and site count.")

    cache = context.temporary_storage
    selection = (
        initial.dataset_id,
        final.dataset_id,
        params["periodic_axes"],
        params["constraint_tolerance"],
        bool(params["check_site_order"]),
    )
    cached = cache.get("relaxation")
    if cached and cached["selection"] == selection:
        page_params = params if params["check_site_order"] else {k: v for k, v in params.items() if k != "check_site_order"}
        return paged_result(
            _RELAXATION,
            page_params,
            cached["metadata"],
            cached["rows"],
            status=Status.PARTIAL if cached["warnings"] else Status.OK,
            warnings=cached["warnings"],
        )

    cell = final.cell
    tolerance = params["constraint_tolerance"]
    rows = []
    fixed = changed_masks = violations = ties = 0
    for start, end in zip(initial.sites, final.sites, strict=True):
        delta = subtract(end.position, start.position)
        item, count = cell.closest(delta)
        ties += int(count > 1)
        # A geometric minimum can shift by a whole lattice period even on a
        # stationary axis in a skew cell. Test each constrained axis separately.
        fixed_changes = {}
        for i, axis in enumerate("abc"):
            if start.movable is not None and not start.movable[i]:
                fixed_changes[axis] = delta[i] - round(delta[i]) if cell.periodic[i] else delta[i]
        failed = [axis for axis, value in fixed_changes.items() if abs(value) > tolerance]
        fixed += len(fixed_changes)
        violations += len(failed)
        changed_masks += int(start.movable != end.movable)
        rows.append({
            "site_index": start.index,
            "element": start.element,
            "image": item.shift,
            "displacement_A": item.cartesian,
            "displacement_norm_A": item.distance,
            "nearest_image_count": count,
            "initial_movable": start.movable,
            "final_movable": end.movable,
            "fixed_delta_fractional": fixed_changes,
            "violated_axes": failed,
        })

    worst = max(rows, key=lambda row: row["displacement_norm_A"])
    metadata = {
        **_metadata(params, initial, final),
        "mapping": "file_order",
        "reference": "initial_fractional_in_final_cell",
        "initial_lattice_A": initial.cell.lattice,
        "initial_volume_A3": initial.cell.volume,
        "final_volume_A3": cell.volume,
        "volume_change_fraction": cell.volume / initial.cell.volume - 1,
        "max_displacement_A": worst["displacement_norm_A"],
        "max_displacement_site": worst["site_index"],
        "rms_displacement_A": math.sqrt(math.fsum(row["displacement_norm_A"] ** 2 for row in rows) / len(rows)),
        "ambiguous_images": ties,
        "constraints": {
            "basis": "direct",
            "tolerance": tolerance,
            "fixed_components": fixed,
            "violated_components": violations,
            "changed_mask_sites": changed_masks,
            "outcome": "violated" if violations else "satisfied" if fixed else "not_applicable",
        },
    }
    warnings = []
    if violations:
        warnings.append("At least one initially fixed direct component exceeds the supplied tolerance.")
    if changed_masks:
        warnings.append("Selective dynamics declarations changed. The check uses POSCAR constraints.")
    if ties:
        warnings.append("Multiple nearest images exist for some sites. Displacement directions can be ambiguous.")
    if params["check_site_order"]:
        check = check_site_order(initial, final, rows)
        metadata["site_order_check"] = check
        if check["outcome"] == "ambiguous":
            warnings.append("Like-element assignments are ambiguous. Affected geometric site numbers are withheld.")
        elif check["outcome"] == "lower_rms":
            warnings.append("A different like-element assignment reduces RMS displacement. Verify site order or exchange.")
    else:
        # Preserve dataset IDs for existing file-order pages and scientific exports.
        params = {key: value for key, value in params.items() if key != "check_site_order"}
    cache["relaxation"] = {"selection": selection, "metadata": metadata, "rows": rows, "warnings": warnings}
    return paged_result(
        _RELAXATION, params, metadata, rows, status=Status.PARTIAL if warnings else Status.OK, warnings=warnings,
    )
