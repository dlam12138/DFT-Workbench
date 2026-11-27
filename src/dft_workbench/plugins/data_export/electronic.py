"""Strict V2 codec and semantic checks for electronic-analysis exports."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from ...core.models import DatasetColumn, SourceType


def _column(name: str, unit: str, meaning: str, source_type: SourceType) -> DatasetColumn:
    return DatasetColumn(name=name, unit=unit, physical_meaning=meaning, source_type=source_type)


ELECTRONIC_COLUMNS: dict[str, tuple[DatasetColumn, ...]] = {
    "electronic_structure.dos": (
        _column("energy_index", "1", "One-based sampled DOS energy index.", SourceType.READ),
        _column("energy_raw_eV", "eV", "DOSCAR energy before reference subtraction.", SourceType.READ),
        _column("energy_eV", "eV", "energy_raw_eV minus the declared E0; null when unresolved.", SourceType.COMPUTED),
        _column("spin", "1", "Source spin channel or explicit collinear sum.", SourceType.INTERPRETED),
        _column("dos_states_per_eV", "states/eV", "Total DOS per simulation cell and energy.", SourceType.READ),
        _column("integrated_states", "states", "DOSCAR integrated DOS per simulation cell.", SourceType.READ),
    ),
    "electronic_structure.pdos": (
        _column("energy_index", "1", "One-based sampled DOS energy index.", SourceType.READ),
        _column("energy_raw_eV", "eV", "DOSCAR energy before reference subtraction.", SourceType.READ),
        _column("energy_eV", "eV", "energy_raw_eV minus the declared E0; null when unresolved.", SourceType.COMPUTED),
        _column("group_id", "1", "Group key defined by the manifest analysis metadata.", SourceType.INTERPRETED),
        _column("spin", "1", "Source spin channel or explicit collinear sum.", SourceType.INTERPRETED),
        _column("pdos_states_per_eV", "states/eV", "DOSCAR orbital density summed over each selected site once.", SourceType.READ),
    ),
    "electronic_structure.bands": (
        _column("segment_index", "1", "One-based line-mode segment index.", SourceType.READ),
        _column("k_index", "1", "One-based EIGENVAL k-point index.", SourceType.READ),
        _column("kx", "fractional", "First reciprocal fractional coordinate.", SourceType.READ),
        _column("ky", "fractional", "Second reciprocal fractional coordinate.", SourceType.READ),
        _column("kz", "fractional", "Third reciprocal fractional coordinate.", SourceType.READ),
        _column("distance_inv_A", "1/angstrom", "Within-segment cumulative reciprocal distance.", SourceType.COMPUTED),
        _column("k_weight", "dimensionless", "EIGENVAL k-point weight.", SourceType.READ),
        _column("band_index", "1", "One-based EIGENVAL band index.", SourceType.READ),
        _column("spin", "1", "EIGENVAL spin channel.", SourceType.INTERPRETED),
        _column("energy_raw_eV", "eV", "EIGENVAL eigenvalue before reference subtraction.", SourceType.READ),
        _column("energy_eV", "eV", "energy_raw_eV minus the declared E0; null when unresolved.", SourceType.COMPUTED),
        _column("occupation_raw", "raw VASP occupation", "Unmodified EIGENVAL occupation field.", SourceType.READ),
        _column("projection_weight", "dimensionless", "Selected PROCAR ion/orbital weight; null when not requested.", SourceType.COMPUTED),
    ),
    "electronic_structure.d_band_center_summary": (
        _column("group_id", "1", "Group key defined by the manifest analysis metadata.", SourceType.INTERPRETED),
        _column("spin", "1", "Source spin channel or explicit collinear sum.", SourceType.INTERPRETED),
        _column("e_min_eV", "eV", "Closed lower integration bound in the selected energy reference.", SourceType.INTERPRETED),
        _column("e_max_eV", "eV", "Closed upper integration bound in the selected energy reference.", SourceType.INTERPRETED),
        _column("integral_states", "states", "Zeroth piecewise-linear spectral moment M0.", SourceType.COMPUTED),
        _column("moment_eV_states", "eV·states", "First piecewise-linear spectral moment M1.", SourceType.COMPUTED),
        _column("center_eV", "eV", "M1/M0; null when the requested d spectrum is unavailable.", SourceType.COMPUTED),
        _column("reason", "1", "Fixed reason for a null center; empty for a valid result.", SourceType.INTERPRETED),
    ),
}

DATASET_INPUTS = {
    "dos": "electronic_structure.dos",
    "pdos": "electronic_structure.pdos",
    "bands": "electronic_structure.bands",
    "d_band_center_summary": "electronic_structure.d_band_center_summary",
}

ANALYSIS_COMMANDS = {
    "dos": "electronic_structure.dos",
    "pdos": "electronic_structure.dos",
    "bands": "electronic_structure.bands",
    "d_band_center_summary": "electronic_structure.d_band_center",
}

ELECTRONIC_SOURCE_ROLES = {
    "DOSCAR", "EIGENVAL", "PROCAR", "KPOINTS", "POSCAR", "INCAR", "OUTCAR", "vasprun.xml",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


class ElectronicReferenceSource(StrictModel):
    relative_path: StrictStr = Field(min_length=1, max_length=512)
    role: StrictStr = Field(min_length=1, max_length=32)
    size_bytes: StrictInt = Field(ge=0)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")


class ElectronicObservation(StrictModel):
    energy_eV: StrictFloat
    resolution_eV: StrictFloat | None = None
    role: StrictStr = Field(min_length=1, max_length=32)
    relative_path: StrictStr | None = Field(default=None, max_length=512)
    sha256: StrictStr | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ElectronicReference(StrictModel):
    mode: Literal["file", "calculation_fermi", "scf_fermi"]
    value_eV: StrictFloat | None
    relative_to_fermi: StrictBool
    formula: Literal["energy_eV = energy_raw_eV - E0"]
    source: ElectronicReferenceSource | None = None
    observations: list[ElectronicObservation] = Field(max_length=32)
    reason: StrictStr | None = Field(default=None, max_length=64)
    fermi_observation_reason: StrictStr | None = Field(default=None, max_length=64)
    scf_path: StrictStr | None = Field(default=None, max_length=512)
    compatibility: dict[Literal["status", "reason"], StrictStr | None] | None = None

    @field_validator("value_eV", mode="before")
    @classmethod
    def _finite_reference(cls, value: Any) -> Any:
        if value is not None and (type(value) not in {int, float} or not math.isfinite(value)):
            raise ValueError("invalid reference value")
        return None if value is None else float(value)


class ElectronicSelection(StrictModel):
    kind: Literal["dos", "pdos", "bands", "d_band_center_summary", "band_gap"]
    workspace_id: StrictStr = Field(min_length=1, max_length=64)
    calculation_path: StrictStr = Field(min_length=1, max_length=512)
    energy_reference: Literal["file", "calculation_fermi", "scf_fermi"] | None = None
    scf_path: StrictStr | None = Field(default=None, max_length=512)
    spin: Literal["channels", "up", "down", "sum"] | None = None
    group_by: Literal["selection", "element", "atom", "orbital"] | None = None
    elements: list[StrictStr] | None = Field(default=None, max_length=16)
    atom_indices: list[StrictInt] | None = Field(default=None, max_length=128)
    orbitals: list[StrictStr] | None = Field(default=None, max_length=16)
    e_min: StrictFloat | None = None
    e_max: StrictFloat | None = None
    with_projections: StrictBool | None = None
    k_first: StrictInt | None = None
    k_last: StrictInt | None = None
    band_first: StrictInt | None = None
    band_last: StrictInt | None = None
    occupation_policy: Literal["majority_v1"] | None = None


class ElectronicGroup(StrictModel):
    group_id: StrictStr = Field(pattern=r"^g[0-9]{4}$")
    group_by: Literal["selection", "element", "atom", "orbital"]
    element: StrictStr | None = Field(default=None, max_length=2)
    atom_indices: list[StrictInt] = Field(max_length=128)
    orbitals: list[StrictStr] = Field(max_length=16)
    weighting: Literal["each_selected_site_once", "ion_projection_sum"]
    missing_orbitals: list[StrictStr] = Field(default_factory=list, max_length=16)


class ElectronicEndpoint(StrictModel):
    coordinates: list[StrictFloat] = Field(min_length=3, max_length=3)
    label: StrictStr = Field(max_length=128)


class ElectronicSegment(StrictModel):
    segment_index: StrictInt = Field(ge=1, le=256)
    start: ElectronicEndpoint
    end: ElectronicEndpoint
    points: StrictInt = Field(ge=2, le=50000)
    k_first: StrictInt = Field(ge=1, le=50000)
    k_last: StrictInt = Field(ge=1, le=50000)


class ElectronicSegmentCoverage(StrictModel):
    segment_index: StrictInt = Field(ge=1, le=256)
    k_first: StrictInt = Field(ge=1, le=50000)
    k_last: StrictInt = Field(ge=1, le=50000)
    band_first: StrictInt = Field(ge=1, le=8192)
    band_last: StrictInt = Field(ge=1, le=8192)


class ElectronicCoverage(StrictModel):
    row_count: StrictInt = Field(ge=0, le=50000)
    energy_index_first: StrictInt | None = Field(default=None, ge=1, le=200000)
    energy_index_last: StrictInt | None = Field(default=None, ge=1, le=200000)
    energy_index_count: StrictInt | None = Field(default=None, ge=1, le=200000)
    group_ids: list[StrictStr] = Field(max_length=64)
    spin_channels: list[Literal["sum", "up", "down"]] = Field(min_length=1, max_length=2)
    band_first: StrictInt | None = Field(default=None, ge=1, le=8192)
    band_last: StrictInt | None = Field(default=None, ge=1, le=8192)
    segment_ranges: list[ElectronicSegmentCoverage] = Field(default_factory=list, max_length=256)


class ElectronicTolerances(StrictModel):
    numeric_abs: StrictFloat
    numeric_rel: StrictFloat
    energy_degeneracy_eV: StrictFloat
    k_degeneracy_fractional: StrictFloat

    @field_validator("numeric_abs", "numeric_rel", mode="before")
    @classmethod
    def _numeric_tolerance(cls, value: Any) -> float:
        if type(value) not in {int, float} or not math.isfinite(value) or value != 1e-12:
            raise ValueError("unsupported numeric tolerance")
        return float(value)


class ElectronicAnalysisV2(StrictModel):
    analysis_version: Literal["electronic-structure-v1"]
    native_layout_version: Literal["vasp-electronic-native-v1"]
    dataset_id: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    dataset: Literal["dos", "pdos", "bands", "d_band_center_summary", "band_gap"]
    workspace_id: StrictStr = Field(min_length=1, max_length=64)
    calculation_path: StrictStr = Field(min_length=1, max_length=512)
    energy_reference: ElectronicReference
    selection: ElectronicSelection
    units: dict[StrictStr, StrictStr]
    normalization: Literal[
        "doscar_cells_v1", "doscar_selected_sites_sum_v1", "eigenval_unweighted_states_v1", "majority_v1"
    ]
    orbital_layout: list[StrictStr] = Field(max_length=16)
    spin_channels: list[Literal["sum", "up", "down"]] = Field(max_length=2)
    groups: list[ElectronicGroup] = Field(max_length=64)
    segments: list[ElectronicSegment] = Field(max_length=256)
    method: Literal["doscar_sum_v1", "piecewise_linear_moments_v1", "eigenval_line_path_v1", "procar_projection_v1", "majority_v1"]
    tolerances: ElectronicTolerances
    row_coverage: ElectronicCoverage
    scientific_status: Literal["ok", "partial", "unknown"]
    reasons: list[StrictStr] = Field(max_length=128)
    row_count: StrictInt = Field(ge=0, le=50000)

    @model_validator(mode="after")
    def _consistent_metadata(self) -> ElectronicAnalysisV2:
        if self.row_count != self.row_coverage.row_count:
            raise ValueError("analysis row counts differ")
        if self.selection.workspace_id != self.workspace_id or self.selection.calculation_path != self.calculation_path:
            raise ValueError("analysis selection identity differs")
        if self.selection.kind != self.dataset:
            raise ValueError("analysis selection kind differs")
        expected_normalization = {
            "dos": "doscar_cells_v1", "pdos": "doscar_selected_sites_sum_v1",
            "bands": "eigenval_unweighted_states_v1", "d_band_center_summary": "doscar_selected_sites_sum_v1",
            "band_gap": "majority_v1",
        }[self.dataset]
        if self.normalization != expected_normalization:
            raise ValueError("analysis normalization differs")
        expected_orbitals = sorted({orbital for group in self.groups for orbital in group.orbitals})
        if self.orbital_layout != expected_orbitals:
            raise ValueError("analysis orbital layout differs from groups")
        if self.dataset != "band_gap":
            columns = ELECTRONIC_COLUMNS["electronic_structure." + self.dataset]
            if self.units != {item.name: item.unit for item in columns}:
                raise ValueError("analysis units differ from fixed columns")
        if self.dataset in {"pdos", "bands", "d_band_center_summary"}:
            ids = [item.group_id for item in self.groups]
            if len(ids) != len(set(ids)):
                raise ValueError("duplicate analysis group")
            if self.dataset in {"pdos", "d_band_center_summary"} and set(ids) != set(self.row_coverage.group_ids):
                raise ValueError("group coverage differs")
        elif self.groups:
            raise ValueError("total DOS cannot declare groups")
        if self.dataset == "bands":
            if not self.segments or self.row_coverage.band_first is None or self.row_coverage.band_last is None:
                raise ValueError("band path coverage is incomplete")
        elif self.row_coverage.segment_ranges:
            raise ValueError("non-band dataset has segment coverage")
        return self


def _exact_int(value: Any, *, minimum: int = 0, maximum: int = 2**31 - 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid integer field")
    return value


def _finite(value: Any, *, nullable: bool = False) -> float | None:
    if value is None and nullable:
        return None
    if type(value) not in {int, float} or not math.isfinite(value):
        raise ValueError("invalid numeric field")
    return float(value)


def validate_electronic_rows(kind: str, rows: Any) -> list[dict[str, Any]]:
    if kind not in ELECTRONIC_COLUMNS or type(rows) is not list or not rows or len(rows) > 50_000:
        raise ValueError("invalid electronic rows")
    names = [column.name for column in ELECTRONIC_COLUMNS[kind]]
    result: list[dict[str, Any]] = []
    for source in rows:
        if type(source) is not dict or set(source) != set(names):
            raise ValueError("invalid electronic row keys")
        row: dict[str, Any] = {}
        for name in names:
            value = source[name]
            if name in {"energy_index", "segment_index", "k_index", "band_index"}:
                row[name] = _exact_int(value, minimum=1, maximum=200_000 if name == "energy_index" else 50_000 if name in {"k_index", "segment_index"} else 8192)
            elif name == "group_id":
                if type(value) is not str or re.fullmatch(r"g[0-9]{4}", value) is None:
                    raise ValueError("invalid group id")
                row[name] = value
            elif name in {"spin", "reason"}:
                if name == "spin":
                    if value not in {"sum", "up", "down"} or type(value) is not str:
                        raise ValueError("invalid spin")
                elif value is not None and (type(value) is not str or value not in {"zero_weight", "missing_d_orbitals", "negative_density"}):
                    raise ValueError("invalid center reason")
                row[name] = value
            elif name in {"energy_eV", "projection_weight", "integral_states", "moment_eV_states", "center_eV", "dos_states_per_eV", "integrated_states", "pdos_states_per_eV"}:
                row[name] = _finite(value, nullable=name in {"energy_eV", "projection_weight", "integral_states", "moment_eV_states", "center_eV", "pdos_states_per_eV"})
            elif name == "energy_raw_eV" or name in {"e_min_eV", "e_max_eV", "kx", "ky", "kz", "distance_inv_A", "k_weight", "occupation_raw"}:
                row[name] = _finite(value)
            else:
                raise ValueError("unhandled electronic field")
        result.append(row)
    return result


def _expected_row_keys(kind: str, analysis: ElectronicAnalysisV2) -> list[tuple[Any, ...]]:
    coverage = analysis.row_coverage
    spins = coverage.spin_channels
    if kind == "electronic_structure.dos":
        if coverage.energy_index_first is None or coverage.energy_index_last is None or coverage.energy_index_count is None:
            raise ValueError("DOS coverage range is missing")
        indices = list(range(coverage.energy_index_first, coverage.energy_index_last + 1))
        if len(indices) != coverage.energy_index_count:
            raise ValueError("DOS coverage is not contiguous")
        return [(index, spin) for index in indices for spin in spins]
    elif kind == "electronic_structure.pdos":
        if coverage.energy_index_first is None or coverage.energy_index_last is None or coverage.energy_index_count is None:
            raise ValueError("PDOS coverage range is missing")
        indices = list(range(coverage.energy_index_first, coverage.energy_index_last + 1))
        if len(indices) != coverage.energy_index_count:
            raise ValueError("PDOS coverage is not contiguous")
        return [(index, group_id, spin) for index in indices for group_id in coverage.group_ids for spin in spins]
    elif kind == "electronic_structure.bands":
        if coverage.band_first is None or coverage.band_last is None:
            raise ValueError("band coverage range is missing")
        return [
            (segment.segment_index, k_index, band, spin)
            for segment in coverage.segment_ranges
            for k_index in range(segment.k_first, segment.k_last + 1)
            for band in range(segment.band_first, segment.band_last + 1)
            for spin in spins
        ]
    elif kind == "electronic_structure.d_band_center_summary":
        return [(group_id, spin) for group_id in coverage.group_ids for spin in spins]
    raise ValueError("unknown electronic dataset")


def validate_electronic_semantics(kind: str, rows: list[dict[str, Any]], analysis_raw: Any) -> list[dict[str, Any]]:
    analysis = analysis_raw if isinstance(analysis_raw, ElectronicAnalysisV2) else ElectronicAnalysisV2.model_validate(analysis_raw)
    expected_dataset = kind.removeprefix("electronic_structure.")
    if analysis.dataset != expected_dataset:
        raise ValueError("analysis dataset does not match kind")
    normalized = validate_electronic_rows(kind, rows)
    if len(normalized) != analysis.row_count:
        raise ValueError("analysis row count differs")
    if kind == "electronic_structure.dos":
        keys = [(row["energy_index"], row["spin"]) for row in normalized]
    elif kind == "electronic_structure.pdos":
        keys = [(row["energy_index"], row["group_id"], row["spin"]) for row in normalized]
    elif kind == "electronic_structure.bands":
        keys = [(row["segment_index"], row["k_index"], row["band_index"], row["spin"]) for row in normalized]
    else:
        keys = [(row["group_id"], row["spin"]) for row in normalized]
    expected = _expected_row_keys(kind, analysis)
    if len(keys) != len(set(keys)) or keys != expected:
        raise ValueError("electronic row keys do not exactly cover the declared analysis")

    for row in normalized:
        if "energy_raw_eV" in row:
            zero = analysis.energy_reference.value_eV
            target = None if zero is None else row["energy_raw_eV"] - zero
            observed = row["energy_eV"]
            if target is None:
                if observed is not None:
                    raise ValueError("shifted energy must be null without E0")
            elif observed is None or not math.isclose(observed, target, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError("energy reference relation differs")
            low, high = analysis.selection.e_min, analysis.selection.e_max
            if low is not None and observed is not None and not low <= observed <= high:
                raise ValueError("energy lies outside selected window")

    if kind == "electronic_structure.dos":
        pass
    elif kind == "electronic_structure.pdos":
        group_ids = {item.group_id for item in analysis.groups}
        if any(row["group_id"] not in group_ids for row in normalized):
            raise ValueError("PDOS row references an unknown group")
    elif kind == "electronic_structure.bands":
        segment_ids = {item.segment_index for item in analysis.segments}
        for row in normalized:
            if row["segment_index"] not in segment_ids:
                raise ValueError("band row references an unknown segment")
            segment = next(item for item in analysis.segments if item.segment_index == row["segment_index"])
            coverage = next(item for item in analysis.row_coverage.segment_ranges if item.segment_index == row["segment_index"])
            if not coverage.k_first <= row["k_index"] <= coverage.k_last or not segment.k_first <= row["k_index"] <= segment.k_last:
                raise ValueError("band row k index is outside its segment")
        if analysis.selection.with_projections is False and any(row["projection_weight"] is not None for row in normalized):
            raise ValueError("unrequested projections are present")
        if analysis.selection.with_projections is True and any(row["projection_weight"] is None for row in normalized):
            raise ValueError("requested projection is missing")
    elif kind == "electronic_structure.d_band_center_summary":
        group_ids = {item.group_id for item in analysis.groups}
        low, high = analysis.selection.e_min, analysis.selection.e_max
        if low is None or high is None or low >= high:
            raise ValueError("d-band window is invalid")
        for row in normalized:
            if row["group_id"] not in group_ids or row["e_min_eV"] != low or row["e_max_eV"] != high:
                raise ValueError("d-band row group or window differs")
            m0, m1, center, reason = (row["integral_states"], row["moment_eV_states"], row["center_eV"], row["reason"])
            if center is None:
                if reason not in {"zero_weight", "missing_d_orbitals", "negative_density"}:
                    raise ValueError("null center has no fixed reason")
                if reason == "zero_weight" and m0 != 0.0:
                    raise ValueError("zero-weight center has nonzero M0")
            else:
                if reason is not None or m0 is None or m1 is None or m0 <= 0.0:
                    raise ValueError("valid center has invalid moments")
                expected_center = m1 / m0
                propagated = 1e-12 + 8.0 * math.ulp(max(abs(expected_center), 1.0))
                if not math.isfinite(expected_center) or not math.isclose(center, expected_center, rel_tol=1e-12, abs_tol=propagated):
                    raise ValueError("d-band center is not M1/M0")
    else:
        raise ValueError("unsupported electronic dataset kind")
    return normalized


def parse_electronic_data(data: bytes, fmt: str, kind: str, columns: tuple[DatasetColumn, ...] | list[Any]) -> list[dict[str, Any]]:
    import csv
    import io
    import json

    if kind not in ELECTRONIC_COLUMNS or fmt not in {"csv", "json"}:
        raise ValueError("unsupported electronic data format")
    expected_columns = [item.model_dump(mode="json") for item in ELECTRONIC_COLUMNS[kind]]
    provided_columns = [item.model_dump(mode="json") if isinstance(item, DatasetColumn) else item.model_dump(mode="json") if hasattr(item, "model_dump") else item for item in columns]
    if provided_columns != expected_columns:
        raise ValueError("electronic column schema mismatch")
    names = [item["name"] for item in expected_columns]
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(data.decode("utf-8", errors="strict"), newline=""))
        if reader.fieldnames != names:
            raise ValueError("CSV columns mismatch")
        raw_rows = []
        integer_names = {"energy_index", "segment_index", "k_index", "band_index"}
        for source in reader:
            if source is None or set(source) != set(names) or None in source:
                raise ValueError("CSV row shape mismatch")
            row: dict[str, Any] = {}
            for name in names:
                value = source[name]
                if name in integer_names:
                    if re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None:
                        raise ValueError("invalid integer cell")
                    row[name] = int(value)
                elif name in {"spin", "group_id", "reason"}:
                    row[name] = value or None
                elif value == "" and name in {"energy_eV", "projection_weight", "integral_states", "moment_eV_states", "center_eV", "pdos_states_per_eV"}:
                    row[name] = None
                else:
                    number = float(value)
                    if not math.isfinite(number):
                        raise ValueError("non-finite numeric cell")
                    row[name] = number
            raw_rows.append(row)
        return validate_electronic_rows(kind, raw_rows)

    def reject_constant(_value: str) -> None:
        raise ValueError("non-finite JSON number")

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result

    payload = json.loads(data.decode("utf-8", errors="strict"), parse_constant=reject_constant, object_pairs_hook=no_duplicates)
    if (type(payload) is not dict or set(payload) != {"schema_version", "dataset_kind", "columns", "rows"}
            or payload["schema_version"] != "1.0" or payload["dataset_kind"] != kind
            or payload["columns"] != expected_columns or type(payload["rows"]) is not list):
        raise ValueError("JSON electronic dataset shape mismatch")
    return validate_electronic_rows(kind, payload["rows"])


__all__ = [
    "ANALYSIS_COMMANDS", "DATASET_INPUTS", "ELECTRONIC_COLUMNS", "ELECTRONIC_SOURCE_ROLES", "ElectronicAnalysisV2",
    "parse_electronic_data", "validate_electronic_rows", "validate_electronic_semantics",
]
