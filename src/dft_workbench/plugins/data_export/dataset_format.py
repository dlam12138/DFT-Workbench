"""Canonical export columns and CSV/JSON row validation."""

from __future__ import annotations

import csv
import io
import json
import math
import re
from typing import TYPE_CHECKING, Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import DatasetColumn, SourceType
from .electronic import ELECTRONIC_COLUMNS, parse_electronic_data, validate_electronic_rows
from .extxyz import EXTXYZ_COLUMNS, EXTXYZ_DATASET_KIND
from .table_columns import TABLE_COLUMNS, parse_table
from .table_columns import validate_rows as validate_table_rows

if TYPE_CHECKING:
    from .manifest import _ColumnV2


REL_TOL = 1e-12
ABS_TOL = 1e-12


def _column(name: str, unit: str, meaning: str, source_type: SourceType) -> DatasetColumn:
    return DatasetColumn(name=name, unit=unit, physical_meaning=meaning, source_type=source_type)


SERIES_COLUMNS: dict[str, tuple[DatasetColumn, ...]] = {
    "ionic_energy": (
        _column("ionic_step", "1", "Ionic (MD/relaxation) step index as printed by VASP.", SourceType.READ),
        _column("free_energy_TOTEN_eV", "eV", "VASP free energy TOTEN for the ionic step.", SourceType.READ),
    ),
    "scf_energy": (
        _column("ionic_step", "1", "Ionic step during which the SCF record was printed.", SourceType.READ),
        _column("scf_step", "1", "SCF iteration index within the ionic step.", SourceType.READ),
        _column("energy_eV", "eV", "Electronic energy printed on the SCF line.", SourceType.READ),
    ),
    "force_summary": (
        _column("block", "1", "One POSITION/TOTAL-FORCE block in OUTCAR, in file order.", SourceType.READ),
        _column("max_force_eV_per_A", "eV/A", "max_i |F_i| over atoms in the block.", SourceType.COMPUTED),
        _column("rms_force_eV_per_A", "eV/A", "sqrt(mean_i |F_i|^2); a vector-norm RMS, not a per-component RMS.", SourceType.COMPUTED),
        _column("atom_count", "1", "Number of atoms in the force block.", SourceType.READ),
    ),
}


def _exact_index(value: Any, *, positive: bool = False) -> int:
    minimum = 1 if positive else 0
    if type(value) is not int or value < minimum or value > 2**31 - 1:
        raise ValueError("invalid index")
    return value


def _measurement(value: Any) -> int | float | None:
    if value is None:
        return None
    if type(value) not in {int, float} or not math.isfinite(value):
        raise ValueError("invalid measurement")
    return value

def _row_keys(series_name: str) -> tuple[str, ...]:
    return {
        "ionic_energy": ("ionic_step", "free_energy_TOTEN_eV"),
        "scf_energy": ("ionic_step", "scf_step", "energy_eV"),
        "force_summary": ("block", "max_force_eV_per_A", "rms_force_eV_per_A", "atom_count"),
    }[series_name]


def validate_rows(series_name: str, rows: Any) -> list[dict[str, Any]]:
    if series_name in TABLE_COLUMNS:
        return validate_table_rows(series_name, rows)
    if series_name in ELECTRONIC_COLUMNS:
        try:
            return validate_electronic_rows(series_name, rows)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid electronic rows") from None
    if series_name not in SERIES_COLUMNS or type(rows) is not list or not rows or len(rows) > 2_000_000:
        raise ValueError("invalid rows")
    keys = _row_keys(series_name)
    normalized: list[dict[str, Any]] = []
    for source in rows:
        if type(source) is not dict or set(source) != set(keys):
            raise ValueError("invalid row shape")
        if series_name == "ionic_energy":
            row = {
                "ionic_step": _exact_index(source["ionic_step"]),
                "free_energy_TOTEN_eV": _measurement(source["free_energy_TOTEN_eV"]),
            }
        elif series_name == "scf_energy":
            row = {
                "ionic_step": _exact_index(source["ionic_step"]),
                "scf_step": _exact_index(source["scf_step"], positive=True),
                "energy_eV": _measurement(source["energy_eV"]),
            }
        else:
            row = {
                "block": _exact_index(source["block"], positive=True),
                "max_force_eV_per_A": _measurement(source["max_force_eV_per_A"]),
                "rms_force_eV_per_A": _measurement(source["rms_force_eV_per_A"]),
                "atom_count": _exact_index(source["atom_count"], positive=True),
            }
        normalized.append(row)
    return normalized


def normalize_series(series_name: str, series: Any) -> tuple[list[dict[str, Any]], list[str]]:
    if series_name not in SERIES_COLUMNS or type(series) is not dict:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series has invalid export data.")
    allowed = {
        "name", "x_name", "x_unit", "y_name", "y_unit", "x", "y", "source_type",
        "formula", "assumptions", "rows",
    }
    required = {"name", "x_name", "x_unit", "y_name", "y_unit", "x", "y", "source_type"}
    if not required.issubset(series) or not set(series).issubset(allowed):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series has invalid export data.")
    expected = {
        "ionic_energy": ("ionic_step", "1", "free_energy_TOTEN_eV", "eV"),
        "scf_energy": ("SCF record index", "1", "energy_eV", "eV"),
        "force_summary": ("force block", "1", "max_force_eV_per_A", "eV/A"),
    }[series_name]
    if (
        type(series["name"]) is not str
        or series["name"] != series_name
        or any(type(series[key]) is not str for key in ("x_name", "x_unit", "y_name", "y_unit", "source_type"))
        or (series["x_name"], series["x_unit"], series["y_name"], series["y_unit"]) != expected
        or series["source_type"] != "read"
    ):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series has invalid export metadata.")
    x_values, y_values = series["x"], series["y"]
    if type(x_values) is not list or type(y_values) is not list or len(x_values) != len(y_values):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series has inconsistent lengths.")
    assumptions = series.get("assumptions", [])
    if type(assumptions) is not list or len(assumptions) > 128 or any(type(x) is not str or len(x) > 4000 for x in assumptions):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series assumptions are invalid.")
    formula = series.get("formula")
    if formula is not None and (type(formula) is not str or len(formula) > 4000):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series formula is invalid.")
    if series_name == "ionic_energy":
        rows = [{"ionic_step": x_values[i], "free_energy_TOTEN_eV": y_values[i]} for i in range(len(x_values))]
    else:
        rows = series.get("rows")
        if type(rows) is not list or len(rows) != len(x_values):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows have inconsistent lengths.")
        for index, item in enumerate(rows):
            if type(item) is not dict:
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows are malformed.")
            y_value = y_values[index]
            if y_value is not None and (type(y_value) not in {int, float} or not math.isfinite(y_value)):
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series values are invalid.")
            if series_name == "scf_energy":
                if (
                    type(x_values[index]) is not int
                    or x_values[index] != index + 1
                    or item.get("energy_eV") != y_value
                ):
                    raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows are inconsistent.")
            elif (
                type(x_values[index]) is not int
                or type(item.get("block")) is not int
                or item.get("block") != x_values[index]
                or item.get("max_force_eV_per_A") != y_value
            ):
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows are inconsistent.")
    try:
        normalized = validate_rows(series_name, rows)
    except (KeyError, TypeError, ValueError, OverflowError):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows are invalid.") from None
    return normalized, list(assumptions)


def _validate_text_list(value: Any, label: str) -> list[str]:
    if type(value) is not list or len(value) > 128 or any(type(item) is not str or len(item) > 4000 for item in value):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, f"The requested {label} are invalid.")
    return list(value)


def serialize_data(
    fmt: str,
    series_name: str,
    columns: tuple[DatasetColumn, ...],
    rows: list[dict[str, Any]],
) -> bytes:
    if fmt == "csv":
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=[column.name for column in columns], extrasaction="raise")
        writer.writeheader()
        writer.writerows(rows)
        return stream.getvalue().encode("utf-8")
    payload = {
        "schema_version": "1.0",
        "dataset_kind": f"vasp.{series_name}" if series_name in SERIES_COLUMNS else series_name,
        "columns": [column.model_dump(mode="json") for column in columns],
        "rows": rows,
    }
    return (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _parse_int_cell(value: str) -> int:
    if re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None:
        raise ValueError("invalid integer cell")
    result = int(value)
    if result > 2**31 - 1:
        raise ValueError("integer out of range")
    return result


def _parse_measurement_cell(value: str) -> int | float | None:
    if value == "":
        return None
    try:
        result = float(value)
    except ValueError:
        raise ValueError("invalid numeric cell") from None
    if not math.isfinite(result):
        raise ValueError("non-finite numeric cell")
    return result


def parse_data_bytes(
    data: bytes,
    fmt: str,
    series_name: str,
    columns: tuple[DatasetColumn, ...] | list[_ColumnV2],
) -> list[dict[str, Any]]:
    if series_name in TABLE_COLUMNS:
        return parse_table(data, fmt, series_name, columns)
    if series_name in ELECTRONIC_COLUMNS:
        return parse_electronic_data(data, fmt, series_name, columns)
    if series_name not in SERIES_COLUMNS or fmt not in {"csv", "json"}:
        raise ValueError("unsupported data format")
    column_dicts = [        item.model_dump(mode="json") if isinstance(item, DatasetColumn) else item.model_dump()
        for item in columns
    ]
    expected_columns = [item.model_dump(mode="json") for item in SERIES_COLUMNS[series_name]]
    if column_dicts != expected_columns:
        raise ValueError("column schema mismatch")
    names = [item["name"] for item in column_dicts]
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(data.decode("utf-8", errors="strict"), newline=""))
        if reader.fieldnames != names:
            raise ValueError("CSV columns mismatch")
        parsed_rows: list[dict[str, Any]] = []
        int_columns = {"ionic_step", "scf_step", "block", "atom_count"}
        for raw in reader:
            if raw is None or set(raw) != set(names) or None in raw:
                raise ValueError("CSV row shape mismatch")
            row: dict[str, Any] = {}
            for name in names:
                cell = raw[name]
                if type(cell) is not str:
                    raise ValueError("invalid CSV cell")
                row[name] = _parse_int_cell(cell) if name in int_columns else _parse_measurement_cell(cell)
            parsed_rows.append(row)
    else:
        def reject_constant(_value: str) -> None:
            raise ValueError("non-finite JSON value")

        def no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON key")
                result[key] = value
            return result

        payload = json.loads(
            data.decode("utf-8", errors="strict"),
            parse_constant=reject_constant,
            object_pairs_hook=no_duplicate_keys,
        )
        if (
            type(payload) is not dict
            or set(payload) != {"schema_version", "dataset_kind", "columns", "rows"}
            or payload.get("schema_version") != "1.0"
            or payload.get("dataset_kind") != f"vasp.{series_name}"
            or payload.get("columns") != expected_columns
            or type(payload.get("rows")) is not list
        ):
            raise ValueError("JSON dataset shape mismatch")
        parsed_rows = payload["rows"]
    return validate_rows(series_name, parsed_rows)


def compare_rows(expected: list[dict[str, Any]], actual: list[dict[str, Any]]) -> bool:
    if len(expected) != len(actual):
        return False
    for left, right in zip(expected, actual, strict=True):
        if set(left) != set(right):
            return False
        for key, value in left.items():
            observed = right[key]
            if value is None:
                if observed is not None:
                    return False
            elif type(value) is bool or type(observed) is bool:
                if value is not observed:
                    return False
            elif type(value) is int and type(observed) is int:
                if value != observed:
                    return False
            elif type(value) in {int, float} and type(observed) in {int, float}:
                if not math.isclose(value, observed, rel_tol=REL_TOL, abs_tol=ABS_TOL):
                    return False
            elif value != observed:
                return False
    return True


def validate_columns(columns: list[dict[str, Any]], series_name: str) -> bool:
    if series_name == EXTXYZ_DATASET_KIND:
        return columns == [column.model_dump(mode="json") for column in EXTXYZ_COLUMNS]
    if series_name in TABLE_COLUMNS:
        return columns == [column.model_dump(mode="json") for column in TABLE_COLUMNS[series_name]]
    if series_name in ELECTRONIC_COLUMNS:
        return columns == [column.model_dump(mode="json") for column in ELECTRONIC_COLUMNS[series_name]]
    if series_name not in SERIES_COLUMNS:
        return False
    return columns == [column.model_dump(mode="json") for column in SERIES_COLUMNS[series_name]]
