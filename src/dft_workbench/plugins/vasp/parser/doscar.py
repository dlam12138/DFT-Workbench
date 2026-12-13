"""Strict, streaming DOSCAR reader for total DOS and per-site PDOS."""

from __future__ import annotations

import hashlib
import math
import re
from bisect import bisect_right
from pathlib import Path
from typing import Any

from ....core.errors import ErrorCode, WorkbenchError
from .electronic_common import (
    MAX_IONS,
    MAX_NEDOS,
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

_SPIN_NAMES = ("up", "down")
_POS_INT_RE = re.compile(r"[+]?[0-9]+")


def _header_numbers(text: str) -> tuple[float, float, int, float]:
    tokens = text.split()
    if len(tokens) not in {4, 5}:
        raise invalid("shape_mismatch")
    emax, emin, nedos_raw, fermi = finite_number(tokens[0]), finite_number(tokens[1]), tokens[2], finite_number(tokens[3])
    if len(tokens) == 5 and finite_number(tokens[4]) != 1.0:
        raise invalid("shape_mismatch", "DOSCAR energy header has an unsupported scale factor.")
    nedos = positive_integer(nedos_raw, MAX_NEDOS)
    if emax < emin:
        raise invalid("shape_mismatch")
    return emax, emin, nedos, fermi


def _printed_resolution(token: str) -> float:
    mantissa, marker, exponent_text = token.lower().partition("e")
    exponent = int(exponent_text) if marker else 0
    fraction = mantissa.partition(".")[2]
    return 10.0 ** (exponent - len(fraction))


def _printed_values_agree(left: float, left_token: str, right: float, right_token: str) -> bool:
    if left == right:
        return True
    tolerance = 0.5 * (_printed_resolution(left_token) + _printed_resolution(right_token))
    tolerance += max(abs(left), abs(right), 1.0) * 1e-12
    return math.isclose(left, right, rel_tol=0.0, abs_tol=tolerance)


def _is_projected_header_tokens(tokens: list[str], *, emax: float, emin: float, emax_token: str, emin_token: str) -> bool:
    if len(tokens) != 4 or _POS_INT_RE.fullmatch(tokens[2]) is None:
        return False
    candidate_emax = finite_number(tokens[0])
    candidate_emin = finite_number(tokens[1])
    positive_integer(tokens[2], MAX_NEDOS)
    finite_number(tokens[3])
    if candidate_emax < candidate_emin:
        return False
    return _printed_values_agree(candidate_emax, tokens[0], emax, emax_token) and _printed_values_agree(
        candidate_emin, tokens[1], emin, emin_token
    )


def _is_projected_header(text: str, *, emax: float, emin: float, emax_token: str, emin_token: str) -> bool:
    return _is_projected_header_tokens(text.split(), emax=emax, emin=emin, emax_token=emax_token, emin_token=emin_token)


def _spin_count(columns: int, ispin: int | None, *, total: bool) -> int:
    if total:
        if columns == 3:
            found = 1
        elif columns == 5:
            found = 2
        else:
            raise invalid("unsupported_layout", "DOSCAR total-DOS columns are unsupported.")
    else:
        if columns < 1:
            raise invalid("unsupported_layout", "DOSCAR projected columns are unsupported.")
        found = 1 if ispin == 1 else 2 if ispin == 2 else 0
        if found == 0:
            raise invalid("unsupported_layout", "DOSCAR spin layout needs a supported ISPIN value.")
    if ispin in {1, 2} and found != ispin:
        raise invalid("unsupported_layout", "DOSCAR spin columns conflict with the execution parameters.")
    return found


def _orbital_layout(value_count: int, *, ispin: int, lorbit: int | None) -> list[str]:
    per_spin, remainder = divmod(value_count, ispin)
    if remainder:
        raise invalid("unsupported_layout", "DOSCAR projected columns do not match the spin layout.")
    if lorbit == 10:
        layouts = {1: ["s"], 2: ["s", "p"], 3: ["s", "p", "d"]}
    elif lorbit == 11:
        layouts = {
            1: ["s"],
            4: ["s", "py", "pz", "px"],
            9: ["s", "py", "pz", "px", "dxy", "dyz", "dz2", "dxz", "dx2-y2"],
        }
    else:
        raise invalid("unsupported_layout", "DOSCAR site spectra require supported LORBIT=10 or 11 evidence.")
    if per_spin not in layouts:
        raise invalid("unsupported_layout", "DOSCAR orbital columns do not match a supported LORBIT layout.")
    return layouts[per_spin]


def _parse_total_tokens(tokens: list[str], *, ispin: int) -> tuple[float, list[float]]:
    expected = 3 if ispin == 1 else 5
    if len(tokens) != expected:
        raise invalid("unsupported_layout", "DOSCAR total-DOS row has an unsupported column count.")
    values = [finite_number(token) for token in tokens]
    return values[0], values[1:]


def _parse_site_tokens(
    tokens: list[str],
    *,
    ispin: int,
    lorbit: int | None,
    expected_orbitals: list[str] | None,
) -> tuple[float, list[float], list[str]]:
    if len(tokens) < 2:
        raise invalid("shape_mismatch")
    values = [finite_number(token) for token in tokens]
    if expected_orbitals is None:
        orbitals = _orbital_layout(len(values) - 1, ispin=ispin, lorbit=lorbit)
    else:
        if len(values) - 1 != len(expected_orbitals) * ispin:
            raise invalid("unsupported_layout", "DOSCAR site blocks mix orbital layouts.")
        orbitals = expected_orbitals
    return values[0], values[1:], orbitals


def _spin_labels(ispin: int) -> list[str]:
    return ["sum"] if ispin == 1 else list(_SPIN_NAMES)


def _total_rows(index: int, parsed: tuple[float, list[float]], ispin: int) -> list[dict[str, Any]]:
    energy, channels = parsed
    if ispin == 1:
        return [{"energy_index": index, "energy_raw_eV": energy, "spin": "sum", "dos_states_per_eV": channels[0], "integrated_states": channels[1]}]
    return [
        {
            "energy_index": index,
            "energy_raw_eV": energy,
            "spin": spin,
            "dos_states_per_eV": channels[channel],
            "integrated_states": channels[channel + 2],
        }
        for channel, spin in enumerate(_SPIN_NAMES)
    ]


def _site_rows(
    index: int,
    parsed: tuple[float, list[float], list[str]],
    ispin: int,
) -> list[dict[str, Any]]:
    energy, channels, orbitals = parsed
    spins = _spin_labels(ispin)
    rows: list[dict[str, Any]] = []
    for orbital_index, orbital in enumerate(orbitals):
        base_offset = orbital_index * ispin
        for spin_index, spin in enumerate(spins):
            rows.append(
                {
                    "energy_index": index,
                    "energy_raw_eV": energy,
                    "orbital": orbital,
                    "spin": spin,
                    "pdos_states_per_eV": channels[base_offset + spin_index],
                }
            )
    return rows


def _collect_rows(
    rows: list[dict[str, Any]],
    global_start: int,
    page_start: int,
    page_end: int,
    target: list[dict[str, Any]],
) -> None:
    for index, row in enumerate(rows, start=global_start):
        if page_start <= index < page_end:
            target.append(row)


def _finish_chunk(
    blocks: list[dict[str, Any]],
    *,
    first_record: int,
    last_record: int,
    start_offset: int,
    end_offset: int,
    digest: Any,
) -> None:
    blocks.append(
        {
            "start_row": first_record,
            "end_row": last_record,
            "start_offset": start_offset,
            "end_offset": end_offset,
            "sha256": digest.hexdigest(),
        }
    )


def scan_doscar(
    path: Path,
    *,
    budget: CallBudget,
    cache_key: str,
    relative_path: str,
    view: str,
    site_index: int | None,
    ispin: int | None,
    lorbit: int | None,
    offset: int,
    limit: int,
    allow_missing_ispin: bool = False,
) -> dict[str, Any]:
    """Scan and validate a complete DOSCAR while retaining only one requested page."""
    if view not in {"total", "site"}:
        raise ValueError("scan_doscar only accepts row views")
    page: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    total_rows = 0
    expected_orbitals: list[str] | None = None
    with BoundedLineReader(path, budget, cache_key) as reader:
        header_lines = [reader.require_line() for _ in range(6)]
        reader.count_numbers(sum(count_numeric_tokens(line[2]) for line in header_lines))
        ion_tokens = header_lines[0][2].split()
        if not ion_tokens:
            raise invalid("shape_mismatch")
        ions = positive_integer(ion_tokens[0], MAX_IONS)
        emax, emin, nedos, fermi = _header_numbers(header_lines[5][2])
        range_tokens = header_lines[5][2].split()
        fermi_resolution_eV = _printed_resolution(range_tokens[3])
        if view == "site" and (type(site_index) is not int or site_index < 1 or site_index > ions):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index is outside the DOSCAR ion range.")
        first_total = reader.require_line()
        first_total_values = first_total[2].split()
        if not first_total_values:
            raise invalid("shape_mismatch")
        detected_ispin = _spin_count(len(first_total_values), ispin, total=True)
        if detected_ispin not in (1, 2):
            raise invalid("unsupported_layout")
        if ispin is None and detected_ispin == 1 and not allow_missing_ispin:
            raise invalid("unsupported_layout", "Single-channel DOSCAR requires explicit ISPIN evidence.")
        if nedos * detected_ispin > MAX_RECORDS:
            raise invalid("record_limit")

        energy_grid: list[float] = []
        energy_tokens: list[str] = []
        first_record = 0
        chunk_start: int | None = None
        chunk_end = 0
        chunk_digest = hashlib.sha256()
        for row_index in range(nedos):
            if row_index == 0:
                current = first_total
            else:
                current = reader.require_line()
            offset_bytes, raw, text = current
            tokens = text.split()
            if row_index and _is_projected_header_tokens(
                tokens, emax=emax, emin=emin, emax_token=range_tokens[0], emin_token=range_tokens[1]
            ):
                raise invalid("shape_mismatch", "DOSCAR projected data begins before the declared total-DOS grid is complete.")
            energy, values = _parse_total_tokens(tokens, ispin=detected_ispin)
            reader.count_numbers(len(tokens))
            if energy_grid and energy <= energy_grid[-1]:
                raise invalid("shape_mismatch", "DOSCAR energy grid is not strictly increasing.")
            energy_grid.append(energy)
            energy_tokens.append(tokens[0])
            if view == "total" and row_index % 64 == 0:
                if chunk_start is not None:
                    _finish_chunk(blocks, first_record=first_record, last_record=total_rows, start_offset=chunk_start, end_offset=chunk_end, digest=chunk_digest)
                chunk_start = offset_bytes
                first_record = total_rows
                chunk_digest = hashlib.sha256()
            if view == "total":
                chunk_digest.update(raw)
                chunk_end = offset_bytes + len(raw)
            if view == "total" and total_rows < offset + limit and total_rows + detected_ispin > offset:
                row_values = _total_rows(row_index + 1, (energy, values), detected_ispin)
                _collect_rows(row_values, total_rows, offset, offset + limit, page)
            total_rows += detected_ispin
        if view == "total" and chunk_start is not None:
            _finish_chunk(blocks, first_record=first_record, last_record=total_rows, start_offset=chunk_start, end_offset=chunk_end, digest=chunk_digest)
        if len(energy_grid) != nedos:
            raise invalid("shape_mismatch")
        if not _printed_values_agree(energy_grid[0], energy_tokens[0], emin, range_tokens[1]) or not _printed_values_agree(
            energy_grid[-1], energy_tokens[-1], emax, range_tokens[0]
        ):
            raise invalid("shape_mismatch", "DOSCAR energy limits disagree with its printed grid.")

        projection_available = False
        site_indexes: dict[str, dict[str, Any]] = {}
        next_line = reader.readline()
        while next_line is not None and not next_line[2].strip():
            next_line = reader.readline()
        if next_line is not None and next_line[2].strip():
            projection_available = True
            if view == "site":
                if type(site_index) is not int or site_index < 1 or site_index > ions:
                    raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "site_index is outside the DOSCAR ion range.")
            for ion in range(1, ions + 1):
                block_header = next_line
                while not block_header[2].strip():
                    block_header = reader.require_line()
                block_tokens = block_header[2].split()
                block_emax, block_emin, block_nedos, block_fermi = _header_numbers(block_header[2])
                if (
                    block_nedos != nedos
                    or not _printed_values_agree(block_emax, block_tokens[0], emax, range_tokens[0])
                    or not _printed_values_agree(block_emin, block_tokens[1], emin, range_tokens[1])
                    or not _printed_values_agree(block_fermi, block_tokens[3], fermi, range_tokens[3])
                ):
                    raise invalid("shape_mismatch", "DOSCAR site block header conflicts with the total-DOS grid.")
                site_chunk_start: int | None = None
                site_chunk_end = 0
                site_chunk_digest = hashlib.sha256()
                site_blocks: list[dict[str, Any]] = []
                site_total_rows = 0
                # The view identity is for one site, so page row indexing starts at zero.
                site_global_row = 0
                for row_index in range(nedos):
                    current = reader.require_line()
                    line_offset, raw, text = current
                    tokens = text.split()
                    energy, channels, orbitals = _parse_site_tokens(
                        tokens, ispin=detected_ispin, lorbit=lorbit, expected_orbitals=expected_orbitals
                    )
                    if expected_orbitals is None:
                        expected_orbitals = orbitals
                        if view == "site" and nedos * len(orbitals) * detected_ispin > MAX_RECORDS:
                            raise invalid("record_limit")
                    reader.count_numbers(len(tokens))
                    if not _printed_values_agree(
                        energy, tokens[0], energy_grid[row_index], energy_tokens[row_index]
                    ):
                        raise invalid("shape_mismatch", "DOSCAR site energy grid differs from total DOS.")
                    records_per_energy = len(orbitals) * detected_ispin
                    if row_index % 64 == 0:
                        if site_chunk_start is not None:
                            _finish_chunk(site_blocks, first_record=site_total_rows, last_record=site_global_row, start_offset=site_chunk_start, end_offset=site_chunk_end, digest=site_chunk_digest)
                        site_chunk_start = line_offset
                        site_total_rows = site_global_row
                        site_chunk_digest = hashlib.sha256()
                    site_chunk_digest.update(raw)
                    site_chunk_end = line_offset + len(raw)
                    if ion == site_index and site_global_row < offset + limit and site_global_row + records_per_energy > offset:
                        output_rows = _site_rows(row_index + 1, (energy, channels, orbitals), detected_ispin)
                        _collect_rows(output_rows, site_global_row, offset, offset + limit, page)
                    site_global_row += records_per_energy
                if site_chunk_start is not None:
                    _finish_chunk(site_blocks, first_record=site_total_rows, last_record=site_global_row, start_offset=site_chunk_start, end_offset=site_chunk_end, digest=site_chunk_digest)
                site_indexes[str(ion)] = {"total_rows": site_global_row, "blocks": site_blocks}
                if ion == site_index:
                    blocks = site_blocks
                    total_rows = site_global_row
                next_line = reader.readline() if ion < ions else None
                while next_line is not None and not next_line[2].strip():
                    next_line = reader.readline()
                if ion < ions and next_line is None:
                    raise invalid("shape_mismatch", "DOSCAR projected data is truncated.")
                if ion < ions and not next_line[2].strip():
                    # A single blank separator is accepted only before the next site header.
                    next_line = reader.require_line()
            if next_line is not None:
                if next_line[2].strip():
                    raise invalid("shape_mismatch", "DOSCAR contains trailing records beyond its ion count.")
                reader.finish()
        else:
            if view == "site":
                raise invalid("unsupported_layout", "DOSCAR contains no site-projected blocks.")
            if next_line is not None:
                reader.finish()
        reader.finish()
        source = reader.source_identity("DOSCAR", relative_path)
        stat = list(reader.before)

    if total_rows > MAX_RECORDS:
        raise invalid("record_limit", "DOSCAR view exceeds the normalized-record limit.")
    if offset > total_rows:
        raise invalid("shape_mismatch", "Page offset is beyond the DOSCAR view.")
    summary = {
        "ions": ions,
        "nedos": nedos,
        "emax_eV": emax,
        "emin_eV": emin,
        "fermi_energy_eV": fermi,
        "fermi_resolution_eV": fermi_resolution_eV,
        "ispin": detected_ispin,
        "spin_channels": _spin_labels(detected_ispin),
        "projection_available": projection_available,
        "lorbit": lorbit,
        "orbitals": expected_orbitals if projection_available else [],
    }
    index = {
        "kind": "doscar",
        "path": str(path),
        "stat": stat,
        "source_files": [source],
        "summary": summary,
        "view": view,
        "site_index": site_index,
        "total_rows": total_rows,
        "blocks": blocks,
        "site_indexes": site_indexes,
        "cache_key": cache_key,
    }
    ensure_cache_budget(index)
    return {"index": index, "rows": page, "total_rows": total_rows, "source": source}


def read_doscar_page(index: dict[str, Any], *, offset: int, limit: int) -> list[dict[str, Any]]:
    """Read and hash-check the sparse DOSCAR blocks intersecting a requested page."""
    rows: list[dict[str, Any]] = []
    page_end = offset + limit
    summary = index["summary"]
    ispin = summary["ispin"]
    view = index["view"]
    orbital_names = summary["orbitals"]
    stride = ispin if view == "total" else len(orbital_names) * ispin
    if not stride:
        raise invalid("unsupported_layout")
    blocks = index["blocks"]
    start_idx = bisect_right(blocks, offset, key=lambda block: block["end_row"])
    selected_blocks: list[dict[str, Any]] = []
    for block in blocks[start_idx:]:
        if block["start_row"] >= page_end:
            break
        selected_blocks.append(block)
    raw_blocks = verify_blocks(Path(index["path"]), selected_blocks)
    for block, raw_block in zip(selected_blocks, raw_blocks, strict=True):
        try:
            lines = raw_block.decode("utf-8", errors="strict").splitlines()
        except UnicodeDecodeError:
            raise invalid("source_changed") from None
        for line_index, text in enumerate(lines):
            data_index = block["start_row"] // stride + line_index
            values = [finite_number(token) for token in text.split()]
            if view == "total":
                parsed = (values[0], values[1:])
                generated = _total_rows(data_index + 1, parsed, ispin)
            else:
                parsed = (values[0], values[1:], orbital_names)
                generated = _site_rows(data_index + 1, parsed, ispin)
            global_start = block["start_row"] + line_index * stride
            for record_index, row in enumerate(generated, start=global_start):
                if offset <= record_index < page_end:
                    rows.append(row)
    return rows


__all__ = ["scan_doscar", "read_doscar_page"]
