"""Stream complete saved frames from identity-checked public VASP pages."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.security import safe_relative_path
from .geometry import Cell, ImageBudget, Vector, geometry_error, vector

_READER = "vasp.read_xdatcar"
_MAX_SELECTED = 131_072
_SHA = re.compile("[0-9a-f]{64}")


def _bad() -> WorkbenchError:
    return geometry_error("trajectory_page_invalid", "XDATCAR pages are incomplete or inconsistent.")


@dataclass(frozen=True)
class Snapshot:
    frame_index: int
    configuration: int
    cell: Cell
    positions: list[Vector]


def _page(context: PluginContext, params: dict, offset: int, identity: str | None) -> tuple[dict, list]:
    args = {k: params[k] for k in (
        "workspace_id", "calculation_path", "start_frame", "end_frame", "site_indices"
    ) if k in params}
    if identity is not None:
        args["expected_id"] = identity
    response = context.call(_READER, **args, limit=256, offset=offset)
    if (not isinstance(response, ResultEnvelope) or response.command != _READER or response.errors
            or response.status not in (Status.OK, Status.PARTIAL) or not isinstance(response.data, dict)):
        raise _bad()
    data = response.data
    total, rows = data.get("total_rows"), data.get("rows")
    if (
        type(total) is not int or not 1 <= total <= 16_384
        or type(data.get("offset")) is not int or data["offset"] != offset
        or not isinstance(rows, list) or not 1 <= len(rows) <= 256
        or type(data.get("returned_rows")) is not int or data["returned_rows"] != len(rows)
        or offset + len(rows) > total or "next_offset" not in data
        or data["next_offset"] != (offset + len(rows) if offset + len(rows) < total else None)
    ):
        raise _bad()
    return {k: v for k, v in data.items() if k not in {"rows", "offset", "returned_rows", "next_offset"}}, rows


def _validate(header: dict, params: dict) -> tuple[list[int], dict]:
    if (
        header.get("layout_version") != "xdatcar-1"
        or not isinstance(header.get("dataset_id"), str) or not _SHA.fullmatch(header["dataset_id"])
        or type(header.get("variable_cell")) is not bool
        or any(type(header.get(k)) is not int for k in (
            "atom_count", "frame_count", "start_frame", "last_selected_frame", "selected_frame_count",
            "selected_site_count", "blocks_per_frame", "stride", "first_configuration", "last_configuration",
        ))
        or not 1 <= header["atom_count"] <= 4096 or not 1 <= header["frame_count"] <= 16_384
        or header["frame_count"] * header["atom_count"] > 512_000
        or not 1 <= header["first_configuration"] <= header["last_configuration"] <= 999_999_999_999
        or header["stride"] != 1 or header["start_frame"] != params["start_frame"]
        or header["last_selected_frame"] != params.get("end_frame", header["frame_count"])
        or not 1 <= header["start_frame"] <= header["last_selected_frame"] <= header["frame_count"]
        or header["selected_frame_count"] != header["last_selected_frame"] - header["start_frame"] + 1
    ):
        raise _bad()
    interval = header.get("configuration_interval")
    if interval is not None and (
        type(interval) is not int or interval <= 0 or header["frame_count"] < 2
        or header["last_configuration"] - header["first_configuration"] != (header["frame_count"] - 1) * interval
    ):
        raise _bad()
    indices = list(params.get("site_indices", range(1, header["atom_count"] + 1)))
    if (
        len(indices) != header["selected_site_count"] or len(indices) != len(set(indices))
        or max(indices) > header["atom_count"] or header["blocks_per_frame"] != (len(indices) + 127) // 128
        or header["total_rows"] != header["blocks_per_frame"] * header["selected_frame_count"]
    ):
        raise _bad()
    if header["selected_frame_count"] * len(indices) > _MAX_SELECTED:
        raise geometry_error("trajectory_limit", "Select a shorter frame range or fewer sites for geometry analysis.")
    files = header.get("source_files")
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict):
        raise _bad()
    src = files[0]
    path, size, digest = src.get("relative_path"), src.get("size_bytes"), src.get("sha256")
    if (
        src.get("role") != "XDATCAR" or not isinstance(path, str) or len(path) > 1024
        or safe_relative_path(path).name.casefold() != "xdatcar"
        or type(size) is not int or not 0 < size <= 64 * 1024 * 1024
        or not isinstance(digest, str) or not _SHA.fullmatch(digest)
    ):
        raise _bad()
    return indices, {"role": "XDATCAR", "relative_path": path, "size_bytes": size, "sha256": digest}


class Trajectory:
    def __init__(self, context: PluginContext, params: dict) -> None:
        self.context, self.params = context, params
        self.header, self.first = _page(context, params, 0, None)
        self.indices, self.source = _validate(self.header, params)
        self.elements: list[str] = []
        self.budget = ImageBudget()
        pair = params.get("pair")
        if pair is not None and (pair[0] == pair[1] or any(i not in self.indices for i in pair)):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Pair must name two different selected site indices.")

    def _blocks(self) -> Iterator[dict]:
        rows = self.first
        offset = 0
        while True:
            for row in rows:
                if not isinstance(row, dict):
                    raise _bad()
                yield row
                offset += 1
            if offset == self.header["total_rows"]:
                return
            header, rows = _page(self.context, self.params, offset, self.header["dataset_id"])
            if self.header != header:
                raise _bad()

    def frames(self) -> Iterator[Snapshot]:
        header = self.header
        blocks = self._blocks()
        previous = 0
        last_lattice: Any = None
        last_cell: Cell | None = None
        for index in range(header["start_frame"], header["last_selected_frame"] + 1):
            points = []
            labels = []
            cell = None
            number = None
            for block in range(header["blocks_per_frame"]):
                row = next(blocks, None)
                offset = 128 * block
                sites = self.indices[offset:offset + 128]
                if (row is None or type(row.get("frame_index")) is not int or row["frame_index"] != index
                        or type(row.get("site_offset")) is not int or row["site_offset"] != offset
                        or row.get("site_indices") != sites or any(type(i) is not int for i in row["site_indices"])
                        or type(row.get("configuration_number")) is not int
                        or type(row.get("volume_A3")) not in (int, float)
                        or not isinstance(row.get("elements"), list) or len(row["elements"]) != len(sites)
                        or not isinstance(row.get("fractional"), list) or len(row["fractional"]) != len(sites)
                        or any(not isinstance(s, str) or not re.fullmatch("[A-Z][a-z]?", s) for s in row["elements"])):
                    raise _bad()
                if not block:
                    number = row["configuration_number"]
                    lattice_raw = row.get("lattice_A")
                    if last_cell is not None and lattice_raw == last_lattice:
                        cell = last_cell
                    else:
                        cell = Cell(lattice_raw, self.params["periodic_axes"], budget=self.budget)
                        last_lattice = lattice_raw
                        last_cell = cell
                    interval = header.get("configuration_interval")
                    if (not header["first_configuration"] <= number <= header["last_configuration"]
                            or number <= previous
                            or (index == 1 and number != header["first_configuration"])
                            or (index == header["frame_count"] and number != header["last_configuration"])
                            or (interval and number != header["first_configuration"] + (index - 1) * interval)):
                        raise _bad()
                elif (row["configuration_number"] != number
                        or not isinstance(row.get("lattice_A"), list)
                        or tuple(vector(r) for r in row["lattice_A"]) != cell.lattice):
                    raise _bad()
                if not math.isclose(row["volume_A3"], cell.volume, rel_tol=1e-8):
                    raise _bad()
                points.extend(vector(v) for v in row["fractional"])
                labels.extend(row["elements"])
            if self.elements and self.elements != labels:
                raise _bad()
            self.elements = labels
            previous = number
            yield Snapshot(index, number, cell, points)
        if next(blocks, None) is not None:
            raise _bad()
