"""Match existing ACF.dat columns to an explicit ordered VASP structure."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from decimal import Decimal, localcontext
from itertools import product
from typing import Any

from ...core.context import PluginContext
from ...core.errors import WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import iter_pages, paged_result
from ...core.security import safe_relative_path
from .geometry import Vector, geometry_error, subtract, vector
from .source import Geometry, read

COMMAND = "structure_analysis.bader_sites"
_READER = "vasp.read_bader"
_BOHR_A = 0.529177210544  # CODATA 2022
_POSITION_TOLERANCE_A = 1e-3
_VOLUME_RTOL = 1e-4
_SHA = re.compile("[0-9a-f]{64}")


def _bad() -> WorkbenchError:
    return geometry_error("bader_page_invalid", "Inconsistent or incomplete ACF.dat pages.")


def _number(value: object) -> bool:
    return type(value) in (float, int) and -1e18 <= value <= 1e18


def _header(data: dict) -> dict:
    total = data.get("total_rows")
    files = data.get("source_files")
    if (
        data.get("layout_version") != "bader-acf-1" or type(total) is not int or not 1 <= total <= 4096
        or type(data.get("atom_count")) is not int or data["atom_count"] != total
        or not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
        or not isinstance(data.get("dataset_id"), str) or not _SHA.fullmatch(data["dataset_id"])
        or data.get("charge_balance") not in ("within_rounding", "insufficient_precision", "missing_vacuum", "mismatch")
        or any(not _number(data.get(k)) for k in ("atomic_charge_sum", "atomic_volume_sum", "reported_total"))
    ):
        raise _bad()
    src = files[0]
    path, size, digest = src.get("relative_path"), src.get("size_bytes"), src.get("sha256")
    if (src.get("role") != "ACF.dat" or not isinstance(path, str) or len(path) > 1024
            or safe_relative_path(path).name.casefold() != "acf.dat"
            or type(size) is not int or not 0 < size <= 4 * 1024 * 1024
            or not isinstance(digest, str) or not _SHA.fullmatch(digest)):
        raise _bad()
    return {"role": "ACF.dat", "relative_path": path, "size_bytes": size, "sha256": digest}


_HALF_DIGITS = frozenset(float(f"5e-{i}") for i in range(1, 14))


def _rounding(value: object) -> Decimal:
    if not _number(value) or value not in _HALF_DIGITS:
        raise _bad()
    return Decimal(str(value))


def _check_totals(header: dict, atoms: list[dict]) -> None:
    # The public reader guarantees round-trippable fixed point values, at most
    # 12 digits on either side of the decimal. Reassemble across all pages.
    def total(field: str) -> Decimal:
        return sum((Decimal(str(row[field])) for row in atoms), start=Decimal(0))

    charge, volume = total("charge"), total("atomic_volume")
    if float(charge) != header["atomic_charge_sum"] or float(volume) != header["atomic_volume_sum"]:
        raise _bad()
    reported_bound = _rounding(header.get("reported_total_rounding_bound"))
    charge_bound = sum(_rounding(r.get("charge_rounding_bound")) for r in atoms)
    volume_bound = sum(_rounding(r.get("volume_rounding_bound")) for r in atoms)
    keys = ("vacuum_charge", "vacuum_volume", "charge_residual", "charge_rounding_bound",
            "volume_with_vacuum", "volume_rounding_bound", "vacuum_charge_rounding_bound",
            "vacuum_volume_rounding_bound")
    if header["charge_balance"] == "missing_vacuum":
        if any(k not in header or header[k] is not None for k in keys):
            raise _bad()
        return
    if any(not _number(header.get(k)) for k in keys):
        raise _bad()
    bound = charge_bound + _rounding(header["vacuum_charge_rounding_bound"]) + reported_bound
    residual = charge + Decimal(str(header["vacuum_charge"])) - Decimal(str(header["reported_total"]))
    combined = volume + Decimal(str(header["vacuum_volume"]))
    if (
        header["vacuum_volume"] < 0 or float(combined) != header["volume_with_vacuum"]
        or float(volume_bound + _rounding(header["vacuum_volume_rounding_bound"])) != header["volume_rounding_bound"]
        or float(bound) != header["charge_rounding_bound"] or float(residual) != header["charge_residual"]
        or (header["charge_balance"] == "within_rounding" and (bound > Decimal("0.05") or abs(residual) > bound))
    ):
        raise _bad()


def _basins(context: PluginContext, params: dict) -> tuple[dict, dict, list[dict]]:
    args = {k: params[k] for k in ("workspace_id", "calculation_path")}
    header: dict | None = None
    src: dict | None = None
    atoms: list[dict] = []
    for chunk in iter_pages(
        context,
        _READER,
        args,
        limit=256,
        allowed_statuses=(Status.PARTIAL,),
        allow_warnings=True,
        max_rows=4096,
        max_pages=64,
        require_non_empty=True,
        page_error=lambda _reason: _bad(),
        changed_error=_bad,
    ):
        if header is None:
            header = chunk.header
            src = _header(header)
        for row in chunk.rows:
            if (not isinstance(row, dict) or type(row.get("site_index")) is not int
                    or row["site_index"] != len(atoms) + 1 or not _number(row.get("charge"))
                    or any(not _number(row.get(k)) or row[k] < 0 for k in ("minimum_distance", "atomic_volume"))
                    or not _number(row.get("coordinate_rounding_bound"))
                    or row["coordinate_rounding_bound"] not in _HALF_DIGITS):
                raise _bad()
            vector(row.get("position"))
            atoms.append(row)
    if header is None or src is None or len(atoms) != header["total_rows"]:
        raise _bad()
    with localcontext() as ctx:
        ctx.prec = 40
        _check_totals(header, atoms)
    return header, src, atoms


def _ambiguous_positions(structure: Geometry, points: list[Vector]) -> bool:
    # In direct coordinates the tolerance ball fits in a box with half-width
    # radius * |dual_i|. Index boxes first, then check the Cartesian distance
    # for other sites in adjacent boxes, including across periodic boundaries.
    cell = structure.cell
    widths = [_POSITION_TOLERANCE_A * norm + 1e-9 for norm in cell.dual_norms]
    scales = [max(1, math.floor(1 / width)) if periodic else 1 / width
              for width, periodic in zip(widths, cell.periodic, strict=True)]

    def box(position: Vector) -> tuple[int, ...]:
        return tuple(math.floor(x * n) for x, n in zip(position, scales, strict=True))

    def wrap(i: int, axis: int) -> int:
        return i % int(scales[axis]) if cell.periodic[axis] else i

    bins = defaultdict(list)
    for site in structure.sites:
        bins[tuple(wrap(i, axis) for axis, i in enumerate(box(site.position)))].append(site)

    remaining = 1_000_000
    for index, point in enumerate(points, 1):
        nearby = [{wrap(i + j, axis) for j in (-1, 0, 1)} for axis, i in enumerate(box(point))]
        for key in product(*nearby):
            for site in bins.get(key, ()):
                if site.index == index:
                    continue
                remaining -= 1
                if remaining < 0:
                    raise geometry_error("image_limit", "Too many candidate site matches. Check the cell.")
                if next(cell.within(subtract(point, site.position), _POSITION_TOLERANCE_A), None) is not None:
                    return True
    return False


def bader_sites(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    header, src, atoms = _basins(context, params)
    structure = read(context, params, params["source"])
    cache = context.temporary_storage
    selection = (
        header["dataset_id"],
        structure.dataset_id,
        params["source"],
        params["length_unit"],
        params["density_kind"],
        params["periodic_axes"],
    )
    cached = cache.get("bader_sites")
    if cached and cached["selection"] == selection:
        return paged_result(
            COMMAND,
            params,
            cached["data"],
            cached["rows"],
            status=cached["status"],
            warnings=cached["warnings"],
        )
    folder = safe_relative_path(params["calculation_path"], allow_root=True)
    if any(safe_relative_path(item["relative_path"]).parent != folder for item in (src, structure.source)):
        raise _bad()
    cell = structure.cell
    factor = _BOHR_A if params["length_unit"] == "bohr" else 1.0
    reasons = []
    if header["charge_balance"] != "within_rounding":
        reasons.append("unverified_integral_balance")
    if params["density_kind"] == "electron_density" and (
        any(row["charge"] < 0 for row in atoms)
        or header["reported_total"] <= 0 or (header["vacuum_charge"] is not None and header["vacuum_charge"] < 0)
    ):
        reasons.append("electron_density_sign")
    if any(row["atomic_volume"] <= 0 for row in atoms):
        reasons.append("nonpositive_basin_volume")
    if max(row["coordinate_rounding_bound"] for row in atoms) * math.sqrt(3) * factor > _POSITION_TOLERANCE_A:
        reasons.append("insufficient_coordinate_precision")
    volume = difference = None
    if header["volume_with_vacuum"] is not None:
        volume = header["volume_with_vacuum"] * factor**3
        difference = volume - cell.volume
        if header["volume_rounding_bound"] * factor**3 > cell.volume * _VOLUME_RTOL:
            reasons.append("insufficient_volume_precision")
        if abs(difference) > cell.volume * _VOLUME_RTOL:
            reasons.append("volume_mismatch")
    rows = []
    by_element = defaultdict(list)
    maximum = None
    if len(atoms) != len(structure.sites):
        reasons.append("site_count_mismatch")
    else:
        points = []
        distances = []
        ambiguous = False
        for site, atom in zip(structure.sites, atoms, strict=True):
            point = vector([x * factor for x in atom["position"]])
            direct = cell.fractional(point)
            points.append(direct)
            closest, count = cell.closest(subtract(direct, site.position))
            distances.append(closest.distance)
            ambiguous |= count != 1
            by_element[site.element].append(atom["charge"])
            rows.append({
                "site_index": site.index,
                "element": site.element,
                "position_error_A": closest.distance,
                "image": closest.shift,
                "integral": atom["charge"],
                "atomic_volume_A3": atom["atomic_volume"] * factor**3,
                "minimum_distance_A": atom["minimum_distance"] * factor,
                "charge_transfer_e": None,
            })
        maximum = max(distances)
        if ambiguous or maximum > _POSITION_TOLERANCE_A:
            reasons.append("positions_mismatch")
        elif _ambiguous_positions(structure, points):
            reasons.append("ambiguous_site_match")
    data = {
        "layout_version": "bader-sites-1",
        "source_files": [src, structure.source],
        "source_dataset_ids": [header["dataset_id"], structure.dataset_id],
        "mapping": "file_order",
        "periodic_axes": params["periodic_axes"],
        "structure_source": params["source"],
        "declared_length_unit": params["length_unit"],
        "declared_density_kind": params["density_kind"],
        "basin_count": len(atoms),
        "atom_count": len(structure.sites),
        "position_tolerance_A": _POSITION_TOLERANCE_A,
        "maximum_position_error_A": maximum,
        "cell_volume_A3": cell.volume,
        "volume_with_vacuum_A3": volume,
        "volume_residual_A3": difference,
        "volume_relative_tolerance": _VOLUME_RTOL,
        "charge_balance": header["charge_balance"],
        "charge_residual": header["charge_residual"],
        "reported_total": header["reported_total"],
        "vacuum_charge": header["vacuum_charge"],
        "element_integrals": None if reasons else [
            {"element": element, "site_count": len(values), "integral": math.fsum(values)}
            for element, values in sorted(by_element.items())
        ],
        "blocking_reasons": reasons,
        "density_source_verified": False,
        "charge_transfer_e": None,
    }
    warnings = [
        "A geometry match cannot verify density origin, core treatment, grid convergence or valence. "
        "Integrals use the declared density kind and length unit. No net charges are inferred.",
    ]
    if reasons:
        warnings.append("Site assignments withheld. Inspect blocking_reasons and the unassigned ACF.dat table.")
    final_rows = [] if reasons else rows
    final_status = Status.UNKNOWN if reasons else Status.PARTIAL
    cache["bader_sites"] = {"selection": selection, "data": data, "rows": final_rows, "status": final_status, "warnings": warnings}
    return paged_result(
        COMMAND, params, data, final_rows,
        status=final_status, warnings=warnings,
    )
