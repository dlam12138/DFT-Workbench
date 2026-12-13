"""Read an existing Henkelman ACF.dat table without opening any density files."""

from __future__ import annotations

import re
from decimal import Decimal, localcontext
from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .parser.electronic_common import MAX_IONS, BoundedLineReader, invalid, positive_integer
from .table_reader import read_table

COMMAND = "vasp.read_bader"
_MAX_BYTES = 4 * 1024 * 1024
_HEADER = "# X Y Z CHARGE MIN DIST ATOMIC VOL"
_DECIMAL = re.compile(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,12})?", re.ASCII)
_FOOTERS = ("VACUUM CHARGE", "VACUUM VOLUME", "NUMBER OF ELECTRONS")
_MAX_ROUNDING = Decimal("0.05")
_SEPARATOR_RE = re.compile(r"-{5,}")


def _decimal(value: str, *, nonnegative: bool = False) -> Decimal:
    if not _DECIMAL.fullmatch(value):
        raise invalid("bader_number", "ACF.dat requires finite, bounded, fixed-point decimal columns.")
    result = Decimal(value)
    # Public pages carry JSON numbers. Never silently erase a significant digit
    # that changes the balance or a signed spin integral after cancellation.
    if Decimal(str(float(result))) != result:
        raise invalid("bader_precision", "ACF.dat precision exceeds the supported numeric representation.")
    if nonnegative and result < 0:
        raise invalid("bader_range", "Distances and volumes in ACF.dat cannot be negative.")
    return result


def _half_digit(value: Decimal) -> Decimal:
    return Decimal(5).scaleb(value.as_tuple().exponent - 1)


def _content(reader: BoundedLineReader) -> str | None:
    while (record := reader.readline()) is not None:
        if reader.line_count > 8192:
            raise invalid("record_limit", "ACF.dat exceeds 8192 lines.")
        if text := record[2].strip():
            return text
    return None


def _separator(line: str | None) -> bool:
    return line is not None and _SEPARATOR_RE.fullmatch(line) is not None


def _footer(reader: BoundedLineReader) -> dict[str, Decimal]:
    values = {}
    while (line := _content(reader)) is not None:
        label, _, raw = line.partition(":")
        label = " ".join(label.split())
        if label not in _FOOTERS or label in values:
            raise invalid("bader_footer", "Unexpected or repeated ACF.dat summary record.")
        values[label] = _decimal(raw.strip(), nonnegative=label == "VACUUM VOLUME")
    if tuple(values) not in (_FOOTERS, _FOOTERS[2:]):
        raise invalid("bader_footer", "ACF.dat requires a complete ordered summary with a reported total.")
    return values


def _parse_records(reader: BoundedLineReader, relative: str) -> tuple[dict, list[dict]]:
    first = _content(reader)
    if not first or " ".join(first.split()) != _HEADER or not _separator(_content(reader)):
        raise invalid("bader_header", "Expected the seven-column CHARGE and ATOMIC VOL layout in ACF.dat.")
    charge = volume = charge_bound = volume_bound = Decimal(0)
    rows = []
    while not _separator(line := _content(reader)):
        fields = line.split() if line else []
        if len(fields) != 7:
            raise invalid("bader_row", "An ACF.dat row is missing fields or the closing separator.")
        index = positive_integer(fields[0], MAX_IONS)
        if index != len(rows) + 1:
            raise invalid("bader_order", "ACF.dat site indices must be consecutive and start at one.")
        x, y, z, value = map(_decimal, fields[1:5])
        if max(abs(x), abs(y), abs(z)) > 1_000_000:
            raise invalid("bader_range", "An ACF.dat coordinate exceeds the supported range.")
        distance, basin = (_decimal(v, nonnegative=True) for v in fields[5:])
        charge += value
        volume += basin
        charge_bound += _half_digit(value)
        volume_bound += _half_digit(basin)
        rows.append({
            "site_index": index,
            "position": [float(x), float(y), float(z)],
            "charge": float(value),
            "minimum_distance": float(distance),
            "atomic_volume": float(basin),
            "coordinate_rounding_bound": max(float(_half_digit(v)) for v in (x, y, z)),
            "charge_rounding_bound": float(_half_digit(value)),
            "volume_rounding_bound": float(_half_digit(basin)),
        })
    if not rows:
        raise invalid("bader_empty", "ACF.dat contains no atomic basins.")
    footer = _footer(reader)
    reader.count_numbers(len(rows) * 7 + len(footer))
    vacuum = footer.get("VACUUM CHARGE")
    v_volume = footer.get("VACUUM VOLUME")
    total = footer["NUMBER OF ELECTRONS"]
    residual = bound = combined_volume = full_volume_bound = None
    balance = "missing_vacuum"
    if vacuum is not None and v_volume is not None:
        residual = charge + vacuum - total
        bound = charge_bound + _half_digit(vacuum) + _half_digit(total)
        combined_volume = volume + v_volume
        full_volume_bound = volume_bound + _half_digit(v_volume)
        if abs(residual) > bound:
            balance = "mismatch"
        else:
            balance = "insufficient_precision" if bound > _MAX_ROUNDING else "within_rounding"
    return {
        "layout_version": "bader-acf-1",
        "source_files": [reader.source_identity("ACF.dat", relative)],
        "atom_count": len(rows),
        "length_unit": None,
        "density_kind": None,
        "atomic_charge_sum": float(charge),
        "atomic_volume_sum": float(volume),
        "vacuum_charge": float(vacuum) if vacuum is not None else None,
        "vacuum_volume": float(v_volume) if v_volume is not None else None,
        "reported_total": float(total),
        "reported_total_rounding_bound": float(_half_digit(total)),
        "vacuum_charge_rounding_bound": float(_half_digit(vacuum)) if vacuum is not None else None,
        "vacuum_volume_rounding_bound": float(_half_digit(v_volume)) if v_volume is not None else None,
        "charge_residual": float(residual) if residual is not None else None,
        "charge_rounding_bound": float(bound) if bound is not None else None,
        "charge_balance": balance,
        "volume_with_vacuum": float(combined_volume) if combined_volume is not None else None,
        "volume_rounding_bound": float(full_volume_bound) if full_volume_bound is not None else None,
        "charge_transfer_e": None,
    }, rows


def _parse(reader: BoundedLineReader, relative: str) -> tuple[dict, list[dict]]:
    # Retain printed precision, including trailing zeroes, for the balance test.
    with localcontext() as ctx:
        ctx.prec = 40
        return _parse_records(reader, relative)


def read_bader(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    metadata, rows = read_table(context, params, "bader", _MAX_BYTES, _parse)
    warnings = [
        "Reported ACF.dat integrals only. Verify density type, length unit and reference independently. "
        "No charge transfer or oxidation state is inferred.",
    ]
    if metadata["charge_balance"] != "within_rounding":
        warnings.append("The printed table and vacuum terms do not establish charge balance. See charge_balance.")
    return paged_result(COMMAND, params, metadata, rows, status=Status.PARTIAL, warnings=warnings)
