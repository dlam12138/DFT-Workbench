"""Cross-plugin geometry verification over public vasp.read_structure pages."""

from __future__ import annotations

import math
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import Status
from ...core.pagination import collect_pages

_READ_STRUCTURE = "vasp.read_structure"
_UNAVAILABLE_REASONS = frozenset({"source_missing"})


def read_structure_geometry(
    context: PluginContext,
    workspace_id: str,
    calculation_path: str,
    *,
    source: str = "POSCAR",
) -> dict[str, Any] | None:
    """Return ordered lattice/species/fractional coordinates or None if source is absent."""
    try:
        rows, first = collect_pages(
            context,
            _READ_STRUCTURE,
            {"workspace_id": workspace_id, "calculation_path": calculation_path, "source": source},
            limit=256,
            allowed_statuses=(Status.OK, Status.PARTIAL),
            allow_warnings=True,
            max_rows=4096,
            require_non_empty=True,
        )
    except WorkbenchError as exc:
        if exc.code in {ErrorCode.FILE_UNREADABLE, ErrorCode.PATH_NOT_FOUND}:
            return None
        if exc.code == ErrorCode.CALCULATION_INVALID and exc.details.get("reason") in _UNAVAILABLE_REASONS:
            return None
        raise
    header = first.header
    lattice = header.get("lattice_A")
    if not isinstance(lattice, list) or len(lattice) != 3:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Structure page is missing a valid lattice.")
    species = [row["element"] for row in rows]
    frac = [row["fractional"] for row in rows]
    return {
        "lattice": lattice,
        "species": species,
        "fractional_coordinates": frac,
        "source_files": header.get("source_files") or [],
    }


def geometries_match(
    left: dict[str, Any],
    right: dict[str, Any],
    *,
    lattice_tol: float = 1e-4,
    frac_tol: float = 1e-4,
) -> bool:
    """Compare ordered species, lattice matrix, and periodic displacements relative to site 0."""
    if left["species"] != right["species"]:
        return False
    lat_a, lat_b = left["lattice"], right["lattice"]
    if len(lat_a) != 3 or len(lat_b) != 3:
        return False
    for row_a, row_b in zip(lat_a, lat_b, strict=True):
        if len(row_a) != 3 or len(row_b) != 3:
            return False
        if any(not math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=lattice_tol) for a, b in zip(row_a, row_b, strict=True)):
            return False
    coords_a, coords_b = left["fractional_coordinates"], right["fractional_coordinates"]
    if len(coords_a) != len(coords_b) or not coords_a:
        return False
    origin_a, origin_b = coords_a[0], coords_b[0]
    for site_a, site_b in zip(coords_a, coords_b, strict=True):
        for axis in range(3):
            diff = (float(site_a[axis]) - float(origin_a[axis])) - (float(site_b[axis]) - float(origin_b[axis]))
            wrapped = ((diff + 0.5) % 1.0) - 0.5
            if abs(wrapped) > frac_tol:
                return False
    return True
