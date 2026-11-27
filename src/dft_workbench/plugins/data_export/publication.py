"""Strict, recoverable publication for Data Export artifacts."""

from __future__ import annotations

import csv
import errno
import hashlib
import io
import json
import math
import os
import re
import secrets
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import DatasetColumn, DatasetManifest, SourceType, Status
from ...core.security import canonical_path, is_within, resolve_output_path, resolve_within, safe_relative_path
from .electronic import (
    ELECTRONIC_COLUMNS,
    ELECTRONIC_SOURCE_ROLES,
    ElectronicAnalysisV2,
    parse_electronic_data,
    validate_electronic_rows,
    validate_electronic_semantics,
)

_PROTOCOL = "manifest-last-no-replace-v1"
_REL_TOL = 1e-12
_ABS_TOL = 1e-12
_ELECTRONIC_MANIFEST_LIMIT = 192 * 1024
_DEFAULT_MAX_FILE_SIZE_BYTES = 512 * 1024 * 1024
_MANIFEST_READ_CHUNK = 64 * 1024
_JSON_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_SOURCE_ROLES = frozenset({"OUTCAR", "OSZICAR", "vasprun.xml", *ELECTRONIC_SOURCE_ROLES})
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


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


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


class _ColumnV2(_StrictModel):
    name: StrictStr
    unit: StrictStr
    physical_meaning: StrictStr
    source_type: Literal["read", "computed", "interpreted"]


class _SourceV2(_StrictModel):
    relative_path: StrictStr = Field(min_length=1, max_length=512)
    role: Literal["OUTCAR", "OSZICAR", "vasprun.xml", "DOSCAR", "EIGENVAL", "PROCAR", "KPOINTS", "POSCAR", "INCAR"]
    size_bytes: StrictInt = Field(ge=0)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("relative_path")
    @classmethod
    def _safe_relative_source(cls, value: str) -> str:
        try:
            safe = safe_relative_path(value)
        except WorkbenchError:
            raise ValueError("invalid relative source path") from None
        if safe.as_posix() != value.replace("\\", "/"):
            raise ValueError("non-canonical relative source path")
        return value

    @model_validator(mode="after")
    def _role_matches_name(self) -> _SourceV2:
        if Path(self.relative_path.replace("\\", "/")).name.casefold() != self.role.casefold():
            raise ValueError("source role does not match filename")
        return self


class _OutputV2(_StrictModel):
    relative_path: StrictStr = Field(min_length=1, max_length=512)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: StrictInt = Field(ge=0)


class _StagedReadbackV2(_StrictModel):
    format: Literal["csv", "json"]
    row_count: StrictInt = Field(gt=0)
    columns: list[StrictStr] = Field(min_length=1, max_length=16)
    rel_tol: float
    abs_tol: float
    size_bytes: StrictInt = Field(ge=0)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("rel_tol", "abs_tol", mode="before")
    @classmethod
    def _fixed_tolerance(cls, value: Any) -> float:
        if type(value) is not float or value != _REL_TOL:
            raise ValueError("unsupported tolerance")
        return value


class DatasetManifestV2(_StrictModel):
    schema_version: Literal["2.0"]
    workbench_version: StrictStr = Field(min_length=1, max_length=64)
    created_at: StrictStr = Field(min_length=20, max_length=64)
    plugin_name: Literal["data_export"]
    plugin_version: Literal["0.1.0"]
    parser_name: Literal["vasp"]
    parser_version: Literal["0.1.0", "vasp-electronic-native-v1"]
    dataset_kind: Literal[
        "vasp.ionic_energy", "vasp.scf_energy", "vasp.force_summary",
        "electronic_structure.dos", "electronic_structure.pdos",
        "electronic_structure.bands", "electronic_structure.d_band_center_summary",
    ]
    status: Literal["ok", "partial"]
    columns: list[_ColumnV2] = Field(min_length=1, max_length=16)
    source_files: list[_SourceV2] = Field(min_length=1, max_length=32)
    assumptions: list[StrictStr] = Field(max_length=128)
    warnings: list[StrictStr] = Field(max_length=128)
    output_files: list[_OutputV2] = Field(min_length=1, max_length=1)
    operation_id: StrictStr = Field(pattern=r"^[0-9a-f]{32}$")
    publication_protocol: Literal["manifest-last-no-replace-v1"]
    publication_state: Literal["committed"]
    format: Literal["csv", "json"]
    staged_numeric_readback: _StagedReadbackV2
    analysis: ElectronicAnalysisV2 | None = None

    @field_validator("created_at")
    @classmethod
    def _utc_timestamp(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("invalid timestamp") from None
        if parsed.tzinfo is None or parsed.utcoffset() is None or parsed.utcoffset().total_seconds() != 0:
            raise ValueError("timestamp must be UTC")
        return value

    @model_validator(mode="after")
    def _consistent_readback(self) -> DatasetManifestV2:
        facts = self.staged_numeric_readback
        output = self.output_files[0]
        names = [item.name for item in self.columns]
        if facts.format != self.format or facts.columns != names:
            raise ValueError("readback columns or format differ")
        if facts.size_bytes != output.size_bytes or facts.sha256 != output.sha256:
            raise ValueError("readback digest differs from output")
        if self.dataset_kind.startswith("electronic_structure."):
            if self.parser_version != "vasp-electronic-native-v1" or self.analysis is None:
                raise ValueError("electronic manifest lacks strict analysis metadata")
            if self.analysis.dataset != self.dataset_kind.removeprefix("electronic_structure."):
                raise ValueError("electronic analysis kind differs")
            if any(item.role not in ELECTRONIC_SOURCE_ROLES for item in self.source_files):
                raise ValueError("electronic manifest contains a disallowed source role")
            roles = {item.role for item in self.source_files}
            required = {
                "electronic_structure.dos": {"DOSCAR"},
                "electronic_structure.pdos": {"DOSCAR", "POSCAR"},
                "electronic_structure.bands": {"EIGENVAL", "KPOINTS", "POSCAR"},
                "electronic_structure.d_band_center_summary": {"DOSCAR", "POSCAR"},
            }[self.dataset_kind]
            if not required.issubset(roles):
                raise ValueError("electronic manifest lacks required source roles")
            if self.dataset_kind == "electronic_structure.bands":
                if self.analysis.selection.with_projections and "PROCAR" not in roles:
                    raise ValueError("projected bands lack PROCAR source")
                if not self.analysis.selection.with_projections and "PROCAR" in roles:
                    raise ValueError("unprojected bands list PROCAR")
            if [item.model_dump(mode="json") for item in self.columns] != [
                item.model_dump(mode="json") for item in ELECTRONIC_COLUMNS[self.dataset_kind]
            ]:
                raise ValueError("electronic column schema differs")
        else:
            if self.parser_version != "0.1.0" or self.analysis is not None:
                raise ValueError("P0 V2 manifest has electronic metadata")
            if any(item.role not in {"OUTCAR", "OSZICAR", "vasprun.xml"} for item in self.source_files):
                raise ValueError("P0 manifest contains a disallowed source role")
        return self


@dataclass(frozen=True)
class SourceRecord:
    relative_path: str
    role: str
    size_bytes: int
    sha256: str

    def model_dump(self) -> dict[str, Any]:
        return {
            "relative_path": self.relative_path,
            "role": self.role,            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class PublicationOutcome:
    operation_id: str
    data_relative_path: str
    manifest_relative_path: str
    data_sha256: str
    manifest_sha256: str
    manifest: dict[str, Any]
    row_count: int
    cleanup_outcome: str
    residuals: list[dict[str, Any]]


@dataclass(frozen=True)
class ValidationOutcome:
    status: Status
    data: dict[str, Any]
    warnings: list[str]


@dataclass
class _OwnedObject:
    path: Path
    relative_path: str
    device: int
    inode: int
    birth_ns: int | None
    size_bytes: int
    sha256: str | None
    directory: bool = False

    @classmethod
    def capture_open_file(
        cls,
        root: Path,
        path: Path,
        handle: Any,
        *,
        digest: str | None = None,
    ) -> _OwnedObject:
        info = os.fstat(handle.fileno())
        if not info.st_ino or not stat.S_ISREG(info.st_mode):
            raise OSError("open file identity unavailable")
        return cls(
            path,
            path.relative_to(root).as_posix(),
            info.st_dev,
            info.st_ino,
            getattr(info, "st_birthtime_ns", None),
            info.st_size,
            digest,
            False,
        )

    @classmethod
    def capture(
        cls,
        root: Path,
        path: Path,
        *,
        digest: str | None = None,
        directory: bool = False,
        relative_path: str | None = None,
    ) -> _OwnedObject:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not info.st_ino:
            raise OSError("object identity unavailable")
        if directory and not stat.S_ISDIR(info.st_mode):
            raise OSError("not a directory")
        if not directory and not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        return cls(
            path,
            relative_path if relative_path is not None else path.relative_to(root).as_posix(),
            info.st_dev,
            info.st_ino,
            getattr(info, "st_birthtime_ns", None),
            info.st_size if not directory else 0,
            digest,
            directory,
        )

    def identity(self) -> tuple[int, int, int | None]:
        return self.device, self.inode, self.birth_ns

    def matches(self) -> bool:
        try:
            before = self.path.lstat()
            if stat.S_ISLNK(before.st_mode):
                return False
            if (before.st_dev, before.st_ino, getattr(before, "st_birthtime_ns", None)) != self.identity():
                return False
            if self.directory:
                return stat.S_ISDIR(before.st_mode)
            if not stat.S_ISREG(before.st_mode) or before.st_size != self.size_bytes:
                return False
            if self.sha256 is not None and _hash_file(self.path) != self.sha256:
                return False
            after = self.path.lstat()
            return (
                (after.st_dev, after.st_ino, getattr(after, "st_birthtime_ns", None)) == self.identity()
                and after.st_size == self.size_bytes
            )
        except OSError:
            return False

    def journal_value(self) -> dict[str, Any]:
        return {
            "path": self.relative_path,
            "device": self.device,
            "inode": self.inode,
            "birth_ns": self.birth_ns,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "directory": self.directory,
        }


@dataclass
class _Operation:
    output_root: Path
    operation_id: str
    data_relative_path: str
    manifest_relative_path: str
    data_path: Path
    manifest_path: Path
    stage_dir: Path
    journal_path: Path
    stage_dir_record: _OwnedObject | None = None
    journal_record: _OwnedObject | None = None
    data_stage_record: _OwnedObject | None = None
    manifest_stage_record: _OwnedObject | None = None
    data_published: bool = False
    manifest_published: bool = False
    phase: str = "preflight"
    publication_state: str = "staging"


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def validate_source_records(value: Any) -> list[SourceRecord]:
    if type(value) is not list or not value or len(value) > 32:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is missing or malformed.")
    records: list[SourceRecord] = []
    seen: set[str] = set()
    keys = {"relative_path", "role", "size_bytes", "sha256"}
    for item in value:
        if type(item) is not dict or set(item) != keys:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is missing or malformed.")
        relative, role, size, digest = (
            item["relative_path"], item["role"], item["size_bytes"], item["sha256"]
        )
        if (
            type(relative) is not str or not relative or len(relative) > 512
            or type(role) is not str or role not in _ALLOWED_SOURCE_ROLES
            or type(size) is not int or size < 0
            or type(digest) is not str or _SHA_RE.fullmatch(digest) is None
        ):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is missing or malformed.")
        try:
            safe = safe_relative_path(relative)
        except WorkbenchError:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is invalid.") from None
        if safe.as_posix() != relative.replace("\\", "/") or safe.name.casefold() != role.casefold():
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is invalid.")
        folded = safe.as_posix().casefold()
        if folded in seen:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is duplicated.")
        seen.add(folded)
        records.append(SourceRecord(relative, role, size, digest))
    return records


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


def _windows_component(component: str) -> None:
    if component.endswith((".", " ")) or any(char in component for char in '<>:"|?*'):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path has a Windows alias component.")
    if component.split(".", 1)[0].casefold() in _WINDOWS_RESERVED:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path uses a reserved Windows name.")


def _validate_relative_output(value: str) -> Path:
    if type(value) is not str or not value or len(value) > 512 or value != value.strip():
        raise WorkbenchError(ErrorCode.PATH_INVALID, "A valid relative output path is required.")
    raw_parts = re.split(r"[\\/]", value)
    if any(not part for part in raw_parts):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path components are invalid.")
    for part in raw_parts:
        _windows_component(part)
    try:
        return safe_relative_path(value)
    except WorkbenchError:
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Output path is invalid.") from None


def _is_link(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _reject_root_links(root: Path) -> None:
    current = root.absolute()
    for item in (current, *current.parents):
        if _is_link(item):
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The output root contains a linked path.")


def _reject_link_chain(root: Path, relative: Path) -> None:
    if _is_link(root):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The output root is a link.")
    current = root
    for part in relative.parts:
        current = current / part
        if _is_link(current):
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Output paths through links are not accepted.")


def _check_case_alias(root: Path, relative: Path) -> None:
    current = root
    for part in relative.parts:
        if current.is_dir():
            try:
                matches = [entry for entry in current.iterdir() if entry.name.casefold() == part.casefold()]
            except OSError:
                raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect the output directory.") from None
            if matches and all(entry.name != part for entry in matches):
                raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An equivalent output path already exists.")
        current /= part


def _candidate(root: Path, relative: Path) -> Path:
    _reject_link_chain(root, relative)
    _check_case_alias(root, relative)
    target = resolve_output_path(root, relative.as_posix(), overwrite=True)
    if not is_within(root, target) or not is_within(root, target.parent):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output path escapes the configured output root.")
    _reject_link_chain(root, relative)
    return target


def _preflight_targets(output_root: Path, data_relative: str) -> tuple[Path, str, str, Path]:
    _reject_root_links(output_root)
    root = canonical_path(output_root)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not prepare the output root.") from None
    if not root.is_dir() or _is_link(root):
        raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "The output root is unavailable or linked.")
    data_parts = _validate_relative_output(data_relative)
    manifest_parts = _validate_relative_output(f"{data_parts.as_posix()}.manifest.json")
    data_target = None
    manifest_target = None
    data_error = None
    manifest_error = None
    try:
        data_target = _candidate(root, data_parts)
    except WorkbenchError as exc:
        data_error = exc
    try:
        manifest_target = _candidate(root, manifest_parts)
    except WorkbenchError as exc:
        manifest_error = exc
    if data_error is not None:
        raise data_error
    if manifest_error is not None:
        raise manifest_error
    assert data_target is not None and manifest_target is not None
    if str(data_target).casefold() == str(manifest_target).casefold():
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Data and manifest paths collide.")
    occupied: list[Path] = []
    for target in (data_target, manifest_target):
        if os.path.lexists(target):
            info = target.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Output paths through links are not accepted.")
            if not stat.S_ISREG(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Output target is not a regular file.")
            occupied.append(target)
    if occupied:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target already exists.")
    return data_target, data_parts.as_posix(), manifest_parts.as_posix(), manifest_target


def _guard_parent(root: Path, relative: str, target: Path) -> None:
    parts = _validate_relative_output(relative)
    _reject_link_chain(root, parts.parent)
    if not is_within(root, target.parent) or canonical_path(target.parent) != target.parent:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Output parent changed during publication.")


def _serialize_data(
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
        "dataset_kind": series_name if series_name in ELECTRONIC_COLUMNS else f"vasp.{series_name}",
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


def _write_all(handle: Any, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = handle.write(view)
        if type(written) is not int or written <= 0:
            raise OSError(errno.ENOSPC, "short write")
        view = view[written:]


def _flush_stage(handle: Any) -> None:
    handle.flush()


def _fsync_stage(handle: Any) -> None:
    os.fsync(handle.fileno())


def _close_stage(handle: Any) -> None:
    handle.close()


def _close_journal(handle: Any) -> None:
    handle.close()


def _flush_journal(handle: Any) -> None:
    handle.flush()


def _fsync_journal(handle: Any) -> None:
    os.fsync(handle.fileno())


def _finish_open_file_record(record: _OwnedObject, handle: Any, content: bytes) -> None:
    info = os.fstat(handle.fileno())
    identity = (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None))
    if identity != record.identity() or not stat.S_ISREG(info.st_mode) or info.st_size != len(content):
        raise OSError("created file handle changed or has an incomplete size")
    record.size_bytes = info.st_size
    record.sha256 = _hash_bytes(content)


def _write_created_file(
    root: Path,
    path: Path,
    content: bytes,
    *,
    close_file: Callable[[Any], None],
    flush_file: Callable[[Any], None],
    fsync_file: Callable[[Any], None],
    failure_message: str,
) -> _OwnedObject:
    handle = None
    failed = False
    record: _OwnedObject | None = None
    try:
        handle = path.open("xb")
        record = _OwnedObject.capture_open_file(root, path, handle)
        _write_all(handle, content)
        flush_file(handle)
        fsync_file(handle)
        _finish_open_file_record(record, handle, content)
    except Exception:
        failed = True
    if handle is not None:
        try:
            close_file(handle)
        except Exception:
            failed = True
    if failed or record is None or not record.matches():
        raise OSError(failure_message) from None
    return record


def _write_stage_file(root: Path, path: Path, content: bytes) -> _OwnedObject:
    return _write_created_file(
        root,
        path,
        content,
        close_file=_close_stage,
        flush_file=_flush_stage,
        fsync_file=_fsync_stage,
        failure_message="staged file write, close, or identity verification failed",
    )


def _write_initial_journal(root: Path, path: Path, content: bytes) -> _OwnedObject:
    return _write_created_file(
        root,
        path,
        content,
        close_file=_close_journal,
        flush_file=_flush_journal,
        fsync_file=_fsync_journal,
        failure_message="recovery file write, close, or identity verification failed",
    )


def _journal_payload(operation: _Operation, phase: str, state: str, objects: list[_OwnedObject]) -> bytes:
    payload = {
        "operation_id": operation.operation_id,
        "phase": phase,
        "publication_state": state,
        "data_path": operation.data_relative_path,
        "manifest_path": operation.manifest_relative_path,
        "owned_objects": [item.journal_value() for item in objects],
    }
    return (json.dumps(payload, ensure_ascii=True, separators=(",", ":")) + "\n").encode("ascii")


def _append_journal(operation: _Operation, phase: str, state: str, objects: list[_OwnedObject]) -> None:
    record = operation.journal_record
    if record is None or not record.matches():
        raise OSError("recovery identity unavailable")
    fd = os.open(operation.journal_path, os.O_WRONLY | os.O_APPEND)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)) != record.identity():
            raise OSError("recovery identity changed")
        view = memoryview(_journal_payload(operation, phase, state, objects))
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.ENOSPC, "short recovery write")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    record.size_bytes = operation.journal_path.stat().st_size
    record.sha256 = _hash_file(operation.journal_path)
    if not record.matches():
        raise OSError("recovery content changed")


def _same_identity(record: _OwnedObject, path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return (
        not stat.S_ISLNK(info.st_mode)
        and (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", None)) == record.identity()
    )


def _link_no_replace(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError as link_error:
        try:
            target.lstat()
        except OSError:
            raise link_error from None
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target)) from None


def _residuals(operation: _Operation) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    try:
        paths = list(operation.stage_dir.iterdir())
    except OSError:
        paths = []
    for path in paths:
        item: dict[str, Any] = {"path": path.relative_to(operation.output_root).as_posix()}
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                item["size_bytes"] = info.st_size
                item["sha256"] = _hash_file(path)
            else:
                item["kind"] = "directory" if stat.S_ISDIR(info.st_mode) else "other"
        except OSError:
            item["kind"] = "unreadable"
        result.append(item)
    for published, path, relative in (
        (operation.data_published, operation.data_path, operation.data_relative_path),
        (operation.manifest_published, operation.manifest_path, operation.manifest_relative_path),
    ):
        if published and os.path.lexists(path):
            item = {"path": relative}
            try:
                info = path.lstat()
                if stat.S_ISREG(info.st_mode):
                    item["size_bytes"] = info.st_size
                    item["sha256"] = _hash_file(path)
            except OSError:
                item["kind"] = "unreadable"
            result.append(item)
    return result


def _remove_owned(item: _OwnedObject | None) -> bool:
    if item is None:
        return True
    if not item.matches():
        return False
    try:
        item.path.rmdir() if item.directory else item.path.unlink()
        return True
    except OSError:
        return False


def _cleanup_staging(operation: _Operation, *, keep_recovery: bool) -> tuple[str, list[dict[str, Any]]]:
    manifest_ok = _remove_owned(operation.manifest_stage_record)
    data_ok = _remove_owned(operation.data_stage_record)
    if not (manifest_ok and data_ok):
        return "retained_unverified_stage", _residuals(operation)
    if keep_recovery:
        return "recovery_retained", _residuals(operation)
    try:
        entries = set(operation.stage_dir.iterdir())
    except OSError:
        return "retained_unreadable_stage", _residuals(operation)
    if operation.journal_path not in entries or entries != {operation.journal_path}:
        return "retained_unknown_stage_objects", _residuals(operation)
    if not _remove_owned(operation.journal_record):
        return "retained_recovery_record", _residuals(operation)
    if not _remove_owned(operation.stage_dir_record):
        return "retained_stage_directory", _residuals(operation)
    return "cleaned", []


def _failure(
    operation: _Operation,
    code: ErrorCode | str,
    message: str,
    *,
    phase: str,
    state: str,
) -> WorkbenchError:
    operation.phase = phase
    operation.publication_state = state
    owned = [
        item for item in (operation.data_stage_record, operation.manifest_stage_record)
        if item is not None
    ]
    if operation.journal_record is not None and operation.stage_dir.exists():
        try:
            _append_journal(operation, phase, state, owned)
        except Exception:
            pass
    cleanup, residuals = _cleanup_staging(
        operation,
        keep_recovery=operation.data_published or operation.manifest_published,
    )
    return WorkbenchError(
        code,
        message,
        details={
            "operation_id": operation.operation_id,
            "phase": phase,
            "publication_state": state,
            "residuals": residuals,
            "cleanup_outcome": cleanup,
        },
    )


def _compare_rows(expected: list[dict[str, Any]], actual: list[dict[str, Any]]) -> bool:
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
            elif type(value) in {int, float} and type(observed) in {int, float}:
                if not math.isclose(value, observed, rel_tol=_REL_TOL, abs_tol=_ABS_TOL):
                    return False
            elif value != observed:
                return False
    return True


def _readback(
    path: Path,
    fmt: str,
    series_name: str,
    columns: tuple[DatasetColumn, ...],
) -> tuple[list[dict[str, Any]], bytes]:
    try:
        data = path.read_bytes()
        return parse_data_bytes(data, fmt, series_name, columns), data
    except (OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError, csv.Error):
        raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "The export file could not be verified.") from None


def _manifest_v2(
    *,
    operation_id: str,
    workbench_version: str,
    series_name: str,
    fmt: str,
    status: Status,
    columns: tuple[DatasetColumn, ...],
    sources: list[SourceRecord],
    assumptions: list[str],
    warnings: list[str],
    data_relative_path: str,
    data_bytes: bytes,
    row_count: int,
    analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    digest = hashlib.sha256(data_bytes).hexdigest()
    electronic = series_name in ELECTRONIC_COLUMNS
    payload = {
        "schema_version": "2.0",
        "workbench_version": workbench_version,
        "created_at": datetime.now(UTC).isoformat(timespec="microseconds"),
        "plugin_name": "data_export",
        "plugin_version": "0.1.0",
        "parser_name": "vasp",
        "parser_version": "vasp-electronic-native-v1" if electronic else "0.1.0",
        "dataset_kind": series_name if electronic else f"vasp.{series_name}",
        "status": status.value,
        "columns": [column.model_dump(mode="json") for column in columns],
        "source_files": [item.model_dump() for item in sources],
        "assumptions": assumptions,
        "warnings": warnings,
        "output_files": [{
            "relative_path": data_relative_path,
            "sha256": digest,
            "size_bytes": len(data_bytes),
        }],
        "operation_id": operation_id,
        "publication_protocol": _PROTOCOL,
        "publication_state": "committed",
        "format": fmt,
        "staged_numeric_readback": {
            "format": fmt,
            "row_count": row_count,
            "columns": [column.name for column in columns],
            "rel_tol": _REL_TOL,
            "abs_tol": _ABS_TOL,
            "size_bytes": len(data_bytes),
            "sha256": digest,
        },
    }
    if electronic:
        if type(analysis) is not dict:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "Electronic export analysis metadata is missing.")
        payload["analysis"] = analysis
    try:
        return DatasetManifestV2.model_validate(payload).model_dump(mode="json", exclude_none=True)
    except ValidationError:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The staged manifest is invalid.") from None


def _validate_columns(columns: list[dict[str, Any]], series_name: str) -> bool:
    if series_name in ELECTRONIC_COLUMNS:
        return columns == [column.model_dump(mode="json") for column in ELECTRONIC_COLUMNS[series_name]]
    if series_name not in SERIES_COLUMNS:
        return False
    return columns == [column.model_dump(mode="json") for column in SERIES_COLUMNS[series_name]]


def _verify_v2_pair(
    output_root: Path,
    manifest_relative: str,
    manifest: DatasetManifestV2,
    *,
    max_file_size_bytes: int | None = None,
) -> tuple[bool, dict[str, Any]]:
    entry = manifest.output_files[0]
    expected_relative = manifest_relative.removesuffix(".manifest.json")
    if expected_relative == manifest_relative or entry.relative_path != expected_relative:
        return False, {"reason": "path_mismatch"}
    try:
        target = resolve_within(output_root, entry.relative_path, must_exist=True, must_be_file=True)
        info = target.stat()
        if manifest.dataset_kind.startswith("electronic_structure."):
            data_limit = min(16 * 1024 * 1024, max_file_size_bytes or 16 * 1024 * 1024)
            if info.st_size > data_limit:
                return False, {"reason": "file_too_large", "size_bytes": info.st_size}
        digest = _hash_file(target)
        if info.st_size != entry.size_bytes or digest != entry.sha256:
            return False, {"reason": "digest_mismatch", "size_bytes": info.st_size, "sha256": digest}
        series_name = manifest.dataset_kind.removeprefix("vasp.")
        rows = parse_data_bytes(target.read_bytes(), manifest.format, series_name, manifest.columns)
        if manifest.analysis is not None:
            rows = validate_electronic_semantics(manifest.dataset_kind, rows, manifest.analysis)
        facts = manifest.staged_numeric_readback
        if (
            len(rows) != facts.row_count
            or facts.size_bytes != info.st_size
            or facts.sha256 != digest
            or facts.columns != [column.name for column in manifest.columns]
        ):
            return False, {"reason": "readback_facts_mismatch", "row_count": len(rows)}
        return True, {
            "relative_path": entry.relative_path,
            "size_bytes": info.st_size,
            "sha256": digest,
            "row_count": len(rows),
        }
    except (WorkbenchError, OSError, UnicodeError, ValueError, TypeError, json.JSONDecodeError, csv.Error):
        return False, {"reason": "data_unreadable"}


def _manifest_payload(raw: Any) -> tuple[str, DatasetManifest | DatasetManifestV2]:
    if type(raw) is not dict:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.")
    version = raw.get("schema_version")
    if "schema_version" not in raw or version == "1.0":
        try:
            return "1.0", DatasetManifest.model_validate(raw)
        except ValidationError:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None
    if version == "2.0":
        try:
            return "2.0", DatasetManifestV2.model_validate(raw)
        except ValidationError:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None
    raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest version is unsupported.")


class _ManifestJSONScanner:
    """Validate a JSON manifest with bounded buffering and retain only its top-level kind."""

    _CHUNK_SIZE = 64 * 1024
    _MAX_DEPTH = 128
    _MAX_OBJECT_KEYS = 4096
    _MAX_CAPTURED_STRING = 4096

    def __init__(self, stream: Any) -> None:
        self.stream = stream
        self.buffer = ""
        self.position = 0
        self.eof = False

    def _ensure(self, count: int = 1) -> bool:
        while len(self.buffer) - self.position < count and not self.eof:
            if self.position:
                self.buffer = self.buffer[self.position:]
                self.position = 0
            chunk = self.stream.read(max(self._CHUNK_SIZE, count - len(self.buffer)))
            if not chunk:
                self.eof = True
            else:
                self.buffer += chunk
        return len(self.buffer) - self.position >= count

    def _peek(self, ahead: int = 0) -> str | None:
        if not self._ensure(ahead + 1):
            return None
        return self.buffer[self.position + ahead]

    def _take(self) -> str | None:
        char = self._peek()
        if char is not None:
            self.position += 1
        return char

    def _whitespace(self) -> None:
        while self._peek() in {" ", "\t", "\r", "\n"}:
            self._take()

    def _hex4(self) -> int:
        digits = ""
        for _ in range(4):
            char = self._take()
            if char is None or char not in "0123456789abcdefABCDEF":
                raise ValueError("invalid JSON unicode escape")
            digits += char
        return int(digits, 16)

    def _string(self, *, capture: bool) -> str | None:
        if self._take() != '"':
            raise ValueError("invalid JSON string")
        result: list[str] = []

        def append(char: str) -> None:
            if capture:
                if len(result) >= self._MAX_CAPTURED_STRING:
                    raise ValueError("manifest key or kind is too long")
                result.append(char)

        while True:
            char = self._take()
            if char is None:
                raise ValueError("unterminated JSON string")
            if char == '"':
                return "".join(result) if capture else None
            if ord(char) < 0x20:
                raise ValueError("control character in JSON string")
            if char != "\\":
                append(char)
                continue
            escaped = self._take()
            if escaped is None:
                raise ValueError("unterminated JSON escape")
            simple = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f",
                      "n": "\n", "r": "\r", "t": "\t"}
            if escaped in simple:
                append(simple[escaped])
                continue
            if escaped != "u":
                raise ValueError("invalid JSON escape")
            codepoint = self._hex4()
            if 0xD800 <= codepoint <= 0xDBFF:
                following = "".join(self._peek(index) or "" for index in range(6))
                if len(following) == 6 and following[:2] == "\\u" and all(
                    char in "0123456789abcdefABCDEF" for char in following[2:]
                ):
                    low = int(following[2:], 16)
                    if 0xDC00 <= low <= 0xDFFF:
                        for _ in range(6):
                            self._take()
                        codepoint = 0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00)
            append(chr(codepoint))

    def _literal(self, value: str) -> None:
        for expected in value:
            if self._take() != expected:
                raise ValueError("invalid JSON literal")

    def _number(self) -> None:
        token: list[str] = []
        while self._peek() in {"-", "+", ".", "e", "E", *"0123456789"}:
            token.append(self._take() or "")
            if len(token) > self._MAX_CAPTURED_STRING:
                raise ValueError("JSON number is too long")
        if _JSON_NUMBER_RE.fullmatch("".join(token)) is None:
            raise ValueError("invalid JSON number")

    def _value(self, depth: int, *, capture_string: bool = False) -> tuple[bool, str | None]:
        if depth > self._MAX_DEPTH:
            raise ValueError("manifest JSON nesting is too deep")
        self._whitespace()
        char = self._peek()
        if char == '"':
            return True, self._string(capture=capture_string)
        if char == "{":
            self._object(depth, top_level=False)
        elif char == "[":
            self._array(depth)
        elif char == "t":
            self._literal("true")
        elif char == "f":
            self._literal("false")
        elif char == "n":
            self._literal("null")
        elif char == "-" or char is not None and char in "0123456789":
            self._number()
        else:
            raise ValueError("invalid JSON value")
        return False, None

    def _object(self, depth: int, *, top_level: bool) -> str | None:
        if depth > self._MAX_DEPTH or self._take() != "{":
            raise ValueError("invalid JSON object")
        self._whitespace()
        if self._peek() == "}":
            self._take()
            return None
        keys: set[str] = set()
        dataset_kind = None
        while True:
            self._whitespace()
            key = self._string(capture=True)
            assert key is not None
            if key in keys:
                raise ValueError("duplicate JSON object key")
            keys.add(key)
            if len(keys) > self._MAX_OBJECT_KEYS:
                raise ValueError("manifest object has too many keys")
            self._whitespace()
            if self._take() != ":":
                raise ValueError("invalid JSON object separator")
            is_string, value = self._value(
                depth + 1,
                capture_string=top_level and key == "dataset_kind",
            )
            if top_level and key == "dataset_kind":
                dataset_kind = value if is_string else None
            self._whitespace()
            separator = self._take()
            if separator == "}":
                return dataset_kind
            if separator != ",":
                raise ValueError("invalid JSON object terminator")

    def _array(self, depth: int) -> None:
        if depth > self._MAX_DEPTH or self._take() != "[":
            raise ValueError("invalid JSON array")
        self._whitespace()
        if self._peek() == "]":
            self._take()
            return
        while True:
            self._value(depth + 1)
            self._whitespace()
            separator = self._take()
            if separator == "]":
                return
            if separator != ",":
                raise ValueError("invalid JSON array terminator")

    def manifest_kind(self) -> str | None:
        self._whitespace()
        if self._peek() != "{":
            raise ValueError("manifest JSON root must be an object")
        result = self._object(0, top_level=True)
        self._whitespace()
        if self._peek() is not None:
            raise ValueError("trailing data after manifest JSON")
        return result


def _unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _manifest_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _manifest_path_matches(path: Path, identity: tuple[int, int, int, int], size_limit: int) -> None:
    try:
        info = path.stat()
    except OSError:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest changed during validation.") from None
    if info.st_size > size_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its file-size limit.")
    if not stat.S_ISREG(info.st_mode) or _manifest_identity(info) != identity:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest changed during validation.")


def _read_manifest_snapshot(
    path: Path,
    *,
    max_file_size_bytes: int | None,
) -> tuple[bytearray, tuple[int, int, int, int], int]:
    size_limit = max_file_size_bytes if max_file_size_bytes is not None else _DEFAULT_MAX_FILE_SIZE_BYTES
    try:
        with path.open("rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is not a regular file.")
            if before.st_size > size_limit:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its file-size limit.")
            raw_bytes = bytearray()
            while True:
                remaining = size_limit + 1 - len(raw_bytes)
                chunk = handle.read(min(_MANIFEST_READ_CHUNK, remaining))
                if not chunk:
                    break
                raw_bytes.extend(chunk)
                if len(raw_bytes) > size_limit:
                    raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its file-size limit.")
            after = os.fstat(handle.fileno())
    except WorkbenchError:
        raise
    except OSError:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None

    identity = _manifest_identity(after)
    if (
        not stat.S_ISREG(after.st_mode)
        or after.st_size > size_limit
        or len(raw_bytes) != after.st_size
        or _manifest_identity(before) != identity
    ):
        if after.st_size > size_limit or len(raw_bytes) > size_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its file-size limit.")
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest changed during validation.")
    _manifest_path_matches(path, identity, size_limit)
    manifest_limit = min(_ELECTRONIC_MANIFEST_LIMIT, size_limit)
    return raw_bytes, identity, manifest_limit


def validate_manifest_file(
    output_root: Path,
    manifest_path: str,
    *,
    max_file_size_bytes: int | None = None,
) -> ValidationOutcome:
    size_limit = max_file_size_bytes if max_file_size_bytes is not None else _DEFAULT_MAX_FILE_SIZE_BYTES
    path = resolve_within(
        output_root,
        manifest_path,
        must_exist=True,
        must_be_file=True,
        max_file_size_bytes=size_limit,
    )
    try:
        raw_bytes, identity, manifest_limit = _read_manifest_snapshot(
            path,
            max_file_size_bytes=size_limit,
        )
    except WorkbenchError:
        raise
    if len(raw_bytes) > manifest_limit:
        try:
            with io.TextIOWrapper(io.BytesIO(raw_bytes), encoding="utf-8", newline="") as handle:
                dataset_kind = _ManifestJSONScanner(handle).manifest_kind()
        except (OSError, UnicodeError, ValueError, RecursionError):
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None
        if dataset_kind is not None and dataset_kind.startswith("electronic_structure."):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The electronic manifest exceeds its size limit.")
    try:
        raw = json.loads(
            raw_bytes,
            object_pairs_hook=_unique_object_pairs,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("invalid JSON constant")),
        )
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None
    version, parsed = _manifest_payload(raw)
    if parsed.dataset_kind.startswith("electronic_structure.") and len(raw_bytes) > manifest_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The electronic manifest exceeds its size limit.")
    _manifest_path_matches(path, identity, size_limit)
    if version == "1.0":
        manifest = parsed
        assert isinstance(manifest, DatasetManifest)
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        for entry in manifest.output_files:
            check: dict[str, Any] = {"relative_path": entry.relative_path, "ok": False}
            try:
                target = resolve_within(output_root, entry.relative_path, must_exist=True, must_be_file=True)
                size = target.stat().st_size
                digest = _hash_file(target)
                check.update({"size_bytes": size, "sha256": digest})
                check["ok"] = size == entry.size_bytes and digest == entry.sha256
                if not check["ok"]:
                    warnings.append("Output file differs from the manifest.")
            except WorkbenchError:
                warnings.append("Output file is missing or unreadable.")
            checks.append(check)
        ok = bool(checks) and all(item["ok"] for item in checks)
        _manifest_path_matches(path, identity, size_limit)
        return ValidationOutcome(
            Status.OK if ok else Status.PARTIAL,
            {
                "manifest_path": manifest_path,
                "dataset_kind": manifest.dataset_kind,
                "status": manifest.status.value,
                "publication_state": "legacy_untracked",
                "output_checks": checks,
                "verified": ok,
            },
            warnings,
        )

    manifest = parsed
    assert isinstance(manifest, DatasetManifestV2)
    series_name = manifest.dataset_kind.removeprefix("vasp.")
    try:
        guarded_relative = path.relative_to(canonical_path(output_root)).as_posix()
    except ValueError:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Path escapes the configured output root.") from None
    expected = guarded_relative.removesuffix(".manifest.json")
    if (
        manifest.plugin_name != "data_export"
        or manifest.parser_name != "vasp"
        or not _validate_columns([item.model_dump() for item in manifest.columns], series_name)
        or expected == guarded_relative
        or manifest.output_files[0].relative_path != expected
    ):
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest relationship is invalid.")
    ok, check = _verify_v2_pair(
        output_root, guarded_relative, manifest, max_file_size_bytes=max_file_size_bytes,
    )
    warnings = [] if ok else ["Output file differs from the manifest or failed read-back."]
    _manifest_path_matches(path, identity, size_limit)
    return ValidationOutcome(
        Status.OK if ok else Status.PARTIAL,
        {
            "manifest_path": manifest_path,
            "dataset_kind": manifest.dataset_kind,
            "status": manifest.status,
            "publication_state": manifest.publication_state,
            "publication_protocol": manifest.publication_protocol,
            "operation_id": manifest.operation_id,
            "format": manifest.format,
            "output_checks": [{**check, "ok": ok}],
            "verified": ok,
        },
        warnings,
    )


def _validate_unoccupied_targets(operation: _Operation) -> None:
    _guard_parent(operation.output_root, operation.data_relative_path, operation.data_path)
    _guard_parent(operation.output_root, operation.manifest_relative_path, operation.manifest_path)
    for path in (operation.data_path, operation.manifest_path):
        if os.path.lexists(path):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Output paths through links are not accepted.")
            if not stat.S_ISREG(info.st_mode):
                raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "Output target is not a regular file.")
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target already exists.")


def publish_dataset(
    *,
    output_root: Path,
    data_relative_path: str,
    fmt: str,
    series_name: str,
    rows: list[dict[str, Any]],
    columns: tuple[DatasetColumn, ...],
    status: Status,
    sources: list[SourceRecord],
    assumptions: list[str],
    warnings: list[str],
    workbench_version: str,
    recheck_sources: Callable[[], None],
    analysis: dict[str, Any] | None = None,
    max_file_size_bytes: int | None = None,
) -> PublicationOutcome:
    operation_id = secrets.token_hex(16)
    if fmt not in {"csv", "json"} or series_name not in SERIES_COLUMNS and series_name not in ELECTRONIC_COLUMNS:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "The export format or series is invalid.")
    try:
        normalized_rows = validate_rows(series_name, rows)
    except (TypeError, ValueError, OverflowError):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series rows are invalid.") from None
    if status not in {Status.OK, Status.PARTIAL}:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series status is invalid.")
    if not _validate_columns([item.model_dump(mode="json") for item in columns], series_name):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The export column schema is invalid.")
    electronic = series_name in ELECTRONIC_COLUMNS
    if electronic:
        if type(analysis) is not dict:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic analysis metadata is missing.")
        if len(normalized_rows) > 50_000:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic export exceeds the row limit.", details={"reason": "record_limit"})
        try:
            normalized_rows = validate_electronic_semantics(series_name, normalized_rows, analysis)
        except (TypeError, ValueError, OverflowError):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic export rows do not match analysis metadata.") from None
    elif analysis is not None:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "P0 export cannot carry electronic analysis metadata.")
    if any(type(item) is not str or len(item) > 4000 for item in assumptions + warnings):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Export assumptions or warnings are invalid.")

    prepared_data: bytes | None = None
    if electronic:
        try:
            prepared_data = _serialize_data(fmt, series_name, columns, normalized_rows)
        except (TypeError, ValueError, OverflowError, csv.Error):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic data could not be serialized.") from None
        data_limit = min(16 * 1024 * 1024, max_file_size_bytes or 16 * 1024 * 1024)
        if len(prepared_data) > data_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Electronic data exceeds its file-size limit.")
        try:
            analysis_bytes = json.dumps(analysis, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, OverflowError):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic analysis metadata is malformed.") from None
        if len(analysis_bytes) > 192 * 1024:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Electronic analysis metadata exceeds its size limit.")

    try:
        data_path, data_relative, manifest_relative, manifest_path = _preflight_targets(output_root, data_relative_path)
    except WorkbenchError as exc:
        raise WorkbenchError(
            exc.code,
            exc.message,
            details={
                "operation_id": operation_id,
                "phase": "target_preflight",
                "publication_state": "staging",
                "residuals": [],
                "cleanup_outcome": "not_started",
            },
        ) from None
    root = canonical_path(output_root)
    operation = _Operation(
        root,
        operation_id,
        data_relative,
        manifest_relative,
        data_path,
        manifest_path,
        root / f".dftw-export-{operation_id}",
        root / f".dftw-export-{operation_id}" / "recovery.jsonl",
    )
    try:
        operation.phase = "stage_directory"
        operation.stage_dir.mkdir(exist_ok=False)
        operation.stage_dir_record = _OwnedObject.capture(root, operation.stage_dir, directory=True)
        operation.phase = "recovery_record"
        if operation.stage_dir_record is None:
            raise OSError("staging directory identity unavailable")
        initial = {
            "operation_id": operation_id,
            "phase": "staging",
            "publication_state": "staging",
            "data_path": operation.data_relative_path,
            "manifest_path": operation.manifest_relative_path,
            "owned_objects": [operation.stage_dir_record.journal_value()],
        }
        initial_bytes = (json.dumps(initial, separators=(",", ":")) + "\n").encode("ascii")
        operation.journal_record = _write_initial_journal(root, operation.journal_path, initial_bytes)
        _append_journal(operation, "preflight_complete", "staging", [])
    except Exception:
        raise _failure(
            operation,
            ErrorCode.CONFIG_WRITE_FAILED,
            "Could not create the publication staging record.",
            phase=operation.phase,
            state="staging",
        ) from None

    stage_data = operation.stage_dir / "data.stage"
    stage_manifest = operation.stage_dir / "manifest.stage"
    data_bytes = b""
    manifest_payload: dict[str, Any] = {}
    try:
        operation.phase = "stage_data_write"
        data_bytes = prepared_data if prepared_data is not None else _serialize_data(fmt, series_name, columns, normalized_rows)
        operation.data_stage_record = _write_stage_file(root, stage_data, data_bytes)
        _append_journal(operation, "stage_data_written", "staging", [operation.data_stage_record])
        operation.phase = "stage_data_readback"
        stage_rows, stage_bytes = _readback(stage_data, fmt, series_name, columns)
        if stage_bytes != data_bytes or not _compare_rows(normalized_rows, stage_rows):
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged read-back differs.")
        operation.phase = "stage_manifest_write"
        manifest_payload = _manifest_v2(
            operation_id=operation_id,
            workbench_version=workbench_version,
            series_name=series_name,
            fmt=fmt,
            status=status,
            columns=columns,
            sources=sources,
            assumptions=assumptions,
            warnings=warnings,
            data_relative_path=operation.data_relative_path,
            data_bytes=data_bytes,
            row_count=len(normalized_rows),
            analysis=analysis,
        )
        manifest_bytes = (json.dumps(manifest_payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if electronic and len(manifest_bytes) > min(192 * 1024, max_file_size_bytes or 192 * 1024):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Electronic manifest exceeds its size limit.")
        operation.manifest_stage_record = _write_stage_file(root, stage_manifest, manifest_bytes)
        _append_journal(
            operation,
            "staged_verified",
            "staged_verified",
            [operation.data_stage_record, operation.manifest_stage_record],
        )
        operation.phase = "stage_manifest_readback"
        parsed = DatasetManifestV2.model_validate(json.loads(stage_manifest.read_text(encoding="utf-8")))
        if parsed.model_dump(mode="json", exclude_none=True) != manifest_payload or parsed.operation_id != operation_id:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "Staged manifest read-back differs.")
    except WorkbenchError as exc:
        code = exc.code
        if "readback" in operation.phase:
            code = ErrorCode.EXPORT_VERIFICATION_FAILED
        elif operation.phase == "stage_manifest_write" and exc.code != ErrorCode.EXPORT_MANIFEST_INVALID:
            code = ErrorCode.CONFIG_WRITE_FAILED
        raise _failure(
            operation,
            code,
            "The staged export could not be verified or prepared.",
            phase=operation.phase,
            state="staging",
        ) from None
    except Exception:
        code = ErrorCode.EXPORT_VERIFICATION_FAILED if "readback" in operation.phase else ErrorCode.CONFIG_WRITE_FAILED
        raise _failure(
            operation,
            code,
            "The staged export could not be verified or prepared.",
            phase=operation.phase,
            state="staging",
        ) from None

    operation.publication_state = "staged_verified"
    final_data_record: _OwnedObject | None = None
    try:
        operation.phase = "source_recheck"
        recheck_sources()
        operation.phase = "target_recheck"
        _validate_unoccupied_targets(operation)
        if operation.data_stage_record is None or not operation.data_stage_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged data identity changed.")
        operation.phase = "data_publish"
        if operation.data_stage_record.device != operation.data_path.parent.stat().st_dev:
            raise OSError("cross-volume data publication")
        try:
            _link_no_replace(stage_data, data_path)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "An output target was claimed by another operation.") from None
        operation.data_published = True
        operation.publication_state = "data_only"
        _append_journal(operation, "data_published", "data_only", [operation.data_stage_record])
        final_data_record = _OwnedObject.capture(
            root,
            data_path,
            digest=operation.data_stage_record.sha256,
            relative_path=operation.data_relative_path,
        )
        if final_data_record.identity() != operation.data_stage_record.identity() or not final_data_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Published data identity changed.")
        operation.phase = "final_data_readback"
        final_rows, final_bytes = _readback(data_path, fmt, series_name, columns)
        if (
            not _compare_rows(normalized_rows, final_rows)
            or hashlib.sha256(final_bytes).hexdigest() != operation.data_stage_record.sha256
            or len(final_bytes) != operation.data_stage_record.size_bytes
        ):
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Published data differs from staging.")

        operation.phase = "manifest_publish"
        if operation.manifest_stage_record is None or not operation.manifest_stage_record.matches():
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "Staged manifest identity changed.")
        _guard_parent(root, operation.manifest_relative_path, manifest_path)
        if os.path.lexists(manifest_path):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "The manifest target was claimed by another operation.")
        if operation.manifest_stage_record.device != manifest_path.parent.stat().st_dev:
            raise OSError("cross-volume manifest publication")
        try:
            _link_no_replace(stage_manifest, manifest_path)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "The manifest target was claimed by another operation.") from None
        operation.manifest_published = True
        operation.publication_state = "committed"
        _append_journal(
            operation,
            "manifest_committed",
            "committed",
            [operation.data_stage_record, operation.manifest_stage_record],
        )

        operation.phase = "final_pair_verification"
        final_manifest = DatasetManifestV2.model_validate(json.loads(manifest_path.read_text(encoding="utf-8")))
        pair_ok, _pair = _verify_v2_pair(
            root, manifest_relative, final_manifest, max_file_size_bytes=max_file_size_bytes,
        )
        final_manifest_record = _OwnedObject.capture(
            root,
            manifest_path,
            digest=_hash_file(manifest_path),
            relative_path=operation.manifest_relative_path,
        )
        if (
            final_manifest.operation_id != operation_id
            or final_data_record is None
            or not final_data_record.matches()
            or not _same_identity(final_data_record, data_path)
            or not final_manifest_record.matches()
            or operation.manifest_stage_record is None
            or final_manifest_record.identity() != operation.manifest_stage_record.identity()
            or final_manifest_record.sha256 != operation.manifest_stage_record.sha256
            or not pair_ok
        ):
            operation.publication_state = "committed_unverified"
            raise WorkbenchError(ErrorCode.EXPORT_VERIFICATION_FAILED, "The committed export pair could not be verified.")
        _append_journal(
            operation,
            "verified",
            "committed",
            [operation.data_stage_record, operation.manifest_stage_record],
        )
    except WorkbenchError as exc:
        code = exc.code
        if operation.phase in {"final_data_readback", "final_pair_verification"}:
            code = ErrorCode.EXPORT_VERIFICATION_FAILED
        state = "committed_unverified" if operation.manifest_published else operation.publication_state
        raise _failure(
            operation,
            code,
            "The export publication did not complete verification.",
            phase=operation.phase,
            state=state,
        ) from None
    except Exception:
        code = ErrorCode.EXPORT_VERIFICATION_FAILED if operation.phase in {"final_data_readback", "final_pair_verification"} else ErrorCode.CONFIG_WRITE_FAILED
        state = "committed_unverified" if operation.manifest_published else operation.publication_state
        raise _failure(
            operation,
            code,
            "The export publication did not complete verification.",
            phase=operation.phase,
            state=state,
        ) from None

    cleanup, residuals = _cleanup_staging(operation, keep_recovery=False)
    return PublicationOutcome(
        operation_id=operation_id,
        data_relative_path=operation.data_relative_path,
        manifest_relative_path=operation.manifest_relative_path,
        data_sha256=operation.data_stage_record.sha256 or "",
        manifest_sha256=operation.manifest_stage_record.sha256 or "",
        manifest=manifest_payload,
        row_count=len(normalized_rows),
        cleanup_outcome=cleanup,
        residuals=residuals,
    )


__all__ = [
    "DatasetManifestV2",
    "PublicationOutcome",
    "SERIES_COLUMNS",
    "SourceRecord",
    "ValidationOutcome",
    "normalize_series",
    "parse_data_bytes",
    "publish_dataset",
    "validate_manifest_file",
    "validate_rows",
    "validate_source_records",
]
