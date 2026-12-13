"""Fixed scalar columns for the scientific tables. Never dump arbitrary page keys."""

from __future__ import annotations

import csv
import io
import json
import math
import re
from dataclasses import dataclass
from typing import Any

from ...core.models import DatasetColumn, SourceType

MAX_ROWS = 50_000
MAX_BYTES = 16 * 1024 * 1024
MAX_MANIFEST = 192 * 1024
PW_NAMES = ("pw.out", "pwscf.out", "qe.out", "aiida.out", "scf.out", "relax.out", "vc-relax.out")
STRUCTURES = ("POSCAR", "CONTCAR")
PERIODIC = ("abc", "ab", "ac", "bc", "a", "b", "c", "none")
READ, CALC, LABEL = SourceType.READ, SourceType.COMPUTED, SourceType.INTERPRETED


@dataclass(frozen=True)
class Column:
    name: str
    unit: str
    meaning: str
    source: SourceType
    kind: str = "number"
    optional: bool = False

    def model(self) -> DatasetColumn:
        return DatasetColumn(name=self.name, unit=self.unit, physical_meaning=self.meaning, source_type=self.source)


def _triple(prefix, axes, unit, meaning, source, kind="number", optional=False):
    return tuple(Column(f"{prefix}_{a}", unit, f"{meaning} ({a}).", source, kind, optional) for a in axes)


_SITE = Column("site_index", "1", "One-based site in the source order.", READ, "index")
_ELEMENT = Column("element", "1", "Element of the ordered site.", READ, "element")
_FRAME = (
    Column("frame_index", "1", "One-based index of a saved frame.", READ, "index"),
    Column("configuration_number", "1", "Printed configuration identifier, not time.", READ, "index"),
)
_IMAGE = _triple("image", "abc", "lattice", "Selected periodic image shift", CALC, "int")
_CYCLE = Column("cycle_index", "1", "One-based self-consistency cycle in output order.", READ, "index")
_ACCURACY = (
    Column("estimated_accuracy_Ry", "Ry", "Printed electronic accuracy bound.", READ, "nonnegative", True),
    Column("accuracy_operator", "1", "lt for less than, eq for equality.", LABEL, "operator", True),
)
_EIGEN = Column("eigenvalue_warning_count", "1", "Count of unconverged-eigenvalue notices.", CALC, "count")
_PW_MAG = (
    Column("total_magnetization_muB", "mu_B", "Scalar total magnetization per cell.", READ, "number", True),
    *_triple("magnetization", "xyz", "mu_B", "Vector magnetization per cell", READ, optional=True),
    Column("absolute_magnetization_muB", "mu_B", "Absolute magnetization per cell.", READ, "nonnegative", True),
)

_FIELDS = {
    "table.structure": (
        _SITE, _ELEMENT,
        *_triple("fractional", "abc", "fractional", "Position in the reported lattice", LABEL),
        *_triple("cartesian", "xyz", "angstrom", "Cartesian site coordinate", LABEL),
        Column("movable_abc", "1", "Direct-coordinate T/F flags in a,b,c order when reported.", READ, "mask", True),
    ),
    "table.relaxation": (
        _SITE, _ELEMENT, *_IMAGE,
        *_triple("displacement", "xyz", "angstrom", "Internal displacement in the final cell", CALC),
        Column("displacement_norm_A", "angstrom", "Norm of the selected minimum displacement.", CALC, "nonnegative"),
        Column("nearest_image_count", "1", "Number of tied nearest images.", CALC, "index"),
        Column("initial_movable_abc", "1", "Initial direct-coordinate T/F flags.", READ, "mask", True),
        Column("final_movable_abc", "1", "Final direct-coordinate T/F flags.", READ, "mask", True),
        *_triple("fixed_delta", "abc", "fractional", "Change along an initially fixed axis", CALC, optional=True),
        Column("violated_axes", "1", "Initially fixed axes exceeding tolerance, in a,b,c order.", LABEL, "axes", True),
    ),
    "table.xdatcar": (
        *_FRAME, _SITE, _ELEMENT,
        *_triple("fractional", "abc", "fractional", "Saved direct coordinate", READ),
        *(c for axis in "abc" for c in _triple(
            f"lattice_{axis}", "xyz", "angstrom", f"Scaled lattice vector {axis}", CALC,
        )),
    ),
    "table.trajectory": (
        *_FRAME,
        Column("volume_A3", "angstrom^3", "Absolute cell volume at the saved frame.", CALC, "positive"),
        Column("rms_A", "angstrom", "RMS internal motion since previous frame.", CALC, "nonnegative", True),
        Column("mean_A", "angstrom", "Mean internal motion since previous frame.", CALC, "nonnegative", True),
        Column("maximum_A", "angstrom", "Largest internal motion since previous frame.", CALC, "nonnegative", True),
        Column("maximum_site", "1", "Site with the largest motion.", CALC, "index", True),
        Column("ambiguous_sites", "1", "Sites with tied nearest images in the step.", CALC, "count", True),
        Column("mean_path_A", "angstrom", "Cumulative sum of mean step lengths.", CALC, "nonnegative"),
        Column("unwrapped_msd_A2", "angstrom^2", "Unwrapped MSD from the selected start.", CALC, "nonnegative", True),
        Column("pair_distance_A", "angstrom", "Selected pair minimum-image distance.", CALC, "nonnegative", True),
        Column("nearest_image_count", "1", "Number of nearest images for the selected pair.", CALC, "index", True),
        *_triple("image", "abc", "lattice", "Unique pair image shift", CALC, "int", True),
    ),
    "table.bader": (
        _SITE,
        *_triple("position", "xyz", "source length", "Printed basin position", READ),
        Column("charge", "source integral", "Printed CHARGE with no density assumption.", READ),
        Column("minimum_distance", "source length", "Printed MIN DIST.", READ, "nonnegative"),
        Column("atomic_volume", "source length^3", "Printed ATOMIC VOL.", READ, "nonnegative"),
        Column("coordinate_rounding_bound", "source length", "Maximum coordinate rounding bound.", CALC, "positive"),
        Column("charge_rounding_bound", "source integral", "Half a last-place integral unit.", CALC, "positive"),
        Column("volume_rounding_bound", "source length^3", "Half a last-place volume unit.", CALC, "positive"),
    ),
    "table.bader_sites": (
        _SITE, _ELEMENT, *_IMAGE,
        Column("position_error_A", "angstrom", "Distance from ACF position to matched site.", CALC, "nonnegative"),
        Column("integral", "declared density integral", "Assigned basin integral, not a net charge.", READ),
        Column("atomic_volume_A3", "angstrom^3", "Basin volume in the declared length convention.", CALC, "nonnegative"),
        Column("minimum_distance_A", "angstrom", "Minimum basin distance after conversion.", CALC, "nonnegative"),
    ),
    "table.vibrations": (
        Column("mode_index", "1", "One-based mode index in the original table.", READ, "index"),
        Column("kind", "1", "Printed f or f/i classification, real or imaginary.", LABEL, "mode"),
        Column("frequency_THz", "THz", "Printed frequency magnitude.", READ, "nonnegative"),
        Column("angular_frequency_rad_per_ps", "rad/ps", "Printed angular frequency magnitude.", READ, "nonnegative"),
        Column("wavenumber_cm_inverse", "cm^-1", "Printed wavenumber magnitude.", READ, "nonnegative"),
        Column("energy_meV", "meV", "Printed mode energy magnitude. See kind for f/i.", READ, "nonnegative"),
        Column("translation_fraction", "1", "Mass-weighted translation overlap.", CALC, "fraction", True),
        Column("rigid_motion_fraction", "1", "Mass-weighted rigid-motion overlap.", CALC, "fraction", True),
    ),
    "table.qe_cycles": (
        _CYCLE,
        Column("iteration_count", "1", "Electronic steps in this SCF cycle.", CALC, "count"),
        Column("electronic", "1", "Per-cycle electronic evidence.", LABEL, "electronic"),
        Column("reported_total_energy_Ry", "Ry", "Marked total, independent of convergence.", READ, "number", True),
        Column("reported_total_energy_eV", "eV", "Marked total converted to eV.", CALC, "number", True),
        *_ACCURACY,
        Column("fermi_energy_eV", "eV", "Printed scalar Fermi energy.", READ, "number", True),
        Column("highest_occupied_eV", "eV", "Printed highest occupied level.", READ, "number", True),
        Column("lowest_unoccupied_eV", "eV", "Printed lowest unoccupied level.", READ, "number", True),
        Column("maximum_eV_per_A", "eV/angstrom", "Maximum site force magnitude.", CALC, "nonnegative", True),
        Column("rms_eV_per_A", "eV/angstrom", "RMS site force magnitude.", CALC, "nonnegative", True),
        Column("pressure_kbar", "kbar", "Printed pressure when consistent.", READ, "number", True),
        Column("pressure_GPa", "GPa", "Pressure converted to GPa.", CALC, "number", True),
        Column("scf_threshold_Ry", "Ry", "Printed electronic threshold in this cycle.", READ, "positive", True),
        _EIGEN,
    ),
    "table.qe_iterations": (
        _CYCLE,
        Column("iteration_index", "1", "One-based electronic iteration within the cycle.", READ, "index"),
        Column("energy_Ry", "Ry", "Printed estimate or marked total.", READ, "number", True),
        Column("energy_eV", "eV", "Estimate or total converted to eV.", CALC, "number", True),
        Column("marked_total", "1", "True only for an explicitly marked total.", LABEL, "bool"),
        *_ACCURACY, *_PW_MAG, _EIGEN,
    ),
    "table.qe_forces": (
        _CYCLE, _SITE,
        Column("type_index", "1", "Printed atomic type, not an element identifier.", READ, "index"),
        *_triple("force_Ry_per_bohr", "xyz", "Ry/bohr", "Printed Cartesian force", READ),
        *_triple("force_eV_per_A", "xyz", "eV/angstrom", "Converted Cartesian force", CALC),
        Column("norm_eV_per_A", "eV/angstrom", "Cartesian site force magnitude.", CALC, "nonnegative"),
    ),
}
TABLE_COLUMNS = {name: tuple(field.model() for field in fields) for name, fields in _FIELDS.items()}

_TEXT = {
    "element": re.compile(r"[A-Z][a-z]?"),
    "axes": re.compile(r"a|b|c|ab|ac|bc|abc"),
    "mask": re.compile("[TF]{3}"),
    "mode": re.compile("real|imaginary"),
    "operator": re.compile("lt|eq"),
    "electronic": re.compile("converged|not_converged|unknown"),
}
_INT = re.compile(r"-?(?:0|[1-9][0-9]{0,14})")
_FLOAT = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


def require(condition: bool) -> None:
    if not condition:
        raise ValueError("Scientific table contract mismatch.")


def number(value: Any) -> bool:
    return type(value) in {int, float} and -1e30 <= value <= 1e30 and math.isfinite(value)


def _value(field: Column, value: Any, from_csv: bool) -> Any:
    if value is None or (from_csv and value == ""):
        require(field.optional and (not from_csv or value == ""))
        return None
    kind = field.kind
    if kind in _TEXT:
        require(type(value) is str and _TEXT[kind].fullmatch(value) is not None)
        return value
    if kind == "bool":
        if from_csv:
            require(value in ("True", "False"))
            return value == "True"
        require(type(value) is bool)
        return value
    if kind in {"index", "count", "int"}:
        if from_csv:
            require(type(value) is str and _INT.fullmatch(value) is not None)
            value = int(value)
        require(type(value) is int and abs(value) < 10**15)
        require(kind == "int" or value >= (1 if kind == "index" else 0))
        return value
    if from_csv:
        require(type(value) is str and len(value) <= 64 and _FLOAT.fullmatch(value) is not None)
        value = finite_float(value)
    require(number(value))
    if kind in {"nonnegative", "positive", "fraction"}:
        require(value >= 0)
    if kind == "positive":
        require(value > 0)
    if kind == "fraction":
        require(value <= 1)
    return float(value)


def normalize(name: str, row: dict, *, from_csv: bool = False) -> dict:
    fields = _FIELDS[name]
    require(type(row) is dict and len(row) == len(fields) and all(f.name in row for f in fields))
    return {f.name: _value(f, row[f.name], from_csv) for f in fields}


def validate_rows(name: str, rows: list) -> list[dict]:
    require(type(rows) is list and 0 < len(rows) <= MAX_ROWS)
    return [normalize(name, r) for r in rows]


def _no_duplicates(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def _reject_constant(_value):
    raise ValueError("Non-finite table value.")


def finite_float(text: str) -> float:
    """Reject overflow and values so small that conversion would silently turn them into zero."""
    value = float(text)
    require(math.isfinite(value))
    if not value:
        require(not re.search("[1-9]", text.lower().partition("e")[0]))
    return value


def _float(text: str) -> float:
    require(len(text) <= 64)
    return finite_float(text)


def parse_table(data: bytes, fmt: str, name: str, columns) -> list[dict]:
    require(len(data) <= MAX_BYTES)
    expected = [c.model_dump(mode="json") for c in TABLE_COLUMNS[name]]
    require([c.model_dump(mode="json") for c in columns] == expected)
    text = data.decode("utf8")
    if fmt == "csv":
        header = [c["name"] for c in expected]
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        require(next(reader, None) == header)
        rows = []
        for values in reader:
            require(len(rows) < MAX_ROWS and len(values) == len(header))
            rows.append(normalize(name, dict(zip(header, values, strict=True)), from_csv=True))
        require(bool(rows))
        return rows
    require(fmt == "json")
    payload = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant, parse_float=_float)
    require(type(payload) is dict and set(payload) == {"schema_version", "dataset_kind", "columns", "rows"})
    require(payload["schema_version"] == "1.0" and payload["dataset_kind"] == name and payload["columns"] == expected)
    return validate_rows(name, payload["rows"])
