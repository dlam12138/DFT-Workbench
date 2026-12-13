"""Bounded Direct XDATCAR trajectories, including repeated variable-cell headers."""

from __future__ import annotations

import math
import re
from array import array
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .elements import _ELEMENT_RE, _ELEMENT_SYMBOLS
from .parser.electronic_common import (
    MAX_IONS,
    BoundedLineReader,
    invalid,
    positive_integer,
)
from .structure import _numbers
from .table_reader import read_table

COMMAND = "vasp.read_xdatcar"
_MAX_BYTES = 64 * 1024 * 1024
_MAX_FRAMES = 16_384
_MAX_POSITIONS = 512_000
_BLOCK_SIZE = 128
_MARKER = re.compile(r"Direct\s+configuration\s*=\s*([0-9]{1,12})", re.ASCII | re.IGNORECASE)
_JOINED = re.compile(r"[+-]?[0-9]+\.[0-9]{8}(?:[+-][0-9]+\.[0-9]{8}){1,2}", re.ASCII)
_SIGNED = re.compile(r"[+-]?[0-9]+\.[0-9]{8}", re.ASCII)


@dataclass(frozen=True)
class Header:
    elements: tuple[str, ...]
    counts: tuple[int, ...]
    lattice: list[list[float]]
    volume: float


@dataclass(frozen=True)
class Frame:
    number: int
    lattice: list[list[float]]
    volume: float
    direct: array


def _required(reader: BoundedLineReader) -> str:
    item = reader.readline()
    if not item or not item[2].strip():
        raise invalid("trajectory_truncated", "A declared XDATCAR record is missing or blank.")
    return item[2].strip()


def _header(reader: BoundedLineReader) -> Header:
    # A single negative scale specifies target volume, in cubic angstroms.
    scale = _numbers(_required(reader).split(), 1)[0]
    if not 1e-12 <= abs(scale) <= 1e18:
        raise invalid("trajectory_scale", "Expected a single nonzero lattice scale or target volume.")
    raw = [_numbers(_required(reader).split(), 3) for _ in range(3)]
    if any(abs(x) > 1e12 for row in raw for x in row):
        raise invalid("trajectory_lattice", "XDATCAR lattice entries exceed the supported range.")
    a, b, c = raw
    determinant = math.fsum(
        a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] - b[(i + 2) % 3] * c[(i + 1) % 3])
        for i in range(3)
    )
    if determinant <= max(1e-24, 1e-9 * math.prod(math.hypot(*v) for v in raw)):
        raise invalid("trajectory_lattice", "XDATCAR requires a well-conditioned, right-handed cell.")
    factor = scale if scale > 0 else math.cbrt(-scale / determinant)
    lattice = [[x * factor for x in v] for v in raw]
    if any(math.hypot(*v) < 1e-6 or any(abs(x) > 1e6 for x in v) for v in lattice):
        raise invalid("trajectory_lattice", "Scaled XDATCAR lattice entries exceed the supported range.")
    labels = tuple(_required(reader).split())
    counts = tuple(positive_integer(token, MAX_IONS) for token in _required(reader).split())
    if not labels or len(labels) != len(counts) or sum(counts) > MAX_IONS:
        raise invalid("trajectory_species", "Provide explicit species names and matching XDATCAR counts.")
    if any(_ELEMENT_RE.fullmatch(s) is None or s not in _ELEMENT_SYMBOLS for s in labels):
        raise invalid("trajectory_species", "XDATCAR requires explicit chemical element symbols.")
    reader.count_numbers(10 + len(counts))
    return Header(labels, counts, lattice, determinant * factor**3)


def _positions(reader: BoundedLineReader, symbols: tuple[str, ...]) -> array:
    result = array("d")
    for symbol in symbols:
        fields = _required(reader).split()
        if fields and _ELEMENT_RE.fullmatch(fields[-1]):
            if fields.pop() != symbol:
                raise invalid("trajectory_labels", "XDATCAR position labels disagree with the species order.")
        # Some eight-decimal fixed-width records have no space before a
        # negative component. Split only the unambiguous signed boundary.
        if len(fields) < 3:
            fields = [p for f in fields for p in (_SIGNED.findall(f) if _JOINED.fullmatch(f) else [f])]
        values = _numbers(fields, 3)
        if any(abs(v) > 1e6 for v in values):
            raise invalid("trajectory_range", "A fractional XDATCAR coordinate exceeds the supported range.")
        result.extend(values)
    reader.count_numbers(3 * len(symbols))
    return result


def _parse(reader: BoundedLineReader, relative: str) -> tuple[dict, tuple[str, ...], list[Frame]]:
    first = reader.readline()
    if not first:
        raise invalid("trajectory_missing", "No XDATCAR header was found.")
    title = first[2].strip()
    header = _header(reader)
    symbols = tuple(s for s, n in zip(header.elements, header.counts, strict=True) for _ in range(n))
    frames: list[Frame] = []
    repeated = 0
    while (item := reader.readline()) is not None:
        line = item[2].strip()
        if not line:
            continue
        if frames and line == title and not _MARKER.fullmatch(line):
            new = _header(reader)
            if (new.elements, new.counts) != (header.elements, header.counts):
                raise invalid("trajectory_order", "Species and ordered counts must agree in every XDATCAR header.")
            header = new
            repeated += 1
            line = _required(reader)
        match = _MARKER.fullmatch(line)
        if not match:
            raise invalid("trajectory_marker", "Expected a numbered Direct configuration or a repeated XDATCAR header.")
        number = positive_integer(match[1], 999_999_999_999)
        if frames and number <= frames[-1].number:
            raise invalid("trajectory_sequence", "Separate restarts or repeated configuration numbers before reading.")
        if len(frames) >= _MAX_FRAMES or (len(frames) + 1) * len(symbols) > _MAX_POSITIONS:
            raise invalid("record_limit", "XDATCAR exceeds the frame or total position limit.")
        frames.append(Frame(number, header.lattice, header.volume, _positions(reader, symbols)))
    if not frames:
        raise invalid("trajectory_missing", "No complete Direct configurations were found in XDATCAR.")
    spacing = {b.number - a.number for a, b in pairwise(frames)}
    return {
        "layout_version": "xdatcar-1",
        "source_files": [reader.source_identity("XDATCAR", relative)],
        "frame_count": len(frames),
        "atom_count": len(symbols),
        "repeated_headers": repeated,
        "variable_cell": any(frame.lattice != frames[0].lattice for frame in frames),
        "first_configuration": frames[0].number,
        "last_configuration": frames[-1].number,
        "configuration_interval": next(iter(spacing)) if len(spacing) == 1 else None,
    }, symbols, frames


class FrameBlocks(Sequence[dict]):
    """Materialize only the requested page of at most 128-site blocks."""

    def __init__(self, symbols: tuple[str, ...], frames: list[Frame], params: dict) -> None:
        self.symbols = symbols
        self.frames = frames
        start, end = params["start_frame"], params.get("end_frame", len(frames))
        if not start <= end <= len(frames):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Choose an ordered frame range within XDATCAR.")
        self.frame_ids = range(start, end + 1, params["stride"])
        sites = params.get("site_indices", range(1, len(symbols) + 1))
        if len(sites) != len(set(sites)) or max(sites) > len(symbols):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Choose distinct site indices within XDATCAR.")
        self.sites = list(sites)
        self.blocks = (len(sites) + _BLOCK_SIZE - 1) // _BLOCK_SIZE

    def __len__(self) -> int:
        return len(self.frame_ids) * self.blocks

    def __getitem__(self, index: int | slice) -> dict | list[dict]:
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError
        frame, block = divmod(index, self.blocks)
        number = self.frame_ids[frame]
        record = self.frames[number - 1]
        offset = block * _BLOCK_SIZE
        indices = self.sites[offset:offset + _BLOCK_SIZE]
        return {
            "frame_index": number, "configuration_number": record.number, "site_offset": offset,
            "site_indices": indices, "elements": [self.symbols[i - 1] for i in indices],
            "lattice_A": record.lattice, "volume_A3": record.volume,
            "fractional": [record.direct[3 * (i - 1):3 * i].tolist() for i in indices],
        }


def read_xdatcar(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    metadata, symbols, frames = read_table(context, params, "xdatcar", _MAX_BYTES, _parse)
    rows = FrameBlocks(symbols, frames, params)
    selected = {
        **metadata,
        "selected_frame_count": len(rows.frame_ids),
        "selected_site_count": len(rows.sites),
        "blocks_per_frame": rows.blocks,
        "start_frame": rows.frame_ids[0],
        "last_selected_frame": rows.frame_ids[-1],
        "stride": rows.frame_ids.step,
    }
    warnings = []
    if metadata["frame_count"] > 1 and metadata["configuration_interval"] is None:
        warnings.append("Reported configuration intervals vary. Do not infer a constant physical time step.")
    # Avoid constructing a multi-megabyte trial page of 256 full blocks.
    # The shared paginator still checks the final encoded envelope byte-for-byte.
    page = {**params, "limit": min(params["limit"], 2048 // min(len(rows.sites), _BLOCK_SIZE))}
    return paged_result(
        COMMAND, page, selected, rows, status=Status.PARTIAL if warnings else Status.OK, warnings=warnings,
    )
