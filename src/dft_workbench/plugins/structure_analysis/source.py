"""Assemble at most one bounded structure from identity-checked public VASP pages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import Status
from ...core.pagination import iter_pages
from ...core.security import safe_relative_path
from .geometry import Cell, Vector, geometry_error, vector

_READER = "vasp.read_structure"
_SHA = re.compile("[0-9a-f]{64}")


@dataclass(frozen=True)
class Site:
    index: int
    element: str
    position: Vector
    movable: tuple[bool, bool, bool] | None


@dataclass(frozen=True)
class Geometry:
    cell: Cell
    sites: list[Site]
    source: dict[str, Any]
    dataset_id: str

    def site(self, index: int) -> Site:
        if index > len(self.sites):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Site index exceeds the structure's atom count.")
        return self.sites[index - 1]


def _bad_page() -> WorkbenchError:
    return geometry_error("structure_page_invalid", "Inconsistent or incomplete structure pages.")


def _site(row: Any, index: int, selective: bool) -> Site:
    if not isinstance(row, dict) or type(row.get("site_index")) is not int or row["site_index"] != index:
        raise _bad_page()
    element, flags = row.get("element"), row.get("movable")
    if not isinstance(element, str) or not re.fullmatch("[A-Z][a-z]?", element):
        raise _bad_page()
    if selective:
        if not isinstance(flags, list) or len(flags) != 3 or not all(type(flag) is bool for flag in flags):
            raise _bad_page()
    elif flags is not None:
        raise _bad_page()
    return Site(index, element, vector(row.get("fractional")), tuple(flags) if selective else None)


def read(context: PluginContext, params: dict[str, Any], source: str) -> Geometry:
    args = {
        "workspace_id": params["workspace_id"],
        "calculation_path": params["calculation_path"],
        "source": source,
    }
    sites: list[Site] = []
    cell: Cell | None = None
    file: dict[str, Any] | None = None
    selective = False
    identity = ""
    total = 0
    for chunk in iter_pages(
        context,
        _READER,
        args,
        limit=256,
        allowed_statuses=(Status.OK,),
        allow_warnings=False,
        max_rows=4096,
        max_pages=64,
        require_non_empty=True,
        page_error=lambda _reason: _bad_page(),
        changed_error=_bad_page,
    ):
        data = chunk.data
        if cell is None:
            total = chunk.total_rows
            identity = chunk.dataset_id
            selective = data.get("selective_dynamics")
            files = data.get("source_files")
            if (
                data.get("layout_version") != "structure-1" or data.get("constraint_basis") != "direct"
                or type(selective) is not bool or not 1 <= total <= 4096
                or type(data.get("atom_count")) is not int or data["atom_count"] != total
                or not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
            ):
                raise _bad_page()
            raw = files[0]
            path, size, digest = raw.get("relative_path"), raw.get("size_bytes"), raw.get("sha256")
            if (
                raw.get("role") != source or not isinstance(path, str) or len(path) > 1024
                or safe_relative_path(path).name.casefold() != source.casefold()
                or type(size) is not int or not 0 < size <= 2 * 1024 * 1024
                or not isinstance(digest, str) or not _SHA.fullmatch(digest)
            ):
                raise _bad_page()
            file = {"role": source, "relative_path": path, "size_bytes": size, "sha256": digest}
            cell = Cell(data.get("lattice_A"), params["periodic_axes"])
        for row in chunk.rows:
            sites.append(_site(row, len(sites) + 1, selective))
    if cell is None or file is None or len(sites) != total:
        raise _bad_page()
    return Geometry(cell, sites, file, identity)
