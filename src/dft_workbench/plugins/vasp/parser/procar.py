"""Strict streaming PROCAR reader; projected weights remain dimensionless."""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_right
from pathlib import Path
from typing import Any

from .electronic_common import (
    MAX_BANDS,
    MAX_CACHE_BYTES,
    MAX_IONS,
    MAX_KPOINTS,
    MAX_RECORDS,
    BoundedLineReader,
    CallBudget,
    cache_size,
    count_numeric_tokens,
    ensure_cache_budget,
    finite_number,
    invalid,
    positive_integer,
    verify_blocks,
)

_DIMS = re.compile(r"^\s*#\s*of\s+k-points\s*:\s*(\d+)\s+#\s*of\s*bands\s*:\s*(\d+)\s+#\s*of\s*ions\s*:\s*(\d+)\s*$", re.IGNORECASE)
_KPOINT = re.compile(
    r"^\s*k-point\s+(\d+)\s*:\s*(.*?)\s+weight\s*=\s*(\S+)\s*$",
    re.IGNORECASE,
)
_BAND = re.compile(r"^\s*band\s+(\d+)\s+#\s*energy\s+(\S+)\s+#\s*occ\.\s*(\S+)\s*$", re.IGNORECASE)
_SPIN = re.compile(r"^\s*spin\s+component\s+(\d+)\s*$", re.IGNORECASE)
_SOC_WORD_RE = re.compile(r"\bsoc\b")
_ALIASES = {
    "x2-y2": "dx2-y2",
    "dx2-y2": "dx2-y2",
    "d_x2-y2": "dx2-y2",
    "dz^2": "dz2",
    "d_z2": "dz2",
}
_ALLOWED_ORBITALS = {"s", "p", "py", "pz", "px", "d", "dxy", "dyz", "dz2", "dxz", "dx2-y2"}
_NUMBER_PART = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?", re.ASCII)


def _unsupported_projection_text(text: str) -> bool:
    lowered = text.lower()
    return (
        any(marker in lowered for marker in ("phase", "magnetization", "noncollinear", "non-collinear", "non collinear"))
        or _SOC_WORD_RE.search(lowered) is not None
    )


def _normalise_orbitals(text: str) -> tuple[list[str], list[str]]:
    tokens = text.lower().split()
    if not tokens or tokens[0] != "ion" or tokens[-1] != "tot":
        raise invalid("unsupported_layout", "PROCAR orbital table header is unsupported.")
    originals = tokens[1:-1]
    canonical = [_ALIASES.get(item, item) for item in originals]
    if any(item not in _ALLOWED_ORBITALS for item in canonical):
        raise invalid("unsupported_layout", "PROCAR contains an unsupported orbital or f-channel layout.")
    if len(set(canonical)) != len(canonical):
        raise invalid("shape_mismatch", "PROCAR repeats an orbital column.")
    if canonical not in (
        ["s"],
        ["s", "p"],
        ["s", "p", "d"],
        ["s", "py", "pz", "px"],
        ["s", "py", "pz", "px", "dxy", "dyz", "dz2", "dxz", "dx2-y2"],
    ):
        raise invalid("unsupported_layout", "PROCAR orbital order is unsupported.")
    return originals, canonical


def _parse_kpoint(text: str) -> tuple[int, list[float], float]:
    match = _KPOINT.fullmatch(text)
    if match is None:
        raise invalid("shape_mismatch", "PROCAR k-point header is malformed.")
    index = positive_integer(match.group(1), MAX_KPOINTS)
    coordinate_tokens: list[str] = []
    for token in match.group(2).split():
        matches = list(_NUMBER_PART.finditer(token))
        parts = [item.group(0) for item in matches]
        if (
            not parts
            or "".join(parts) != token
            or any(not part.startswith(("+", "-")) for part in parts[1:])
        ):
            raise invalid("shape_mismatch", "PROCAR k-point coordinates are malformed.")
        coordinate_tokens.extend(parts)
    if len(coordinate_tokens) != 3:
        raise invalid("shape_mismatch", "PROCAR k-point record must contain three coordinates.")
    xyz = [finite_number(token) for token in coordinate_tokens]
    weight = finite_number(match.group(3))
    return index, xyz, weight


def _parse_band(text: str) -> tuple[int, float, float]:
    match = _BAND.fullmatch(text)
    if match is None:
        raise invalid("shape_mismatch", "PROCAR band header is malformed.")
    index = positive_integer(match.group(1), MAX_BANDS)
    return index, finite_number(match.group(2)), finite_number(match.group(3))


def _table_header(text: str) -> tuple[list[str], list[str]]:
    if _unsupported_projection_text(text):
        raise invalid("unsupported_layout", "PROCAR phase/SOC or magnetic-component tables are unsupported.")
    return _normalise_orbitals(text)


def _parse_ion(text: str, *, expected_index: int, orbital_count: int) -> tuple[list[float], float]:
    tokens = text.split()
    if not tokens:
        raise invalid("shape_mismatch")
    ion = positive_integer(tokens[0], MAX_IONS)
    if ion != expected_index or len(tokens) != orbital_count + 2:
        raise invalid("shape_mismatch", "PROCAR ion rows are incomplete, repeated, or inconsistent.")
    values = [finite_number(token) for token in tokens[1:]]
    return values[:-1], values[-1]


def _parse_total(text: str, *, orbital_count: int) -> tuple[list[float], float]:
    tokens = text.split()
    if not tokens or tokens[0].lower() != "tot" or len(tokens) != orbital_count + 2:
        raise invalid("shape_mismatch", "PROCAR block total row is missing or malformed.")
    values = [finite_number(token) for token in tokens[1:]]
    return values[:-1], values[-1]


def _make_rows(
    *,
    ions: list[dict[str, Any]],
    block_values: list[float],
    block_total: float,
    spin: int,
    k_index: int,
    coordinates: list[float],
    k_weight: float,
    band_index: int,
    energy: float,
    occupation: float,
    spin_count: int,
    orbitals: list[str],
    site_index: int | None,
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    spin_name = "sum" if spin_count == 1 else "up" if spin == 1 else "down"
    for ion in ions:
        if site_index is not None and ion["site_index"] != site_index:
            continue
        output.append(
            {
                "row_kind": "ion",
                "site_index": ion["site_index"],
                "spin": spin_name,
                "k_index": k_index,
                "kx_fractional": coordinates[0],
                "ky_fractional": coordinates[1],
                "kz_fractional": coordinates[2],
                "k_weight": k_weight,
                "band_index": band_index,
                "energy_eV": energy,
                "occupation_raw": occupation,
                "orbital_weights": dict(zip(orbitals, ion["weights"], strict=True)),
                "reported_total": ion["reported_total"],
            }
        )
    output.append(
        {
            "row_kind": "block_total",
            "site_index": None,
            "spin": spin_name,
            "k_index": k_index,
            "kx_fractional": coordinates[0],
            "ky_fractional": coordinates[1],
            "kz_fractional": coordinates[2],
            "k_weight": k_weight,
            "band_index": band_index,
            "energy_eV": energy,
            "occupation_raw": occupation,
            "orbital_weights": dict(zip(orbitals, block_values, strict=True)),
            "reported_total": block_total,
        }
    )
    return output


def _parse_band_payload(
    reader: BoundedLineReader | None,
    *,
    first_header: tuple[int, bytes, str],
    nions: int,
    expected_band: int,
    spin: int,
    k_index: int,
    coordinates: list[float],
    k_weight: float,
    orbitals_expected: list[str] | None,
    originals_expected: list[str] | None,
    spin_count: int,
    site_index: int | None,
    include_rows: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str], list[str]]:
    assert reader is not None and reader.handle is not None
    start_offset, raw, band_text = first_header
    band_index, energy, occupation = _parse_band(band_text)
    if band_index != expected_band:
        raise invalid("shape_mismatch", "PROCAR band indices are missing, duplicated, or out of order.")
    digest = hashlib.sha256(raw)
    header = reader.require_line()
    while not header[2].strip():
        digest.update(header[1])
        header = reader.require_line()
    digest.update(header[1])
    originals, orbitals = _table_header(header[2])
    if orbitals_expected is not None and orbitals != orbitals_expected:
        raise invalid("unsupported_layout", "PROCAR mixes orbital table layouts.")
    if originals_expected is not None and originals != originals_expected:
        raise invalid("unsupported_layout", "PROCAR changes printed orbital aliases within one file.")
    orbital_count = len(orbitals)
    reader.count_numbers(3)
    reader.count_numbers(count_numeric_tokens(header[2]))
    ions: list[dict[str, Any]] = []
    for ion_index in range(1, nions + 1):
        ion_line = reader.require_line()
        digest.update(ion_line[1])
        weights, reported_total = _parse_ion(ion_line[2], expected_index=ion_index, orbital_count=orbital_count)
        reader.count_numbers(orbital_count + 2)
        if include_rows:
            ions.append({"site_index": ion_index, "weights": weights, "reported_total": reported_total})
    total_line = reader.require_line()
    digest.update(total_line[1])
    block_values, block_total = _parse_total(total_line[2], orbital_count=orbital_count)
    reader.count_numbers(orbital_count + 1)
    output_rows = (
        _make_rows(
            ions=ions,
            block_values=block_values,
            block_total=block_total,
            spin=spin,
            k_index=k_index,
            coordinates=coordinates,
            k_weight=k_weight,
            band_index=band_index,
            energy=energy,
            occupation=occupation,
            spin_count=spin_count,
            orbitals=orbitals,
            site_index=site_index,
        )
        if include_rows
        else []
    )
    block = {
        "start_offset": start_offset,
        "end_offset": reader.byte_count,
        "sha256": digest.hexdigest(),
        "spin": spin,
        "k_index": k_index,
        "coordinates": coordinates,
        "k_weight": k_weight,
        "band_index": band_index,
        "energy": energy,
        "occupation": occupation,
    }
    return block, output_rows, originals, orbitals


def scan_procar(
    path: Path,
    *,
    budget: CallBudget,
    cache_key: str,
    relative_path: str,
    ispin: int | None,
    view_site_index: int | None,
    offset: int,
    limit: int,
    index_only: bool = False,
    allow_missing_ispin: bool = False,
) -> dict[str, Any]:
    """Validate all PROCAR dimensions, spin blocks and ion tables in one pass."""
    page: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    with BoundedLineReader(path, budget, cache_key) as reader:
        first = reader.require_line()
        reader.count_numbers(count_numeric_tokens(first[2]))
        if re.match(r"^\s*PROCAR(?:\s|$)", first[2], re.IGNORECASE) is None:
            raise invalid("shape_mismatch", "PROCAR leading header is malformed.")
        if _unsupported_projection_text(first[2]):
            raise invalid("unsupported_layout", "PROCAR phase/SOC or noncollinear layouts are unsupported.")
        dim_line = reader.require_line()
        reader.count_numbers(count_numeric_tokens(dim_line[2]))
        dimensions = _DIMS.fullmatch(dim_line[2])
        if dimensions is None:
            raise invalid("shape_mismatch", "PROCAR dimension header is malformed.")
        nkpts = positive_integer(dimensions.group(1), MAX_KPOINTS)
        nbands = positive_integer(dimensions.group(2), MAX_BANDS)
        nions = positive_integer(dimensions.group(3), MAX_IONS)
        min_rows_per_band = 2 if view_site_index is not None else nions + 1
        if index_only:
            if nkpts * nbands > MAX_RECORDS or ispin == 2 and nkpts * nbands * 2 > MAX_RECORDS:
                raise invalid("record_limit")
        elif nkpts * nbands * min_rows_per_band > MAX_RECORDS:
            raise invalid("record_limit")
        elif ispin == 2 and nkpts * nbands * min_rows_per_band * 2 > MAX_RECORDS:
            raise invalid("record_limit")

        explicit_spin = False
        completed_spins = 0
        spin = 1
        current_k = 0
        coordinates: list[float] | None = None
        k_weight = 0.0
        bands_in_k = 0
        total_rows = 0
        block_index_bytes = 0
        found_orbitals: list[str] | None = None
        found_originals: list[str] | None = None
        while (current := reader.readline()) is not None:
            text = current[2].strip()
            if not text:
                continue
            if _unsupported_projection_text(text):
                raise invalid("unsupported_layout", "PROCAR contains a phase/SOC or noncollinear section.")
            spin_match = _SPIN.fullmatch(text)
            repeated_dimensions = _DIMS.fullmatch(text)
            if spin_match is not None or repeated_dimensions is not None:
                # Collinear VASP PROCAR can repeat the dimension header before the second spin sequence.
                if repeated_dimensions is not None:
                    if explicit_spin or repeated_dimensions.groups() != dimensions.groups():
                        raise invalid("shape_mismatch", "PROCAR repeats an inconsistent dimension header.")
                    reader.count_numbers(count_numeric_tokens(text))
                    spin_number = 2
                else:
                    spin_number = positive_integer(spin_match.group(1), 2)
                if spin_number == 1 and current_k == 0 and completed_spins == 0 and not explicit_spin:
                    explicit_spin = True
                    spin = 1
                    continue
                if current_k and bands_in_k != nbands:
                    raise invalid("shape_mismatch", "PROCAR spin block starts before the prior k-point is complete.")
                if current_k != nkpts:
                    raise invalid("shape_mismatch", "PROCAR spin block does not contain the declared k-point count.")
                completed_spins = max(completed_spins, spin)
                if spin_number != completed_spins + 1 or spin_number > 2:
                    raise invalid("unsupported_layout", "PROCAR spin components are repeated or out of order.")
                if spin_number == 2 and ispin == 1:
                    raise invalid("unsupported_layout", "PROCAR spin blocks conflict with ISPIN=1.")
                if spin_number == 2:
                    minimum_rows = 2 if view_site_index is not None else nions + 1
                    if index_only and nkpts * nbands * 2 > MAX_RECORDS:
                        raise invalid("record_limit")
                    if not index_only and nkpts * nbands * minimum_rows * 2 > MAX_RECORDS:
                        raise invalid("record_limit")
                explicit_spin = True
                spin = spin_number
                current_k = 0
                bands_in_k = 0
                coordinates = None
                continue
            k_match = _KPOINT.fullmatch(text)
            if k_match is not None:
                if current_k and bands_in_k != nbands:
                    raise invalid("shape_mismatch", "PROCAR k-point block is missing bands.")
                k_index, xyz, weight = _parse_kpoint(text)
                if current_k == nkpts and k_index == 1 and not explicit_spin:
                    completed_spins = max(completed_spins, spin)
                    if ispin == 1:
                        raise invalid("unsupported_layout", "PROCAR has an unexpected second spin sequence.")
                    if completed_spins != 1:
                        raise invalid("shape_mismatch", "PROCAR contains an incomplete spin sequence.")
                    if not index_only and nkpts * nbands * (2 if view_site_index is not None else nions + 1) * 2 > MAX_RECORDS:
                        raise invalid("record_limit")
                    if index_only and nkpts * nbands * 2 > MAX_RECORDS:
                        raise invalid("record_limit")
                    spin = 2
                    current_k = 0
                elif current_k == nkpts:
                    raise invalid("shape_mismatch", "PROCAR has more k-points than declared.")
                if k_index != current_k + 1:
                    raise invalid("shape_mismatch", "PROCAR k-point indices are repeated or out of order.")
                current_k = k_index
                coordinates = xyz
                k_weight = weight
                bands_in_k = 0
                reader.count_numbers(count_numeric_tokens(text))
                continue
            band_match = _BAND.fullmatch(text)
            if band_match is None or coordinates is None or current_k < 1:
                raise invalid("shape_mismatch", "PROCAR contains an unexpected record outside a band block.")
            bands_in_k += 1
            block, output_rows, originals, orbitals = _parse_band_payload(
                reader,
                first_header=current,
                nions=nions,
                expected_band=bands_in_k,
                spin=spin,
                k_index=current_k,
                coordinates=coordinates,
                k_weight=k_weight,
                orbitals_expected=found_orbitals,
                originals_expected=found_originals,
                spin_count=ispin or 2,
                site_index=view_site_index,
                include_rows=not index_only,
            )
            if found_orbitals is None:
                found_orbitals = orbitals
                found_originals = originals
            if not index_only and ispin == 2 and spin == 1 and nkpts * nbands * (2 if view_site_index is not None else nions + 1) * 2 > MAX_RECORDS:
                raise invalid("record_limit")
            if index_only and ispin == 2 and spin == 1 and nkpts * nbands * 2 > MAX_RECORDS:
                raise invalid("record_limit")
            block["start_row"] = total_rows
            row_count = 2 if view_site_index is not None else nions + 1
            total_rows += row_count if index_only else len(output_rows)
            block["end_row"] = total_rows
            block_index_bytes += cache_size(block)
            if block_index_bytes > MAX_CACHE_BYTES:
                raise invalid("record_limit", "Sparse PROCAR block index exceeds its temporary budget.")
            blocks.append(block)
            row_start = block["start_row"]
            for row_index, row in enumerate(output_rows, start=row_start):
                if offset <= row_index < offset + limit:
                    page.append(row)

        if current_k and bands_in_k != nbands:
            raise invalid("shape_mismatch", "PROCAR ends in a truncated band block.")
        if current_k == nkpts:
            completed_spins = max(completed_spins, spin)
        elif current_k != 0:
            raise invalid("shape_mismatch", "PROCAR k-point count does not match its header.")
        if current_k == 0 and spin != completed_spins:
            raise invalid("shape_mismatch", "PROCAR contains an incomplete spin sequence.")
        if completed_spins not in (1, 2):
            raise invalid("shape_mismatch", "PROCAR contains no complete k-point sequence.")
        if ispin is None and completed_spins == 1 and not allow_missing_ispin:
            raise invalid("unsupported_layout", "Single-spin PROCAR requires explicit ISPIN execution evidence.")
        if ispin in {1, 2} and completed_spins != ispin:
            raise invalid("unsupported_layout", "PROCAR spin count conflicts with ISPIN.")
        if (not index_only and total_rows > MAX_RECORDS) or offset > total_rows:
            raise invalid("record_limit" if not index_only and total_rows > MAX_RECORDS else "shape_mismatch")
        reader.finish()
        source = reader.source_identity("PROCAR", relative_path)
        stat = list(reader.before)

    if completed_spins == 1:
        for row in page:
            row["spin"] = "sum"

    index = {
        "kind": "procar",
        "path": str(path),
        "stat": stat,
        "source_files": [source],
        "summary": {
            "nkpts": nkpts,
            "nbands": nbands,
            "nions": nions,
            "ispin": completed_spins,
            "spin_channels": ["sum"] if completed_spins == 1 else ["up", "down"],
            "orbitals": found_orbitals or [],
            "printed_orbitals": found_originals or [],
            "site_index": view_site_index,
            "units": "dimensionless",
        },
        "total_rows": total_rows,
        "blocks": blocks,
        "cache_key": cache_key,
    }
    ensure_cache_budget(index)
    return {"index": index, "rows": page, "total_rows": total_rows, "source": source}


def _reparse_block(
    block: dict[str, Any],
    raw: bytes,
    *,
    nions: int,
    spin_count: int,
    site_index: int | None,
    expected_orbitals: list[str],
    expected_originals: list[str],
) -> list[dict[str, Any]]:
    try:
        lines = raw.decode("utf-8", errors="strict").splitlines()
    except UnicodeDecodeError:
        raise invalid("source_changed") from None
    if len(lines) > 1 and not lines[1].strip():
        del lines[1]
    if len(lines) != nions + 3:
        raise invalid("source_changed")
    band_index, energy, occupation = _parse_band(lines[0])
    if band_index != block["band_index"] or energy != block["energy"] or occupation != block["occupation"]:
        raise invalid("source_changed")
    originals, orbitals = _table_header(lines[1])
    if originals != expected_originals or orbitals != expected_orbitals:
        raise invalid("source_changed")
    ions: list[dict[str, Any]] = []
    for ion_index, text in enumerate(lines[2:-1], start=1):
        weights, reported_total = _parse_ion(text, expected_index=ion_index, orbital_count=len(orbitals))
        ions.append({"site_index": ion_index, "weights": weights, "reported_total": reported_total})
    total_values, total = _parse_total(lines[-1], orbital_count=len(orbitals))
    return _make_rows(
        ions=ions,
        block_values=total_values,
        block_total=total,
        spin=block["spin"],
        k_index=block["k_index"],
        coordinates=block["coordinates"],
        k_weight=block["k_weight"],
        band_index=band_index,
        energy=energy,
        occupation=occupation,
        spin_count=spin_count,
        orbitals=orbitals,
        site_index=site_index,
    )


def read_procar_page(index: dict[str, Any], *, offset: int, limit: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page_end = offset + limit
    if limit <= 0:
        return rows
    summary = index["summary"]
    nions = summary["nions"]
    spin_count = summary["ispin"]
    site_index = summary["site_index"]
    expected_orbitals = summary["orbitals"]
    expected_originals = summary["printed_orbitals"]
    blocks = index["blocks"]
    selected: list[tuple[int, dict[str, Any]]] = []
    if site_index is not None:
        start_idx = min(len(blocks), offset // 2)
        end_idx = min(len(blocks), (page_end + 1) // 2)
        selected = [(idx * 2, blocks[idx]) for idx in range(start_idx, end_idx)]
    else:
        start_idx = bisect_right(blocks, offset, key=lambda block: block["end_row"])
        for block in blocks[start_idx:]:
            if block["start_row"] >= page_end:
                break
            selected.append((block["start_row"], block))
    raw_blocks = verify_blocks(Path(index["path"]), [block for _, block in selected])
    for (block_start, block), raw_block in zip(selected, raw_blocks, strict=True):
        output = _reparse_block(
            block,
            raw_block,
            nions=nions,
            spin_count=spin_count,
            site_index=site_index,
            expected_orbitals=expected_orbitals,
            expected_originals=expected_originals,
        )
        for row_index, row in enumerate(output, start=block_start):
            if offset <= row_index < page_end:
                rows.append(row)
    return rows


__all__ = ["scan_procar", "read_procar_page"]
