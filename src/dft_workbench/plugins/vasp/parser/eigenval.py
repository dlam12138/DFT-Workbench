"""Strict, streaming EIGENVAL reader preserving printed occupations."""

from __future__ import annotations

import hashlib
from bisect import bisect_right
from pathlib import Path
from typing import Any

from ....core.errors import WorkbenchError
from .electronic_common import (
    MAX_BANDS,
    MAX_KPOINTS,
    MAX_RECORDS,
    BoundedLineReader,
    CallBudget,
    count_numeric_tokens,
    ensure_cache_budget,
    finite_number,
    invalid,
    positive_integer,
    verify_blocks,
)


def _kpoint_line(text: str) -> tuple[list[float], float]:
    tokens = text.split()
    if len(tokens) != 4:
        raise invalid("shape_mismatch", "EIGENVAL k-point record must contain coordinates and weight.")
    values = [finite_number(token) for token in tokens]
    return values[:3], values[3]


def _band_line_tokens(tokens: list[str], *, spin_count: int) -> tuple[int, list[float], list[float]]:
    expected = 3 if spin_count == 1 else 5
    if len(tokens) != expected:
        raise invalid("unsupported_layout", "EIGENVAL band row has an unsupported column count.")
    band = positive_integer(tokens[0], MAX_BANDS)
    values = [finite_number(token) for token in tokens[1:]]
    if spin_count == 1:
        return band, [values[0]], [values[1]]
    return band, values[:2], values[2:]


def _band_line(text: str, *, spin_count: int) -> tuple[int, list[float], list[float]]:
    return _band_line_tokens(text.split(), spin_count=spin_count)


def _rows_for_band(
    k_index: int,
    coordinates: list[float],
    weight: float,
    band: int,
    energies: list[float],
    occupations: list[float],
) -> list[dict[str, Any]]:
    spins = ["sum"] if len(energies) == 1 else ["up", "down"]
    return [
        {
            "k_index": k_index,
            "kx_fractional": coordinates[0],
            "ky_fractional": coordinates[1],
            "kz_fractional": coordinates[2],
            "k_weight": weight,
            "band_index": band,
            "spin": spin,
            "energy_eV": energies[index],
            "occupation_raw": occupations[index],
        }
        for index, spin in enumerate(spins)
    ]


def scan_eigenval(
    path: Path,
    *,
    budget: CallBudget,
    cache_key: str,
    relative_path: str,
    ispin: int | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    """Validate every EIGENVAL block and retain only the requested output page."""
    page: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    with BoundedLineReader(path, budget, cache_key) as reader:
        first_header = reader.require_line()
        header_fields = first_header[2].split()
        if len(header_fields) < 4:
            raise invalid("unsupported_layout", "EIGENVAL first header line does not declare ISPIN.")
        try:
            header_ispin = positive_integer(header_fields[3], 2)
        except WorkbenchError:
            raise invalid("unsupported_layout", "EIGENVAL header ISPIN is not 1 or 2.") from None
        reader.count_numbers(count_numeric_tokens(first_header[2]))
        for _ in range(4):
            header = reader.require_line()
            reader.count_numbers(count_numeric_tokens(header[2]))
        if ispin in {1, 2} and header_ispin != ispin:
            raise invalid("unsupported_layout", "EIGENVAL header ISPIN conflicts with execution parameters.")
        dims_line = reader.require_line()
        dims = dims_line[2].split()
        if len(dims) != 3:
            raise invalid("shape_mismatch", "EIGENVAL header must declare NELECT, NKPTS, and NBANDS.")
        nelect = finite_number(dims[0])
        if nelect < 0:
            raise invalid("shape_mismatch")
        nkpts = positive_integer(dims[1], MAX_KPOINTS)
        nbands = positive_integer(dims[2], MAX_BANDS)
        if nkpts * nbands > MAX_RECORDS:
            raise invalid("record_limit")
        reader.count_numbers(count_numeric_tokens(dims_line[2]))

        total_rows = 0
        found_spin: int | None = None
        for k_index in range(1, nkpts + 1):
            current = reader.require_line()
            while not current[2].strip():
                current = reader.require_line()
            start_offset, start_raw, head_text = current
            coordinates, weight = _kpoint_line(head_text)
            reader.count_numbers(4)
            block_hash = hashlib.sha256(start_raw)
            row_start = total_rows
            for expected_band in range(1, nbands + 1):
                band_offset, band_raw, band_text = reader.require_line()
                if not band_text.strip():
                    raise invalid("shape_mismatch", "EIGENVAL band block is truncated.")
                tokens = band_text.split()
                token_count = len(tokens)
                row_spin = 1 if token_count == 3 else 2 if token_count == 5 else 0
                if row_spin == 0:
                    raise invalid("unsupported_layout", "EIGENVAL band row has unsupported spin columns.")
                if row_spin != header_ispin:
                    raise invalid("unsupported_layout", "EIGENVAL band columns conflict with header ISPIN.")
                if found_spin is None:
                    found_spin = row_spin
                    if ispin in {1, 2} and found_spin != ispin:
                        raise invalid("unsupported_layout", "EIGENVAL spin columns conflict with ISPIN.")
                    if nkpts * nbands * found_spin > MAX_RECORDS:
                        raise invalid("record_limit")
                elif found_spin != row_spin:
                    raise invalid("unsupported_layout", "EIGENVAL mixes spin layouts.")
                band, energies, occupations = _band_line_tokens(tokens, spin_count=found_spin)
                if band != expected_band:
                    raise invalid("shape_mismatch", "EIGENVAL band indices are missing, duplicated, or out of order.")
                reader.count_numbers(token_count)
                block_hash.update(band_raw)
                if total_rows < offset + limit and total_rows + found_spin > offset:
                    output = _rows_for_band(k_index, coordinates, weight, band, energies, occupations)
                    for row_idx, row in enumerate(output, start=total_rows):
                        if offset <= row_idx < offset + limit:
                            page.append(row)
                total_rows += found_spin
            blocks.append(
                {
                    "start_row": row_start,
                    "end_row": total_rows,
                    "start_offset": start_offset,
                    "end_offset": reader.byte_count,
                    "sha256": block_hash.hexdigest(),
                    "k_index": k_index,
                    "coordinates": coordinates,
                    "weight": weight,
                }
            )
        reader.finish()
        source = reader.source_identity("EIGENVAL", relative_path)
        stat = list(reader.before)

    if found_spin is None:
        raise invalid("shape_mismatch")
    if total_rows > MAX_RECORDS or offset > total_rows:
        raise invalid("record_limit" if total_rows > MAX_RECORDS else "shape_mismatch")
    index = {
        "kind": "eigenval",
        "path": str(path),
        "stat": stat,
        "source_files": [source],
        "summary": {
            "nelect": nelect,
            "nkpts": nkpts,
            "nbands": nbands,
            "ispin": header_ispin,
            "header_ispin": header_ispin,
            "spin_channels": ["sum"] if found_spin == 1 else ["up", "down"],
        },
        "total_rows": total_rows,
        "blocks": blocks,
        "cache_key": cache_key,
    }
    ensure_cache_budget(index)
    return {"index": index, "rows": page, "total_rows": total_rows, "source": source}


def _rows_from_block(block: dict[str, Any], raw: bytes, *, spin_count: int, nbands: int) -> list[dict[str, Any]]:
    try:
        lines = raw.decode("utf-8", errors="strict").splitlines()
    except UnicodeDecodeError:
        raise invalid("source_changed") from None
    if len(lines) != nbands + 1:
        raise invalid("source_changed")
    rows: list[dict[str, Any]] = []
    for expected_band, text in enumerate(lines[1:], start=1):
        band, energies, occupations = _band_line(text, spin_count=spin_count)
        if band != expected_band:
            raise invalid("source_changed")
        rows.extend(
            _rows_for_band(
                block["k_index"], block["coordinates"], block["weight"], band, energies, occupations
            )
        )
    return rows


def read_eigenval_page(index: dict[str, Any], *, offset: int, limit: int) -> list[dict[str, Any]]:
    page_end = offset + limit
    rows: list[dict[str, Any]] = []
    summary = index["summary"]
    blocks = index["blocks"]
    start_idx = bisect_right(blocks, offset, key=lambda block: block["end_row"])
    selected_blocks: list[dict[str, Any]] = []
    for block in blocks[start_idx:]:
        if block["start_row"] >= page_end:
            break
        selected_blocks.append(block)
    raw_blocks = verify_blocks(Path(index["path"]), selected_blocks)
    for block, raw_block in zip(selected_blocks, raw_blocks, strict=True):
        output = _rows_from_block(
            block,
            raw_block,
            spin_count=summary["ispin"],
            nbands=summary["nbands"],
        )
        for row_index, row in enumerate(output, start=block["start_row"]):
            if offset <= row_index < page_end:
                rows.append(row)
    return rows


__all__ = ["scan_eigenval", "read_eigenval_page"]
