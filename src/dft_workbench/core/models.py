"""Versioned data models shared by the core, plugins, and exporters."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Status(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    UNKNOWN = "unknown"
    INVALID = "invalid"
    ERROR = "error"


class SourceType(StrEnum):
    READ = "read"
    COMPUTED = "computed"
    INTERPRETED = "interpreted"


class ConvergenceStatus(StrEnum):
    CONVERGED = "converged"
    NOT_CONVERGED = "not_converged"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN = "unknown"


class Comparability(StrEnum):
    COMPARABLE = "comparable"
    PARTIALLY_COMPARABLE = "partially_comparable"
    NOT_COMPARABLE = "not_comparable"
    UNKNOWN = "unknown"


class EvidenceGrade(StrEnum):
    TRUSTED_FOR_STATED_PURPOSE = "TRUSTED_FOR_STATED_PURPOSE"
    CONDITIONALLY_USABLE = "CONDITIONALLY_USABLE"
    NOT_YET_TRUSTED = "NOT_YET_TRUSTED"
    INVALID_FOR_STATED_PURPOSE = "INVALID_FOR_STATED_PURPOSE"


class ToolError(StrictModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ResultEnvelope(StrictModel):
    """The one result shape returned by CLI, Python API, and MCP."""

    schema_version: str = "1.0"
    command: str
    status: Status = Status.OK
    data: Any = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[ToolError] = Field(default_factory=list)
    provenance: dict[str, Any] | None = None

    @classmethod
    def success(
        cls,
        command: str,
        data: Any = None,
        *,
        warnings: list[str] | None = None,
        provenance: dict[str, Any] | None = None,
    ) -> ResultEnvelope:
        return cls(
            command=command,
            status=Status.OK,
            data=data,
            warnings=warnings or [],
            provenance=provenance,
        )

    @classmethod
    def failure(
        cls,
        command: str,
        *,
        status: Status,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> ResultEnvelope:
        return cls(
            command=command,
            status=status,
            errors=[ToolError(code=code, message=message, details=details or {})],
        )

    def to_jsonable(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class SourceFile(StrictModel):
    relative_path: str = Field(description="Path relative to the registered workspace root.")
    role: str = Field(description="Logical role, for example OUTCAR, OSZICAR, or INCAR.")
    size_bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class WorkspaceInfo(StrictModel):
    workspace_id: str
    name: str
    root: str | None = Field(
        default=None,
        description="Only populated by the trusted local CLI; agent-facing results omit it.",
    )


class Structure(StrictModel):
    formula: str
    atom_count: int = Field(ge=0)
    lattice: list[list[float]] | None = None
    species: list[str] = Field(default_factory=list)
    fractional_coordinates: list[list[float]] = Field(default_factory=list)
    cartesian_coordinates: list[list[float]] = Field(default_factory=list)
    coordinate_system: str = "fractional"
    source_file: str | None = None
    source_type: SourceType = SourceType.READ


class CalculationParameters(StrictModel):
    values: dict[str, Any] = Field(default_factory=dict)
    source_files: list[str] = Field(default_factory=list)
    source_type: SourceType = SourceType.READ


class EnergyRecord(StrictModel):
    name: str
    value_ev: float
    source_type: SourceType = SourceType.READ
    source_file: str | None = None
    ionic_step: int | None = Field(default=None, ge=0)
    scf_step: int | None = Field(default=None, ge=0)


class ConvergenceAssessment(StrictModel):
    electronic: ConvergenceStatus = ConvergenceStatus.UNKNOWN
    ionic: ConvergenceStatus = ConvergenceStatus.UNKNOWN
    completed: ConvergenceStatus = ConvergenceStatus.UNKNOWN
    evidence: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class Calculation(StrictModel):
    calculation_id: str
    workspace_id: str
    relative_path: str
    engine: str = "vasp"
    status: Status = Status.UNKNOWN
    structure: Structure | None = None
    parameters: CalculationParameters | None = None
    energies: list[EnergyRecord] = Field(default_factory=list)
    convergence: ConvergenceAssessment | None = None
    source_files: list[SourceFile] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class DataSeries(StrictModel):
    name: str
    x_name: str
    x_unit: str
    y_name: str
    y_unit: str
    x: list[float] = Field(default_factory=list)
    y: list[float] = Field(default_factory=list)
    source_type: SourceType = SourceType.READ
    formula: str | None = None
    assumptions: list[str] = Field(default_factory=list)


class DatasetColumn(StrictModel):
    name: str
    unit: str
    physical_meaning: str
    source_type: SourceType


class OutputFile(StrictModel):
    relative_path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=0)


class DatasetManifest(StrictModel):
    schema_version: str = "1.0"
    workbench_version: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    plugin_name: str
    plugin_version: str
    parser_name: str
    parser_version: str
    dataset_kind: str
    status: Status = Status.UNKNOWN
    columns: list[DatasetColumn] = Field(default_factory=list)
    source_files: list[SourceFile] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    output_files: list[OutputFile] = Field(default_factory=list)
