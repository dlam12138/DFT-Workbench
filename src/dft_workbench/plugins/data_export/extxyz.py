"""Gated Extended XYZ (extxyz) curation, serialization, and independent semantic read-back."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import DatasetColumn, ResultEnvelope, SourceType, Status
from .table_columns import MAX_BYTES

if TYPE_CHECKING:
    from .manifest import SourceRecord

EXTXYZ_DATASET_KIND = "mlip.vasp_extxyz"
EXTXYZ_FORMAT = "extxyz"
EXTXYZ_SCHEMA_VERSION = "extxyz-1.0"
SOURCE_LAYOUT_VERSION = "ionic-frames-1"
# Exact conversion from VASP OUTCAR "in kB" (compression-positive) to ASE/MACE eV/A^3 (tension-positive).
KBAR_TO_EV_PER_A3 = -0.1 / 160.2176634
EXTXYZ_MAX_FRAMES = 16_384
EXTXYZ_MAX_SITE_RECORDS = 512_000
_BLOCK_SIZE = 128
_READ_LIMIT = 256
_REL_TOL = 1e-12
_ABS_TOL = 1e-12
_FORCE_REL_TOL = 1e-9
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")
_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_STRESS_FORMULA = "stress_eV_per_A3 = (-0.1 / 160.2176634) * stress_kbar"
_STRESS_LAYOUT = "full_3x3_row_major_symmetric_from_vasp_xx_yy_zz_xy_yz_zx"

ENERGY_QUANTITIES = ("energy_sigma_to_zero_eV", "energy_without_entropy_eV", "free_energy_TOTEN_eV")
PBC_VALUES = ("T T T", "T T F", "T F T", "F T T", "T F F", "F T F", "F F T", "F F F")
ENERGY_KEYS = ("energy", "REF_energy")
FORCES_KEYS = ("forces", "REF_forces")
STRESS_KEYS = ("stress", "REF_stress")

REJECTION_REASONS = frozenset(
    {
        "species_unverified",
        "truncated_final_step",
        "lattice_missing_or_invalid",
        "energy_missing_or_overflow",
        "energy_out_of_range",
        "electronic_not_converged",
        "electronic_convergence_unknown",
        "force_stress_invalidated",
        "forces_invalid",
        "positions_missing",
        "force_exceeds_max",
        "stress_invalid_or_missing",
        "magnetization_missing",
        "magnetization_out_of_range",
    }
)


def _column(name: str, unit: str, meaning: str, source_type: SourceType) -> DatasetColumn:
    return DatasetColumn(name=name, unit=unit, physical_meaning=meaning, source_type=source_type)


EXTXYZ_COLUMNS: tuple[DatasetColumn, ...] = (
    _column("species", "1", "Element symbol from verified OUTCAR VRHFIN and ions-per-type metadata.", SourceType.READ),
    _column("pos_x_A", "A", "Cartesian x coordinate from OUTCAR POSITION/TOTAL-FORCE block.", SourceType.READ),
    _column("pos_y_A", "A", "Cartesian y coordinate from OUTCAR POSITION/TOTAL-FORCE block.", SourceType.READ),
    _column("pos_z_A", "A", "Cartesian z coordinate from OUTCAR POSITION/TOTAL-FORCE block.", SourceType.READ),
    _column("force_x_eV_per_A", "eV/A", "Cartesian x force component from OUTCAR.", SourceType.READ),
    _column("force_y_eV_per_A", "eV/A", "Cartesian y force component from OUTCAR.", SourceType.READ),
    _column("force_z_eV_per_A", "eV/A", "Cartesian z force component from OUTCAR.", SourceType.READ),
    _column("energy_eV", "eV", "Selected VASP OUTCAR energy definition with no implicit fallback.", SourceType.READ),
    _column(
        "stress_eV_per_A3",
        "eV/A^3",
        "Symmetric 3x3 stress tensor converted from VASP in kB via (-0.1 / 160.2176634).",
        SourceType.COMPUTED,
    ),
)


def _finite_number(value: Any, *, allow_none: bool = False) -> float | None:
    if value is None:
        if allow_none:
            return None
        raise ValueError("numeric value is required")
    if type(value) not in {int, float} or not math.isfinite(float(value)):
        raise ValueError("numeric value must be a finite int or float")
    result = float(value)
    return 0.0 if result == 0.0 else result


def _fmt_float(value: float) -> str:
    if type(value) not in {int, float} or not math.isfinite(float(value)):
        raise ValueError("non-finite float cannot be serialized")
    normalized = 0.0 if value == 0.0 else float(value)
    return repr(normalized)


def _lattice_det(matrix: list[list[float]]) -> float:
    a, b, c = matrix
    return math.fsum(
        a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] - b[(i + 2) % 3] * c[(i + 1) % 3])
        for i in range(3)
    )


def _valid_lattice(value: Any) -> list[list[float]] | None:
    if type(value) is not list or len(value) != 3:
        return None
    rows: list[list[float]] = []
    for row in value:
        if type(row) is not list or len(row) != 3:
            return None
        parsed: list[float] = []
        for entry in row:
            if type(entry) not in {int, float} or not math.isfinite(float(entry)):
                return None
            num = float(entry)
            parsed.append(0.0 if num == 0.0 else num)
        rows.append(parsed)
    norms = [math.hypot(*v) for v in rows]
    if any(n < 1e-6 or n > 1e6 for n in norms):
        return None
    det = _lattice_det(rows)
    if not math.isfinite(det) or abs(det) <= max(1e-24, 1e-9 * math.prod(norms)):
        return None
    return rows


def _valid_vec3_list(value: Any, atom_count: int) -> list[list[float]] | None:
    if type(value) is not list or len(value) != atom_count:
        return None
    result: list[list[float]] = []
    for row in value:
        if type(row) is not list or len(row) != 3:
            return None
        vec: list[float] = []
        for entry in row:
            if type(entry) not in {int, float} or not math.isfinite(float(entry)):
                return None
            num = float(entry)
            vec.append(0.0 if num == 0.0 else num)
        result.append(vec)
    return result


def _convert_stress_kbar(value: Any) -> list[float] | None:
    if type(value) is not list or len(value) != 6:
        return None
    scaled: list[float] = []
    for entry in value:
        if type(entry) not in {int, float} or not math.isfinite(float(entry)):
            return None
        num = float(entry) * KBAR_TO_EV_PER_A3
        if not math.isfinite(num):
            return None
        scaled.append(0.0 if num == 0.0 else num)
    xx, yy, zz, xy, yz, zx = scaled
    return [xx, xy, zx, xy, yy, yz, zx, yz, zz]


def _expected_elements(species_elements: list[str], species_counts: list[int]) -> tuple[str, ...]:
    return tuple(el for el, count in zip(species_elements, species_counts, strict=True) for _ in range(count))


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


class _ExtxyzSelectionV2(_StrictModel):
    start_frame: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    end_frame: StrictInt | None = Field(default=None, ge=1, le=EXTXYZ_MAX_FRAMES)
    last_selected_frame: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    stride: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    energy_quantity: Literal["energy_sigma_to_zero_eV", "energy_without_entropy_eV", "free_energy_TOTEN_eV"]
    energy_key: Literal["energy", "REF_energy"]
    forces_key: Literal["forces", "REF_forces"]
    stress_key: Literal["stress", "REF_stress"]
    pbc: Literal["T T T", "T T F", "T F T", "F T T", "T F F", "F T F", "F F T", "F F F"]

    @model_validator(mode="after")
    def _ordered_bounds(self) -> _ExtxyzSelectionV2:
        if self.last_selected_frame < self.start_frame:
            raise ValueError("last_selected_frame precedes start_frame")
        if self.end_frame is not None and (self.end_frame < self.start_frame or self.last_selected_frame > self.end_frame):
            raise ValueError("selection frame range is inconsistent")
        return self


class _ExtxyzGatesV2(_StrictModel):
    require_electronic_converged: StrictBool
    require_valid_forces: StrictBool
    require_valid_stress: StrictBool
    exclude_truncated_final_step: StrictBool
    max_force_eV_per_A: float | None = None
    min_energy_eV: float | None = None
    max_energy_eV: float | None = None
    min_magnetization_muB: float | None = None
    max_magnetization_muB: float | None = None

    @field_validator(
        "max_force_eV_per_A",
        "min_energy_eV",
        "max_energy_eV",
        "min_magnetization_muB",
        "max_magnetization_muB",
        mode="before",
    )
    @classmethod
    def _validate_optional_finite(cls, value: Any) -> float | None:
        return _finite_number(value, allow_none=True)

    @model_validator(mode="after")
    def _validate_ranges(self) -> _ExtxyzGatesV2:
        if self.max_force_eV_per_A is not None and self.max_force_eV_per_A <= 0.0:
            raise ValueError("max_force_eV_per_A must be positive")
        if self.min_energy_eV is not None and self.max_energy_eV is not None and self.min_energy_eV > self.max_energy_eV:
            raise ValueError("min_energy_eV exceeds max_energy_eV")
        if (
            self.min_magnetization_muB is not None
            and self.max_magnetization_muB is not None
            and self.min_magnetization_muB > self.max_magnetization_muB
        ):
            raise ValueError("min_magnetization_muB exceeds max_magnetization_muB")
        return self


class _ExtxyzUnitsV2(_StrictModel):
    positions: Literal["A"] = "A"
    lattice: Literal["A"] = "A"
    forces: Literal["eV/A"] = "eV/A"
    energy: Literal["eV"] = "eV"
    stress: Literal["eV/A^3"] = "eV/A^3"
    source_stress: Literal["kbar"] = "kbar"


class _ExtxyzStressConversionV2(_StrictModel):
    factor: float
    formula: Literal["stress_eV_per_A3 = (-0.1 / 160.2176634) * stress_kbar"] = _STRESS_FORMULA
    layout: Literal["full_3x3_row_major_symmetric_from_vasp_xx_yy_zz_xy_yz_zx"] = _STRESS_LAYOUT

    @field_validator("factor", mode="before")
    @classmethod
    def _exact_factor(cls, value: Any) -> float:
        if type(value) is not float or not math.isfinite(value):
            raise ValueError("stress conversion factor must be a finite float")
        if not math.isclose(value, KBAR_TO_EV_PER_A3, rel_tol=0.0, abs_tol=1e-18):
            raise ValueError("unexpected stress conversion factor")
        return value


class _KeptFrameSummaryV2(_StrictModel):
    frame_index: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    ionic_step: StrictInt | None = Field(default=None, ge=0)
    atom_count: StrictInt = Field(ge=1, le=4096)
    energy_eV: float
    max_force_eV_per_A: float
    has_stress: StrictBool

    @field_validator("energy_eV", "max_force_eV_per_A", mode="before")
    @classmethod
    def _validate_finite(cls, value: Any) -> float:
        parsed = _finite_number(value, allow_none=False)
        assert parsed is not None
        return parsed

    @model_validator(mode="after")
    def _non_negative_force(self) -> _KeptFrameSummaryV2:
        if self.max_force_eV_per_A < 0.0:
            raise ValueError("max_force_eV_per_A cannot be negative")
        return self


class _RejectedFrameSummaryV2(_StrictModel):
    frame_index: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    ionic_step: StrictInt | None = Field(default=None, ge=0)
    reasons: list[StrictStr] = Field(min_length=1, max_length=16)

    @field_validator("reasons")
    @classmethod
    def _valid_reasons(cls, values: list[str]) -> list[str]:
        if len(values) != len(set(values)) or any(item not in REJECTION_REASONS for item in values):
            raise ValueError("invalid or duplicate rejection reason")
        return values


class ExtxyzEvidenceV2(_StrictModel):
    schema_version: Literal["extxyz-1.0"] = EXTXYZ_SCHEMA_VERSION
    source_layout_version: Literal["ionic-frames-1"] = SOURCE_LAYOUT_VERSION
    vasp_version: StrictStr | None = Field(default=None, max_length=64)
    vasp_version_status: Literal["observed_supported", "unsupported", "unrecognized", "missing"]
    selection: _ExtxyzSelectionV2
    gates: _ExtxyzGatesV2
    units: _ExtxyzUnitsV2 = Field(default_factory=_ExtxyzUnitsV2)
    stress_conversion: _ExtxyzStressConversionV2
    atom_count: StrictInt = Field(ge=1, le=4096)
    species_elements: list[StrictStr] = Field(min_length=1, max_length=128)
    species_counts: list[StrictInt] = Field(min_length=1, max_length=128)
    source_frame_count: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    selected_frame_count: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    kept_frame_count: StrictInt = Field(ge=1, le=EXTXYZ_MAX_FRAMES)
    rejected_frame_count: StrictInt = Field(ge=0, le=EXTXYZ_MAX_FRAMES)
    frames_with_stress: StrictInt = Field(ge=0, le=EXTXYZ_MAX_FRAMES)
    rejection_counts: dict[StrictStr, StrictInt]
    kept_frames: list[_KeptFrameSummaryV2] = Field(min_length=1, max_length=EXTXYZ_MAX_FRAMES)
    rejected_frames: list[_RejectedFrameSummaryV2] = Field(max_length=EXTXYZ_MAX_FRAMES)
    scientific_status: Literal["ok", "partial"]

    @model_validator(mode="after")
    def _validate_consistency(self) -> ExtxyzEvidenceV2:
        if len(self.species_elements) != len(self.species_counts):
            raise ValueError("species_elements and species_counts lengths differ")
        if any(_ELEMENT_RE.fullmatch(el) is None for el in self.species_elements):
            raise ValueError("invalid element symbol")
        if any(count < 1 for count in self.species_counts) or sum(self.species_counts) != self.atom_count:
            raise ValueError("species_counts do not sum to atom_count")
        if self.selected_frame_count > self.source_frame_count:
            raise ValueError("selected_frame_count exceeds source_frame_count")
        if self.kept_frame_count != len(self.kept_frames):
            raise ValueError("kept_frame_count mismatch")
        if self.rejected_frame_count != len(self.rejected_frames):
            raise ValueError("rejected_frame_count mismatch")
        if self.kept_frame_count + self.rejected_frame_count != self.selected_frame_count:
            raise ValueError("frame counts do not partition selected_frame_count")
        if self.frames_with_stress != sum(1 for item in self.kept_frames if item.has_stress):
            raise ValueError("frames_with_stress mismatch")

        kept_ids = [item.frame_index for item in self.kept_frames]
        rejected_ids = [item.frame_index for item in self.rejected_frames]
        if kept_ids != sorted(set(kept_ids)) or rejected_ids != sorted(set(rejected_ids)):
            raise ValueError("frame indices must be strictly increasing")
        if set(kept_ids) & set(rejected_ids):
            raise ValueError("kept and rejected frame indices overlap")
        if any(idx < self.selection.start_frame or idx > self.selection.last_selected_frame for idx in (*kept_ids, *rejected_ids)):
            raise ValueError("frame index lies outside selected range")

        tally: Counter[str] = Counter()
        for entry in self.rejected_frames:
            tally.update(entry.reasons)
        if any(key not in REJECTION_REASONS or val < 1 for key, val in self.rejection_counts.items()):
            raise ValueError("invalid rejection_counts entry")
        if dict(sorted(tally.items())) != dict(sorted(self.rejection_counts.items())):
            raise ValueError("rejection_counts does not match rejected_frames")

        gates = self.gates
        for item in self.kept_frames:
            if item.atom_count != self.atom_count:
                raise ValueError("kept frame atom_count mismatch")
            if gates.max_force_eV_per_A is not None and item.max_force_eV_per_A > gates.max_force_eV_per_A:
                raise ValueError("kept frame violates max_force_eV_per_A gate")
            if gates.min_energy_eV is not None and item.energy_eV < gates.min_energy_eV:
                raise ValueError("kept frame violates min_energy_eV gate")
            if gates.max_energy_eV is not None and item.energy_eV > gates.max_energy_eV:
                raise ValueError("kept frame violates max_energy_eV gate")
            if gates.require_valid_stress and not item.has_stress:
                raise ValueError("kept frame violates require_valid_stress gate")

        if self.scientific_status == "ok" and (
            self.rejected_frame_count > 0
            or self.vasp_version_status != "observed_supported"
            or 0 < self.frames_with_stress < self.kept_frame_count
        ):
            raise ValueError("partial curation conditions require scientific_status='partial'")
        return self


@dataclass(frozen=True)
class ExtxyzFrame:
    frame_index: int
    ionic_step: int | None
    lattice_A: list[list[float]]
    elements: tuple[str, ...]
    positions_A: list[list[float]]
    forces_eV_per_A: list[list[float]]
    energy_eV: float
    stress_eV_per_A3: list[float] | None
    max_force_eV_per_A: float
    total_magnetization_muB: float | None = None


@dataclass(frozen=True)
class ExtxyzCollection:
    frames: list[ExtxyzFrame]
    sources: list[SourceRecord]
    evidence: ExtxyzEvidenceV2
    warnings: list[str]
    status: Status


def _parse_bool(params: dict[str, Any], name: str, default: bool) -> bool:
    if name not in params:
        return default
    value = params[name]
    if type(value) is not bool:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{name} must be a boolean.")
    return value


def _parse_int_opt(params: dict[str, Any], name: str, default: int | None = None) -> int | None:
    if name not in params or params[name] is None:
        return default
    value = params[name]
    if type(value) is not int or not 1 <= value <= EXTXYZ_MAX_FRAMES:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{name} must be an integer between 1 and {EXTXYZ_MAX_FRAMES}.")
    return value


def _parse_float_opt(params: dict[str, Any], name: str, *, positive: bool = False) -> float | None:
    if name not in params or params[name] is None:
        return None
    value = params[name]
    if type(value) not in {int, float} or not math.isfinite(float(value)):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{name} must be a finite number.")
    parsed = float(value)
    if positive and parsed <= 0.0:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"{name} must be strictly positive.")
    return 0.0 if parsed == 0.0 else parsed


def _parse_enum(params: dict[str, Any], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = params.get(name, default)
    if type(value) is not str or value not in allowed:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Unsupported value for {name}.")
    return value


def _parse_options(params: dict[str, Any]) -> tuple[dict[str, Any], _ExtxyzGatesV2]:
    start_frame = _parse_int_opt(params, "start_frame", 1)
    assert start_frame is not None
    end_frame = _parse_int_opt(params, "end_frame", None)
    stride = _parse_int_opt(params, "stride", 1)
    assert stride is not None
    if end_frame is not None and start_frame > end_frame:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "start_frame must not exceed end_frame.")

    energy_quantity = _parse_enum(params, "energy_quantity", ENERGY_QUANTITIES, "energy_sigma_to_zero_eV")
    energy_key = _parse_enum(params, "energy_key", ENERGY_KEYS, "energy")
    forces_key = _parse_enum(params, "forces_key", FORCES_KEYS, "forces")
    stress_key = _parse_enum(params, "stress_key", STRESS_KEYS, "stress")
    pbc = _parse_enum(params, "pbc", PBC_VALUES, "T T T")

    require_electronic_converged = _parse_bool(params, "require_electronic_converged", True)
    require_valid_forces = _parse_bool(params, "require_valid_forces", True)
    require_valid_stress = _parse_bool(params, "require_valid_stress", False)
    exclude_truncated_final_step = _parse_bool(params, "exclude_truncated_final_step", True)
    max_force = _parse_float_opt(params, "max_force_ev_per_a", positive=True)
    min_energy = _parse_float_opt(params, "min_energy_ev")
    max_energy = _parse_float_opt(params, "max_energy_ev")
    min_mag = _parse_float_opt(params, "min_magnetization_mub")
    max_mag = _parse_float_opt(params, "max_magnetization_mub")

    if min_energy is not None and max_energy is not None and min_energy > max_energy:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "min_energy_ev must not exceed max_energy_ev.")
    if min_mag is not None and max_mag is not None and min_mag > max_mag:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "min_magnetization_mub must not exceed max_magnetization_mub.")

    gates = _ExtxyzGatesV2(
        require_electronic_converged=require_electronic_converged,
        require_valid_forces=require_valid_forces,
        require_valid_stress=require_valid_stress,
        exclude_truncated_final_step=exclude_truncated_final_step,
        max_force_eV_per_A=max_force,
        min_energy_eV=min_energy,
        max_energy_eV=max_energy,
        min_magnetization_muB=min_mag,
        max_magnetization_muB=max_mag,
    )
    selection = {
        "start_frame": start_frame,
        "end_frame": end_frame,
        "stride": stride,
        "energy_quantity": energy_quantity,
        "energy_key": energy_key,
        "forces_key": forces_key,
        "stress_key": stress_key,
        "pbc": pbc,
    }
    return selection, gates


def _frame_header_signature(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row.get("frame_index"),
        row.get("ionic_step"),
        row.get("electronic_converged"),
        json.dumps(row.get("lattice_A"), separators=(",", ":")),
        row.get("free_energy_TOTEN_eV"),
        row.get("energy_without_entropy_eV"),
        row.get("energy_sigma_to_zero_eV"),
        json.dumps(row.get("stress_kbar"), separators=(",", ":")),
        row.get("total_magnetization_muB"),
        row.get("force_valid"),
        row.get("stress_valid"),
        tuple(row.get("dirty_reasons") or ()),
    )


def _fetch_ionic_frame_rows(
    context: PluginContext,
    workspace_id: str,
    calculation_path: str,
    selection: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[SourceRecord], list[str], Status]:
    call_params: dict[str, Any] = {
        "workspace_id": workspace_id,
        "calculation_path": calculation_path,
        "start_frame": selection["start_frame"],
        "stride": selection["stride"],
        "include_sites": True,
        "offset": 0,
        "limit": _READ_LIMIT,
    }
    if selection["end_frame"] is not None:
        call_params["end_frame"] = selection["end_frame"]

    first = context.call("vasp.read_ionic_frames", **call_params)
    if not isinstance(first, ResultEnvelope):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Ionic-frame reader returned an unexpected response.")
    if first.status in {Status.INVALID, Status.ERROR}:
        err = first.errors[0] if first.errors else None
        raise WorkbenchError(
            err.code if err else ErrorCode.CALCULATION_INVALID,
            err.message if err else "Could not read OUTCAR ionic frames.",
            details=err.details if err else {},
        )
    if first.status == Status.UNKNOWN or type(first.data) is not dict:
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "No usable ionic frames were returned from OUTCAR.",
            details={"reason": "missing_source"},
        )

    data = first.data
    dataset_id = data.get("dataset_id")
    total_rows = data.get("total_rows")
    page_rows = data.get("rows")
    atom_count = data.get("atom_count")
    blocks_per_frame = data.get("blocks_per_frame")
    selected_frame_count = data.get("selected_frame_count")
    source_files = data.get("source_files")
    if (
        type(dataset_id) is not str
        or _SHA256_RE.fullmatch(dataset_id) is None
        or type(total_rows) is not int
        or total_rows <= 0
        or type(atom_count) is not int
        or atom_count <= 0
        or type(blocks_per_frame) is not int
        or blocks_per_frame <= 0
        or type(selected_frame_count) is not int
        or selected_frame_count <= 0
        or selected_frame_count > EXTXYZ_MAX_FRAMES
        or selected_frame_count * blocks_per_frame != total_rows
        or selected_frame_count * atom_count > EXTXYZ_MAX_SITE_RECORDS
        or data.get("layout_version") != SOURCE_LAYOUT_VERSION
        or data.get("include_sites") is not True
        or type(page_rows) is not list
        or not page_rows
        or data.get("offset") != 0
        or data.get("returned_rows") != len(page_rows)
    ):
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "Ionic-frame metadata is malformed or exceeds export limits.",
            details={"reason": "table_page_invalid"},
        )

    from .manifest import validate_source_records

    records = validate_source_records(source_files, table=True)
    if len(records) != 1 or records[0].role != "OUTCAR":
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "extxyz export requires a single OUTCAR source record.",
            details={"reason": "table_page_invalid"},
        )

    rows = list(page_rows)
    warnings = list(first.warnings)
    offset = len(page_rows)
    max_raw_bytes = min(MAX_BYTES * 4, context.config.security.max_file_size_bytes)
    buffer_bytes = sum(len(json.dumps(r, separators=(",", ":"), allow_nan=False).encode("utf-8")) for r in page_rows)
    if buffer_bytes > max_raw_bytes:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Ionic-frame data exceeds the configured memory budget.")

    while offset < total_rows:
        page = context.call(
            "vasp.read_ionic_frames",
            **{**call_params, "offset": offset, "expected_id": dataset_id},
        )
        if not isinstance(page, ResultEnvelope) or page.status in {Status.INVALID, Status.ERROR} or type(page.data) is not dict:
            err = page.errors[0] if isinstance(page, ResultEnvelope) and page.errors else None
            raise WorkbenchError(
                err.code if err else ErrorCode.CALCULATION_INVALID,
                err.message if err else "Ionic-frame continuation page failed.",
                details=err.details if err else {"reason": "table_page_invalid"},
            )
        pdata = page.data
        chunk = pdata.get("rows")
        if (
            pdata.get("dataset_id") != dataset_id
            or pdata.get("total_rows") != total_rows
            or pdata.get("source_files") != source_files
            or pdata.get("blocks_per_frame") != blocks_per_frame
            or pdata.get("offset") != offset
            or type(chunk) is not list
            or not chunk
            or pdata.get("returned_rows") != len(chunk)
        ):
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Ionic-frame continuation page changed or is inconsistent.",
                details={"reason": "dataset_changed"},
            )
        chunk_bytes = sum(len(json.dumps(r, separators=(",", ":"), allow_nan=False).encode("utf-8")) for r in chunk)
        buffer_bytes += chunk_bytes
        if buffer_bytes > max_raw_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Ionic-frame data exceeds the configured memory budget.")
        rows.extend(chunk)
        warnings.extend(page.warnings)
        offset += len(chunk)

    if len(rows) != total_rows:
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "Collected ionic-frame pages do not match declared row count.",
            details={"reason": "table_page_invalid"},
        )
    return data, rows, records, list(dict.fromkeys(warnings)), first.status


def _reassemble_frame(
    block_rows: list[dict[str, Any]],
    atom_count: int,
    expected_elements: tuple[str, ...] | None,
) -> dict[str, Any]:
    first = block_rows[0]
    signature = _frame_header_signature(first)
    positions: list[list[float]] | None = []
    forces: list[list[float]] | None = []
    elements: list[str] | None = []
    all_positions_present = True
    all_forces_present = True
    all_elements_present = True

    for block_idx, row in enumerate(block_rows):
        if _frame_header_signature(row) != signature:
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Multi-block ionic frame headers are inconsistent.",
                details={"reason": "table_page_invalid"},
            )
        expected_offset = block_idx * _BLOCK_SIZE
        expected_indices = list(range(expected_offset + 1, min(expected_offset + _BLOCK_SIZE, atom_count) + 1))
        if row.get("site_offset") != expected_offset or row.get("site_indices") != expected_indices:
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Multi-block ionic frame site indices are inconsistent.",
                details={"reason": "table_page_invalid"},
            )
        block_elements = row.get("elements")
        block_pos = row.get("positions_cartesian_A")
        block_frc = row.get("forces_eV_per_A")
        if block_elements is None:
            all_elements_present = False
        elif type(block_elements) is not list or len(block_elements) != len(expected_indices):
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Ionic frame element block shape is invalid.",
                details={"reason": "table_page_invalid"},
            )
        else:
            assert elements is not None
            elements.extend(block_elements)

        if block_pos is None:
            all_positions_present = False
        elif type(block_pos) is not list or len(block_pos) != len(expected_indices):
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Ionic frame positions block shape is invalid.",
                details={"reason": "table_page_invalid"},
            )
        else:
            assert positions is not None
            positions.extend(block_pos)

        if block_frc is None:
            all_forces_present = False
        elif type(block_frc) is not list or len(block_frc) != len(expected_indices):
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Ionic frame forces block shape is invalid.",
                details={"reason": "table_page_invalid"},
            )
        else:
            assert forces is not None
            forces.extend(block_frc)

    merged_elements = tuple(elements) if all_elements_present and elements is not None else None
    if expected_elements is not None and merged_elements is not None and merged_elements != expected_elements:
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "Ionic frame element sequence conflicts with OUTCAR header metadata.",
            details={"reason": "table_page_invalid"},
        )
    return {
        "frame_index": first.get("frame_index"),
        "ionic_step": first.get("ionic_step"),
        "electronic_converged": first.get("electronic_converged"),
        "lattice_A": first.get("lattice_A"),
        "free_energy_TOTEN_eV": first.get("free_energy_TOTEN_eV"),
        "energy_without_entropy_eV": first.get("energy_without_entropy_eV"),
        "energy_sigma_to_zero_eV": first.get("energy_sigma_to_zero_eV"),
        "stress_kbar": first.get("stress_kbar"),
        "total_magnetization_muB": first.get("total_magnetization_muB"),
        "force_valid": first.get("force_valid"),
        "stress_valid": first.get("stress_valid"),
        "dirty_reasons": tuple(first.get("dirty_reasons") or ()),
        "elements": merged_elements,
        "positions_cartesian_A": positions if all_positions_present else None,
        "forces_eV_per_A": forces if all_forces_present else None,
    }


def collect_extxyz(context: PluginContext, params: dict[str, Any]) -> ExtxyzCollection:
    """Read OUTCAR ionic frames via Runtime and apply explicit MLIP curation gates."""
    selection_raw, gates = _parse_options(params)
    workspace_id = params["workspace_id"]
    calculation_path = params.get("calculation_path", ".")
    metadata, raw_rows, sources, upstream_warnings, upstream_status = _fetch_ionic_frame_rows(
        context, workspace_id, calculation_path, selection_raw
    )

    atom_count: int = metadata["atom_count"]
    blocks_per_frame: int = metadata["blocks_per_frame"]
    source_frame_count: int = metadata["frame_count"]
    selected_frame_count: int = metadata["selected_frame_count"]
    species_verified = metadata.get("species_verified") is True
    species_elements = metadata.get("species_elements")
    species_counts = metadata.get("species_counts")
    verified_elements: tuple[str, ...] | None = None
    if (
        species_verified
        and type(species_elements) is list
        and type(species_counts) is list
        and len(species_elements) == len(species_counts)
        and len(species_elements) >= 1
        and all(type(el) is str and _ELEMENT_RE.fullmatch(el) is not None for el in species_elements)
        and all(type(cnt) is int and cnt >= 1 for cnt in species_counts)
        and sum(species_counts) == atom_count
    ):
        verified_elements = _expected_elements(species_elements, species_counts)
    else:
        species_verified = False

    selection = _ExtxyzSelectionV2(
        start_frame=metadata["start_frame"],
        end_frame=selection_raw["end_frame"],
        last_selected_frame=metadata["last_selected_frame"],
        stride=metadata["stride"],
        energy_quantity=selection_raw["energy_quantity"],
        energy_key=selection_raw["energy_key"],
        forces_key=selection_raw["forces_key"],
        stress_key=selection_raw["stress_key"],
        pbc=selection_raw["pbc"],
    )

    kept_frames: list[ExtxyzFrame] = []
    kept_summaries: list[_KeptFrameSummaryV2] = []
    rejected_summaries: list[_RejectedFrameSummaryV2] = []
    tally: Counter[str] = Counter()

    truncated_flag = metadata.get("truncated_final_step") is True
    energy_field = selection.energy_quantity

    for frame_pos in range(selected_frame_count):
        block_slice = raw_rows[frame_pos * blocks_per_frame:(frame_pos + 1) * blocks_per_frame]
        frame = _reassemble_frame(block_slice, atom_count, verified_elements)
        frame_index = frame["frame_index"]
        ionic_step = frame["ionic_step"]
        if type(frame_index) is not int or frame_index < 1:
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Ionic frame index is invalid.",
                details={"reason": "table_page_invalid"},
            )
        if ionic_step is not None and (type(ionic_step) is not int or ionic_step < 0):
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Ionic step index is invalid.",
                details={"reason": "table_page_invalid"},
            )

        reasons: list[str] = []
        dirty = set(frame["dirty_reasons"])

        def reject(reason: str, _reasons: list[str] = reasons) -> None:
            if reason not in _reasons:
                _reasons.append(reason)

        if not species_verified or frame["elements"] is None:
            reject("species_unverified")

        if gates.exclude_truncated_final_step and truncated_flag and frame_index == source_frame_count:
            reject("truncated_final_step")

        lattice = _valid_lattice(frame["lattice_A"])
        if lattice is None:
            reject("lattice_missing_or_invalid")

        raw_energy = frame.get(energy_field)
        energy_eV: float | None = None
        if type(raw_energy) in {int, float} and math.isfinite(float(raw_energy)):
            num = float(raw_energy)
            energy_eV = 0.0 if num == 0.0 else num
        else:
            reject("energy_missing_or_overflow")
        if energy_eV is not None:
            if (gates.min_energy_eV is not None and energy_eV < gates.min_energy_eV) or (
                gates.max_energy_eV is not None and energy_eV > gates.max_energy_eV
            ):
                reject("energy_out_of_range")

        if gates.require_electronic_converged:
            if frame["electronic_converged"] is False:
                reject("electronic_not_converged")
            elif frame["electronic_converged"] is None:
                reject("electronic_convergence_unknown")

        if "force_stress_invalidated" in dirty:
            reject("force_stress_invalidated")

        if gates.require_valid_forces and frame["force_valid"] is not True:
            reject("forces_invalid")

        positions = _valid_vec3_list(frame["positions_cartesian_A"], atom_count)
        if positions is None:
            reject("positions_missing")

        forces = _valid_vec3_list(frame["forces_eV_per_A"], atom_count)
        max_force: float | None = None
        if forces is None:
            reject("forces_invalid")
        else:
            max_force = max(math.sqrt(fx * fx + fy * fy + fz * fz) for fx, fy, fz in forces)
            if not math.isfinite(max_force):
                reject("forces_invalid")
                max_force = None
            elif gates.max_force_eV_per_A is not None and max_force > gates.max_force_eV_per_A:
                reject("force_exceeds_max")

        stress_eV_per_A3: list[float] | None = None
        if frame["stress_valid"] is True:
            stress_eV_per_A3 = _convert_stress_kbar(frame["stress_kbar"])
        if stress_eV_per_A3 is None and gates.require_valid_stress:
            reject("stress_invalid_or_missing")

        raw_mag = frame["total_magnetization_muB"]
        mag: float | None = None
        if type(raw_mag) in {int, float} and math.isfinite(float(raw_mag)):
            m_num = float(raw_mag)
            mag = 0.0 if m_num == 0.0 else m_num
        if gates.min_magnetization_muB is not None or gates.max_magnetization_muB is not None:
            if mag is None:
                reject("magnetization_missing")
            elif (gates.min_magnetization_muB is not None and mag < gates.min_magnetization_muB) or (
                gates.max_magnetization_muB is not None and mag > gates.max_magnetization_muB
            ):
                reject("magnetization_out_of_range")

        if reasons:
            rejected_summaries.append(
                _RejectedFrameSummaryV2(frame_index=frame_index, ionic_step=ionic_step, reasons=reasons)
            )
            tally.update(reasons)
            continue

        assert lattice is not None and frame["elements"] is not None
        assert positions is not None and forces is not None
        assert energy_eV is not None and max_force is not None
        kept_frames.append(
            ExtxyzFrame(
                frame_index=frame_index,
                ionic_step=ionic_step,
                lattice_A=lattice,
                elements=frame["elements"],
                positions_A=positions,
                forces_eV_per_A=forces,
                energy_eV=energy_eV,
                stress_eV_per_A3=stress_eV_per_A3,
                max_force_eV_per_A=max_force,
                total_magnetization_muB=mag,
            )
        )
        kept_summaries.append(
            _KeptFrameSummaryV2(
                frame_index=frame_index,
                ionic_step=ionic_step,
                atom_count=atom_count,
                energy_eV=energy_eV,
                max_force_eV_per_A=max_force,
                has_stress=stress_eV_per_A3 is not None,
            )
        )

    if not kept_frames:
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "No ionic frames passed the configured export gates.",
            details={
                "reason": "no_passing_frames",
                "selected_frame_count": selected_frame_count,
                "rejected_frame_count": len(rejected_summaries),
                "rejection_counts": dict(sorted(tally.items())),
            },
        )

    frames_with_stress = sum(1 for item in kept_summaries if item.has_stress)
    vasp_version_status = metadata["vasp_version_status"]
    warnings = list(upstream_warnings)
    if vasp_version_status != "observed_supported":
        warnings.append(
            f"VASP version status is '{vasp_version_status}' (outside the reviewed 6.4.0-6.5.0 matrix); "
            "exported frames do not carry comparison or MLIP scientific acceptance."
        )
    if rejected_summaries:
        warnings.append(
            f"Filtered out {len(rejected_summaries)} of {selected_frame_count} selected ionic frame(s); see manifest rejection_counts."
        )
    if 0 < frames_with_stress < len(kept_summaries):
        warnings.append(
            f"Stress tensor was present on {frames_with_stress} of {len(kept_summaries)} kept frame(s); remaining frames omit {selection.stress_key}."
        )
    warnings = list(dict.fromkeys(warnings))

    is_partial = (
        len(rejected_summaries) > 0
        or upstream_status == Status.PARTIAL
        or bool(warnings)
        or vasp_version_status != "observed_supported"
        or truncated_flag
        or (0 < frames_with_stress < len(kept_summaries))
    )
    scientific_status: Literal["ok", "partial"] = "partial" if is_partial else "ok"

    assert verified_elements is not None and species_elements is not None and species_counts is not None
    evidence = ExtxyzEvidenceV2(
        vasp_version=metadata.get("vasp_version"),
        vasp_version_status=vasp_version_status,
        selection=selection,
        gates=gates,
        stress_conversion=_ExtxyzStressConversionV2(factor=KBAR_TO_EV_PER_A3),
        atom_count=atom_count,
        species_elements=list(species_elements),
        species_counts=list(species_counts),
        source_frame_count=source_frame_count,
        selected_frame_count=selected_frame_count,
        kept_frame_count=len(kept_frames),
        rejected_frame_count=len(rejected_summaries),
        frames_with_stress=frames_with_stress,
        rejection_counts=dict(sorted(tally.items())),
        kept_frames=kept_summaries,
        rejected_frames=rejected_summaries,
        scientific_status=scientific_status,
    )
    return ExtxyzCollection(
        frames=kept_frames,
        sources=sources,
        evidence=evidence,
        warnings=warnings,
        status=Status.PARTIAL if scientific_status == "partial" else Status.OK,
    )


def serialize_extxyz(frames: list[ExtxyzFrame], selection: _ExtxyzSelectionV2) -> bytes:
    """Serialize validated frames into LF-only UTF-8 Extended XYZ bytes."""
    if not frames:
        raise ValueError("cannot serialize empty extxyz frame list")
    lines: list[str] = []
    props = f"species:S:1:pos:R:3:{selection.forces_key}:R:3"
    for frame in frames:
        n_atoms = len(frame.elements)
        if len(frame.positions_A) != n_atoms or len(frame.forces_eV_per_A) != n_atoms:
            raise ValueError("atom array length mismatch")
        lattice_flat = " ".join(_fmt_float(val) for row in frame.lattice_A for val in row)
        header_parts = [
            f'Lattice="{lattice_flat}"',
            f"Properties={props}",
            f"{selection.energy_key}={_fmt_float(frame.energy_eV)}",
        ]
        if frame.stress_eV_per_A3 is not None:
            if len(frame.stress_eV_per_A3) != 9:
                raise ValueError("stress tensor must have 9 components")
            stress_flat = " ".join(_fmt_float(val) for val in frame.stress_eV_per_A3)
            header_parts.append(f'{selection.stress_key}="{stress_flat}"')
        header_parts.append(f'pbc="{selection.pbc}"')
        header_parts.append(f"frame_index={frame.frame_index}")
        if frame.ionic_step is not None:
            header_parts.append(f"ionic_step={frame.ionic_step}")
        if frame.total_magnetization_muB is not None:
            header_parts.append(f"total_magnetization_muB={_fmt_float(frame.total_magnetization_muB)}")

        lines.append(str(n_atoms))
        lines.append(" ".join(header_parts))
        for el, pos, frc in zip(frame.elements, frame.positions_A, frame.forces_eV_per_A, strict=True):
            lines.append(
                f"{el} {_fmt_float(pos[0])} {_fmt_float(pos[1])} {_fmt_float(pos[2])} "
                f"{_fmt_float(frc[0])} {_fmt_float(frc[1])} {_fmt_float(frc[2])}"
            )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _parse_comment_pairs(header: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    i = 0
    n = len(header)
    while i < n:
        while i < n and header[i] == " ":
            i += 1
        if i >= n:
            break
        key_start = i
        while i < n and header[i] not in {"=", " ", "\t"}:
            i += 1
        key = header[key_start:i]
        if not key or _KEY_RE.fullmatch(key) is None or i >= n or header[i] != "=":
            raise ValueError("malformed extxyz comment key-value pair")
        if key in pairs:
            raise ValueError("duplicate extxyz comment key")
        i += 1  # consume '='
        if i >= n:
            raise ValueError("missing extxyz comment value")
        if header[i] == '"':
            i += 1
            val_start = i
            while i < n and header[i] != '"':
                if ord(header[i]) < 0x20:
                    raise ValueError("control character in quoted extxyz value")
                i += 1
            if i >= n:
                raise ValueError("unclosed quote in extxyz comment line")
            value = header[val_start:i]
            i += 1
            if i < n and header[i] != " ":
                raise ValueError("missing space after quoted extxyz value")
        else:
            val_start = i
            while i < n and header[i] != " ":
                if ord(header[i]) < 0x20 or header[i] == '"':
                    raise ValueError("invalid unquoted extxyz value")
                i += 1
            value = header[val_start:i]
            if not value:
                raise ValueError("empty extxyz comment value")
        pairs[key] = value
    return pairs


def _parse_float_token(token: str) -> float:
    if not token or "*" in token:
        raise ValueError("invalid float token")
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("non-finite float token")
    return 0.0 if value == 0.0 else value


def _parse_int_token(token: str) -> int:
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)", token):
        raise ValueError("invalid integer token")
    return int(token)


def parse_extxyz_bytes(data: bytes, evidence: ExtxyzEvidenceV2) -> list[ExtxyzFrame]:
    """Strictly parse Extended XYZ bytes against the declared evidence schema."""
    if not data or b"\r" in data or not data.endswith(b"\n"):
        raise ValueError("extxyz file must be non-empty, LF-terminated UTF-8")
    text = data.decode("utf-8", errors="strict")
    lines = text[:-1].split("\n")
    if not lines:
        raise ValueError("extxyz file contains no frames")

    selection = evidence.selection
    expected_props = f"species:S:1:pos:R:3:{selection.forces_key}:R:3"
    required_keys = {"Lattice", "Properties", "pbc", "frame_index", selection.energy_key}
    allowed_keys = required_keys | {selection.stress_key, "ionic_step", "total_magnetization_muB"}

    frames: list[ExtxyzFrame] = []
    idx = 0
    while idx < len(lines):
        atom_count = _parse_int_token(lines[idx])
        if atom_count < 1 or atom_count > 4096:
            raise ValueError("invalid atom count in extxyz frame")
        idx += 1
        if idx + atom_count >= len(lines):
            raise ValueError("truncated extxyz frame")
        header = _parse_comment_pairs(lines[idx])
        idx += 1

        if not required_keys.issubset(header) or not set(header).issubset(allowed_keys):
            raise ValueError("unexpected or missing extxyz header keys")
        if header["Properties"] != expected_props or header["pbc"] != selection.pbc:
            raise ValueError("extxyz Properties or pbc mismatch")

        lattice_tokens = header["Lattice"].split()
        if len(lattice_tokens) != 9:
            raise ValueError("extxyz Lattice must contain 9 floats")
        lat_vals = [_parse_float_token(tok) for tok in lattice_tokens]
        lattice = [lat_vals[0:3], lat_vals[3:6], lat_vals[6:9]]
        if _valid_lattice(lattice) is None:
            raise ValueError("extxyz Lattice is degenerate or invalid")

        energy_eV = _parse_float_token(header[selection.energy_key])
        frame_index = _parse_int_token(header["frame_index"])
        ionic_step = _parse_int_token(header["ionic_step"]) if "ionic_step" in header else None
        mag = (
            _parse_float_token(header["total_magnetization_muB"])
            if "total_magnetization_muB" in header
            else None
        )

        stress: list[float] | None = None
        if selection.stress_key in header:
            stress_tokens = header[selection.stress_key].split()
            if len(stress_tokens) != 9:
                raise ValueError("extxyz stress must contain 9 floats")
            stress = [_parse_float_token(tok) for tok in stress_tokens]
            for a, b in ((1, 3), (2, 6), (5, 7)):
                if not math.isclose(stress[a], stress[b], rel_tol=_REL_TOL, abs_tol=_ABS_TOL):
                    raise ValueError("extxyz stress tensor is not symmetric")

        elements: list[str] = []
        positions: list[list[float]] = []
        forces: list[list[float]] = []
        max_force = 0.0
        for _ in range(atom_count):
            parts = lines[idx].split()
            idx += 1
            if len(parts) != 7 or _ELEMENT_RE.fullmatch(parts[0]) is None:
                raise ValueError("malformed extxyz atom line")
            elements.append(parts[0])
            pos = [_parse_float_token(parts[1]), _parse_float_token(parts[2]), _parse_float_token(parts[3])]
            frc = [_parse_float_token(parts[4]), _parse_float_token(parts[5]), _parse_float_token(parts[6])]
            norm = math.sqrt(frc[0] * frc[0] + frc[1] * frc[1] + frc[2] * frc[2])
            if not math.isfinite(norm):
                raise ValueError("non-finite atom force norm")
            if norm > max_force:
                max_force = norm
            positions.append(pos)
            forces.append(frc)

        frames.append(
            ExtxyzFrame(
                frame_index=frame_index,
                ionic_step=ionic_step,
                lattice_A=lattice,
                elements=tuple(elements),
                positions_A=positions,
                forces_eV_per_A=forces,
                energy_eV=energy_eV,
                stress_eV_per_A3=stress,
                max_force_eV_per_A=0.0 if max_force == 0.0 else max_force,
                total_magnetization_muB=mag,
            )
        )
    return frames


def validate_extxyz_semantics(frames: list[ExtxyzFrame], evidence: ExtxyzEvidenceV2) -> None:
    """Re-verify parsed Extended XYZ frames against manifest evidence and gates."""
    if len(frames) != evidence.kept_frame_count:
        raise ValueError("extxyz frame count differs from manifest")
    expected_species = _expected_elements(evidence.species_elements, evidence.species_counts)
    gates = evidence.gates

    for frame, summary in zip(frames, evidence.kept_frames, strict=True):
        if frame.frame_index != summary.frame_index or frame.ionic_step != summary.ionic_step:
            raise ValueError("extxyz frame identity differs from manifest")
        if len(frame.elements) != evidence.atom_count or frame.elements != expected_species:
            raise ValueError("extxyz element sequence differs from manifest")
        if not math.isclose(frame.energy_eV, summary.energy_eV, rel_tol=_REL_TOL, abs_tol=_ABS_TOL):
            raise ValueError("extxyz energy differs from manifest")
        if not math.isclose(
            frame.max_force_eV_per_A, summary.max_force_eV_per_A, rel_tol=_FORCE_REL_TOL, abs_tol=_ABS_TOL
        ):
            raise ValueError("extxyz max force differs from manifest")
        if (frame.stress_eV_per_A3 is not None) != summary.has_stress:
            raise ValueError("extxyz stress presence differs from manifest")
        if frame.stress_eV_per_A3 is not None:
            if len(frame.stress_eV_per_A3) != 9:
                raise ValueError("extxyz stress length invalid")
            for a, b in ((1, 3), (2, 6), (5, 7)):
                if not math.isclose(
                    frame.stress_eV_per_A3[a], frame.stress_eV_per_A3[b], rel_tol=_REL_TOL, abs_tol=_ABS_TOL
                ):
                    raise ValueError("extxyz stress tensor is not symmetric")
        if gates.max_force_eV_per_A is not None and frame.max_force_eV_per_A > gates.max_force_eV_per_A:
            raise ValueError("extxyz frame exceeds max_force_eV_per_A gate")
        if gates.min_energy_eV is not None and frame.energy_eV < gates.min_energy_eV:
            raise ValueError("extxyz frame violates min_energy_eV gate")
        if gates.max_energy_eV is not None and frame.energy_eV > gates.max_energy_eV:
            raise ValueError("extxyz frame violates max_energy_eV gate")
        if gates.require_valid_stress and frame.stress_eV_per_A3 is None:
            raise ValueError("extxyz frame missing required stress")
        if gates.min_magnetization_muB is not None or gates.max_magnetization_muB is not None:
            if frame.total_magnetization_muB is None:
                raise ValueError("extxyz frame missing required magnetization")
            if gates.min_magnetization_muB is not None and frame.total_magnetization_muB < gates.min_magnetization_muB:
                raise ValueError("extxyz frame violates min_magnetization_muB gate")
            if gates.max_magnetization_muB is not None and frame.total_magnetization_muB > gates.max_magnetization_muB:
                raise ValueError("extxyz frame violates max_magnetization_muB gate")


def _matrix_close(left: list[list[float]], right: list[list[float]]) -> bool:
    return all(
        math.isclose(a, b, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
        for lr, rr in zip(left, right, strict=True)
        for a, b in zip(lr, rr, strict=True)
    )


def compare_extxyz_frames(expected: list[ExtxyzFrame], actual: list[ExtxyzFrame]) -> bool:
    """Compare expected and reparsed Extended XYZ frames strictly."""
    if len(expected) != len(actual):
        return False
    for left, right in zip(expected, actual, strict=True):
        if (
            left.frame_index != right.frame_index
            or left.ionic_step != right.ionic_step
            or left.elements != right.elements
            or not math.isclose(left.energy_eV, right.energy_eV, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
            or not math.isclose(left.max_force_eV_per_A, right.max_force_eV_per_A, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
            or not _matrix_close(left.lattice_A, right.lattice_A)
            or not _matrix_close(left.positions_A, right.positions_A)
            or not _matrix_close(left.forces_eV_per_A, right.forces_eV_per_A)
        ):
            return False
        if (left.stress_eV_per_A3 is None) != (right.stress_eV_per_A3 is None):
            return False
        if left.stress_eV_per_A3 is not None and right.stress_eV_per_A3 is not None:
            if not all(
                math.isclose(a, b, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
                for a, b in zip(left.stress_eV_per_A3, right.stress_eV_per_A3, strict=True)
            ):
                return False
        if (left.total_magnetization_muB is None) != (right.total_magnetization_muB is None):
            return False
        if left.total_magnetization_muB is not None and right.total_magnetization_muB is not None:
            if not math.isclose(
                left.total_magnetization_muB, right.total_magnetization_muB, rel_tol=_REL_TOL, abs_tol=_ABS_TOL
            ):
                return False
    return True


__all__ = [
    "ENERGY_KEYS",
    "ENERGY_QUANTITIES",
    "EXTXYZ_COLUMNS",
    "EXTXYZ_DATASET_KIND",
    "EXTXYZ_FORMAT",
    "EXTXYZ_MAX_FRAMES",
    "EXTXYZ_MAX_SITE_RECORDS",
    "EXTXYZ_SCHEMA_VERSION",
    "FORCES_KEYS",
    "KBAR_TO_EV_PER_A3",
    "PBC_VALUES",
    "REJECTION_REASONS",
    "SOURCE_LAYOUT_VERSION",
    "STRESS_KEYS",
    "ExtxyzCollection",
    "ExtxyzEvidenceV2",
    "ExtxyzFrame",
    "collect_extxyz",
    "compare_extxyz_frames",
    "parse_extxyz_bytes",
    "serialize_extxyz",
    "validate_extxyz_semantics",
]
