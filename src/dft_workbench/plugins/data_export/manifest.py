"""Dataset manifest schema, source metadata and independent file verification."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import stat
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
from ...core.models import DatasetColumn, DatasetManifest, Status
from ...core.security import canonical_path, resolve_within, safe_relative_path
from .dataset_format import ABS_TOL, REL_TOL, parse_data_bytes, validate_columns
from .electronic import ELECTRONIC_COLUMNS, ELECTRONIC_SOURCE_ROLES, ElectronicAnalysisV2, validate_electronic_semantics
from .extxyz import (
    EXTXYZ_COLUMNS,
    EXTXYZ_DATASET_KIND,
    EXTXYZ_FORMAT,
    ExtxyzEvidenceV2,
    parse_extxyz_bytes,
    validate_extxyz_semantics,
)
from .table_columns import MAX_BYTES, MAX_MANIFEST, TABLE_COLUMNS, finite_float
from .table_contract import TABLE_ROLES, TableEvidence, check_sources, valid_source_name
from .table_validation import validate_table

PROTOCOL = "manifest-last-no-replace-v1"


_BOUNDED_KINDS = ("electronic_structure.", "table.", "mlip.")
_DEFAULT_MAX_FILE_SIZE_BYTES = 512 * 1024 * 1024
_MANIFEST_READ_CHUNK = 64 * 1024
_JSON_NUMBER_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_ALLOWED_SOURCE_ROLES = frozenset({"OUTCAR", "OSZICAR", "vasprun.xml", *ELECTRONIC_SOURCE_ROLES})


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


class _ColumnV2(_StrictModel):
    name: StrictStr
    unit: StrictStr
    physical_meaning: StrictStr
    source_type: Literal["read", "computed", "interpreted"]


class _SourceV2(_StrictModel):
    relative_path: StrictStr = Field(min_length=1, max_length=512)
    role: Literal[
        "OUTCAR", "OSZICAR", "vasprun.xml", "DOSCAR", "EIGENVAL", "PROCAR", "KPOINTS", "POSCAR", "INCAR",
        "CONTCAR", "XDATCAR", "ACF.dat", "pwscf_stdout",
    ]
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
        if not valid_source_name(self.role, Path(self.relative_path.replace("\\", "/")).name):
            raise ValueError("source role does not match filename")
        return self


class _OutputV2(_StrictModel):
    relative_path: StrictStr = Field(min_length=1, max_length=512)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: StrictInt = Field(ge=0)


class _StagedReadbackV2(_StrictModel):
    format: Literal["csv", "json", "extxyz"]
    row_count: StrictInt = Field(gt=0)
    columns: list[StrictStr] = Field(min_length=1, max_length=16)
    rel_tol: float
    abs_tol: float
    size_bytes: StrictInt = Field(ge=0)
    sha256: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("rel_tol", "abs_tol", mode="before")
    @classmethod
    def _fixed_tolerance(cls, value: Any) -> float:
        if type(value) is not float or value != REL_TOL:
            raise ValueError("unsupported tolerance")
        return value


class DatasetManifestV2(_StrictModel):
    schema_version: Literal["2.0"]
    workbench_version: StrictStr = Field(min_length=1, max_length=64)
    created_at: StrictStr = Field(min_length=20, max_length=64)
    plugin_name: Literal["data_export"]
    plugin_version: Literal["0.1.0"]
    parser_name: Literal["vasp", "qe"]
    parser_version: Literal["0.1.0", "vasp-electronic-native-v1"]
    dataset_kind: Literal[
        "vasp.ionic_energy", "vasp.scf_energy", "vasp.force_summary",
        "electronic_structure.dos", "electronic_structure.pdos",
        "electronic_structure.bands", "electronic_structure.d_band_center_summary",
        "table.structure", "table.relaxation", "table.xdatcar", "table.trajectory", "table.bader",
        "table.bader_sites", "table.vibrations", "table.qe_cycles", "table.qe_iterations", "table.qe_forces",
        "mlip.vasp_extxyz",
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
    format: Literal["csv", "json", "extxyz"]
    staged_numeric_readback: _StagedReadbackV2
    analysis: ElectronicAnalysisV2 | None = None
    table: TableEvidence | None = None
    extxyz: ExtxyzEvidenceV2 | None = None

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
        if self.dataset_kind == EXTXYZ_DATASET_KIND:
            extxyz = self.extxyz
            if (
                extxyz is None
                or "analysis" in self.model_fields_set
                or "table" in self.model_fields_set
                or self.format != EXTXYZ_FORMAT
                or self.parser_name != "vasp"
                or self.parser_version != "0.1.0"
                or self.status != extxyz.scientific_status
                or facts.row_count != extxyz.kept_frame_count
                or len(self.source_files) != 1
                or self.source_files[0].role != "OUTCAR"
                or [item.model_dump(mode="json") for item in self.columns] != [
                    item.model_dump(mode="json") for item in EXTXYZ_COLUMNS
                ]
            ):
                raise ValueError("extxyz manifest metadata or column schema differs.")
            return self
        if "extxyz" in self.model_fields_set or self.format == EXTXYZ_FORMAT:
            raise ValueError("Unexpected extxyz metadata or format.")
        if self.dataset_kind in TABLE_COLUMNS:
            table = self.table
            if (table is None or "analysis" in self.model_fields_set or self.parser_version != "0.1.0"
                    or "table." + table.dataset != self.dataset_kind or self.status != table.scientific_status
                    or self.parser_name != ("qe" if table.dataset.startswith("qe_") else "vasp")
                    or facts.row_count != table.row_count
                    or not validate_columns([item.model_dump() for item in self.columns], self.dataset_kind)):
                raise ValueError("Scientific table metadata or column schema differs.")
            if self.status == "ok" and self.warnings:
                raise ValueError("Scientific warnings require partial status.")
            check_sources(table.dataset, table.selection, [s.model_dump() for s in self.source_files])
            return self
        if "table" in self.model_fields_set or self.parser_name != "vasp":
            raise ValueError("Unexpected metadata for a VASP series.")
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
            "role": self.role,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class ValidationOutcome:
    status: Status
    data: dict[str, Any]
    warnings: list[str]


def validate_source_records(value: Any, *, table: bool = False) -> list[SourceRecord]:
    allowed = TABLE_ROLES if table else _ALLOWED_SOURCE_ROLES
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
            or type(role) is not str or role not in allowed
            or type(size) is not int or size < 0
            or type(digest) is not str or _SHA_RE.fullmatch(digest) is None
        ):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is missing or malformed.")
        try:
            safe = safe_relative_path(relative)
        except WorkbenchError:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is invalid.") from None
        if safe.as_posix() != relative.replace("\\", "/") or not valid_source_name(role, safe.name):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is invalid.")
        folded = safe.as_posix().casefold()
        if folded in seen:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source-file metadata is duplicated.")
        seen.add(folded)
        records.append(SourceRecord(relative, role, size, digest))
    return records


def build_manifest_v2(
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
    data_sha256: str | None = None,
) -> dict[str, Any]:
    digest = data_sha256 if data_sha256 is not None else hashlib.sha256(data_bytes).hexdigest()
    electronic = series_name in ELECTRONIC_COLUMNS
    table = series_name in TABLE_COLUMNS
    extxyz = series_name == EXTXYZ_DATASET_KIND
    payload = {
        "schema_version": "2.0",
        "workbench_version": workbench_version,
        "created_at": datetime.now(UTC).isoformat(timespec="microseconds"),
        "plugin_name": "data_export",
        "plugin_version": "0.1.0",
        "parser_name": "qe" if series_name.startswith("table.qe_") else "vasp",
        "parser_version": "vasp-electronic-native-v1" if electronic else "0.1.0",
        "dataset_kind": series_name if electronic or table or extxyz else f"vasp.{series_name}",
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
        "publication_protocol": PROTOCOL,
        "publication_state": "committed",
        "format": fmt,
        "staged_numeric_readback": {
            "format": fmt,
            "row_count": row_count,
            "columns": [column.name for column in columns],
            "rel_tol": REL_TOL,
            "abs_tol": ABS_TOL,
            "size_bytes": len(data_bytes),
            "sha256": digest,
        },
    }
    if table:
        payload["table"] = analysis
    if extxyz:
        if type(analysis) is not dict:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "extxyz export metadata is missing.")
        payload["extxyz"] = analysis
    if electronic:
        if type(analysis) is not dict:
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "Electronic export analysis metadata is missing.")
        payload["analysis"] = analysis
    try:
        return DatasetManifestV2.model_validate(payload).model_dump(mode="json", exclude_none=True)
    except ValidationError:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The staged manifest is invalid.") from None


def verify_v2_pair(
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
        data_limit = max_file_size_bytes if max_file_size_bytes is not None else _DEFAULT_MAX_FILE_SIZE_BYTES
        if manifest.dataset_kind.startswith(_BOUNDED_KINDS):
            data_limit = min(MAX_BYTES, data_limit)
        if info.st_size > data_limit:
            return False, {"reason": "file_too_large", "size_bytes": info.st_size}
        # Hash and parse one bounded read. A second open could see different bytes.
        data, identity, _ = _read_snapshot(target, max_file_size_bytes=data_limit)
        if identity != _snapshot_identity(info):
            return False, {"reason": "data_changed"}
        digest = hashlib.sha256(data).hexdigest()
        if info.st_size != entry.size_bytes or digest != entry.sha256:
            return False, {"reason": "digest_mismatch", "size_bytes": info.st_size, "sha256": digest}
        series_name = manifest.dataset_kind.removeprefix("vasp.")
        if manifest.extxyz is not None:
            frames = parse_extxyz_bytes(bytes(data), manifest.extxyz)
            validate_extxyz_semantics(frames, manifest.extxyz)
            row_count = len(frames)
        else:
            rows = parse_data_bytes(data, manifest.format, series_name, manifest.columns)
            if manifest.analysis is not None:
                rows = validate_electronic_semantics(manifest.dataset_kind, rows, manifest.analysis)
            if manifest.table is not None:
                validate_table(series_name, rows, manifest.table, [s.model_dump() for s in manifest.source_files], manifest.warnings)
            row_count = len(rows)
        _snapshot_path_matches(target, identity, data_limit)
        if resolve_within(output_root, entry.relative_path, must_exist=True, must_be_file=True) != target:
            return False, {"reason": "data_changed"}
        facts = manifest.staged_numeric_readback
        if (
            row_count != facts.row_count
            or facts.size_bytes != info.st_size
            or facts.sha256 != digest
            or facts.columns != [column.name for column in manifest.columns]
        ):
            return False, {"reason": "readback_facts_mismatch", "row_count": row_count}
        return True, {
            "relative_path": entry.relative_path,
            "size_bytes": info.st_size,
            "sha256": digest,
            "row_count": row_count,
        }
    except (WorkbenchError, OSError, UnicodeError, ValueError, TypeError, RecursionError, ArithmeticError, csv.Error):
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


def _snapshot_identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _snapshot_path_matches(path: Path, identity: tuple[int, int, int, int], size_limit: int) -> None:
    try:
        info = path.stat()
    except OSError:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest changed during validation.") from None
    if info.st_size > size_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its file-size limit.")
    if not stat.S_ISREG(info.st_mode) or _snapshot_identity(info) != identity:
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest changed during validation.")


def _read_snapshot(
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

    identity = _snapshot_identity(after)
    if (
        not stat.S_ISREG(after.st_mode)
        or after.st_size > size_limit
        or len(raw_bytes) != after.st_size
        or _snapshot_identity(before) != identity
    ):
        if after.st_size > size_limit or len(raw_bytes) > size_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its file-size limit.")
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest changed during validation.")
    _snapshot_path_matches(path, identity, size_limit)
    manifest_limit = min(MAX_MANIFEST, size_limit)
    return raw_bytes, identity, manifest_limit


def _legacy_output_identity(root: Path, relative_path: str, size_limit: int) -> tuple[int, str]:
    target = resolve_within(
        root, relative_path, must_exist=True, must_be_file=True, max_file_size_bytes=size_limit,
    )
    return bounded_file_identity(target, size_limit)


def bounded_file_identity(target: Path, size_limit: int) -> tuple[int, str]:
    """Hash an already guarded source or legacy file, stopping at the first byte over budget."""
    digest = hashlib.sha256()
    size = 0
    with target.open("rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "The file is not a regular file.")
        if before.st_size > size_limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The file exceeds its file-size limit.")
        while chunk := stream.read(min(_MANIFEST_READ_CHUNK, size_limit + 1 - size)):
            size += len(chunk)
            if size > size_limit:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The file exceeds its file-size limit.")
            digest.update(chunk)
        after = os.fstat(stream.fileno())
    current = target.stat()
    if after.st_size > size_limit or current.st_size > size_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The file exceeds its file-size limit.")
    if size != before.st_size or _snapshot_identity(before) != _snapshot_identity(after) or (
        _snapshot_identity(after) != _snapshot_identity(current)
    ):
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "The file changed during validation.")
    return size, digest.hexdigest()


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
    raw_bytes, identity, manifest_limit = _read_snapshot(path, max_file_size_bytes=size_limit)
    if len(raw_bytes) > manifest_limit:
        try:
            with io.TextIOWrapper(io.BytesIO(raw_bytes), encoding="utf-8", newline="") as handle:
                dataset_kind = _ManifestJSONScanner(handle).manifest_kind()
        except (OSError, UnicodeError, ValueError, RecursionError):
            raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None
        if dataset_kind is not None and dataset_kind.startswith(_BOUNDED_KINDS):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its size limit.")
    try:
        raw = json.loads(
            raw_bytes,
            object_pairs_hook=_unique_object_pairs,
            parse_float=finite_float,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError("invalid JSON constant")),
        )
    except (OSError, UnicodeError, ValueError, RecursionError, OverflowError):
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest is unreadable or invalid.") from None
    version, parsed = _manifest_payload(raw)
    if parsed.dataset_kind.startswith(_BOUNDED_KINDS) and len(raw_bytes) > manifest_limit:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "The dataset manifest exceeds its size limit.")
    _snapshot_path_matches(path, identity, size_limit)
    if version == "1.0":
        manifest = parsed
        assert isinstance(manifest, DatasetManifest)
        checks: list[dict[str, Any]] = []
        warnings: list[str] = []
        for entry in manifest.output_files:
            check: dict[str, Any] = {"relative_path": entry.relative_path, "ok": False}
            try:
                size, digest = _legacy_output_identity(output_root, entry.relative_path, size_limit)
                check.update({"size_bytes": size, "sha256": digest})
                check["ok"] = size == entry.size_bytes and digest == entry.sha256
                if not check["ok"]:
                    warnings.append("Output file differs from the manifest.")
            except WorkbenchError as exc:
                if exc.code == ErrorCode.FILE_TOO_LARGE:
                    check["reason"] = "file_too_large"
                    warnings.append("Output file exceeds its file-size limit.")
                else:
                    warnings.append("Output file is missing or unreadable.")
            except OSError:
                warnings.append("Output file is missing or unreadable.")
            checks.append(check)
        ok = bool(checks) and all(item["ok"] for item in checks)
        _snapshot_path_matches(path, identity, size_limit)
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
        or not validate_columns([item.model_dump() for item in manifest.columns], series_name)
        or expected == guarded_relative
        or manifest.output_files[0].relative_path != expected
    ):
        raise WorkbenchError(ErrorCode.EXPORT_MANIFEST_INVALID, "The dataset manifest relationship is invalid.")
    ok, check = verify_v2_pair(
        output_root, guarded_relative, manifest, max_file_size_bytes=max_file_size_bytes,
    )
    warnings = [] if ok else ["Output file differs from the manifest or failed read-back."]
    _snapshot_path_matches(path, identity, size_limit)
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
