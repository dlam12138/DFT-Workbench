"""Strict Pydantic models for deterministic workflows, task boards, and gates."""

from __future__ import annotations

import math
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..core.errors import WorkbenchError
from ..core.security import safe_relative_path
from ..core.workspace import validate_workspace_id

WORKFLOW_SCHEMA_VERSION = "1.0"
RECIPE_RELAX_TO_STATIC = "relax_to_static"
RECIPE_ELECTRONIC_BUNDLE = "electronic_bundle"
RECIPE_DERIVED_INPUTS = "derived_inputs"
RECIPE_VERSIONS: dict[str, str] = {
    RECIPE_RELAX_TO_STATIC: "1.0",
    RECIPE_ELECTRONIC_BUNDLE: "1.0",
    RECIPE_DERIVED_INPUTS: "1.1",
}

_ELEMENT_SYMBOLS: frozenset[str] = frozenset(
    {
        "H", "He",
        "Li", "Be", "B", "C", "N", "O", "F", "Ne",
        "Na", "Mg", "Al", "Si", "P", "S", "Cl", "Ar",
        "K", "Ca", "Sc", "Ti", "V", "Cr", "Mn", "Fe", "Co", "Ni", "Cu", "Zn", "Ga", "Ge", "As", "Se", "Br", "Kr",
        "Rb", "Sr", "Y", "Zr", "Nb", "Mo", "Tc", "Ru", "Rh", "Pd", "Ag", "Cd", "In", "Sn", "Sb", "Te", "I", "Xe",
        "Cs", "Ba", "La", "Ce", "Pr", "Nd", "Pm", "Sm", "Eu", "Gd", "Tb", "Dy", "Ho", "Er", "Tm", "Yb", "Lu",
        "Hf", "Ta", "W", "Re", "Os", "Ir", "Pt", "Au", "Hg", "Tl", "Pb", "Bi", "Po", "At", "Rn",
        "Fr", "Ra", "Ac", "Th", "Pa", "U", "Np", "Pu", "Am", "Cm", "Bk", "Cf", "Es", "Fm", "Md", "No", "Lr",
        "Rf", "Db", "Sg", "Bh", "Hs", "Mt", "Ds", "Rg", "Cn", "Nh", "Fl", "Mc", "Lv", "Ts", "Og",
    }
)
_ALIAS_RE = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$"
_PROFILE_ID_RE = r"^[a-z0-9][a-z0-9_-]{0,63}$"

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_STEP_STATUS = Literal["pending", "ok", "partial", "unknown", "invalid", "error", "skipped"]
_EXEC_STATUS = Literal["not_started", "ok", "partial", "unknown", "failed"]
_PERIODIC_AXES = Literal["abc", "ab", "ac", "bc", "a", "b", "c", "none"]
_ENERGY_REFERENCE = Literal["file", "calculation_fermi", "scf_fermi"]
_ELECTRONIC_DATASET = Literal["dos", "pdos", "bands", "d_band_center_summary"]
_ORBITAL_NAME = Literal["s", "p", "d", "px", "py", "pz", "dxy", "dyz", "dz2", "dxz", "dx2-y2", "x2-y2"]


class WorkflowState(StrEnum):
    """Durable workflow lifecycle states governed by the local Policy Seam."""

    draft = "draft"
    pending_approval = "pending_approval"
    approved = "approved"
    running = "running"
    fetched = "fetched"
    pending_review = "pending_review"
    archived = "archived"
    failed = "failed"
    rejected = "rejected"


class ActorKind(StrEnum):
    """Caller class checked by the Policy Seam on state transitions."""

    engine = "engine"
    trusted_local_cli = "trusted_local_cli"
    trusted_local_human = "trusted_local_human"


class JudgmentGate(StrEnum):
    """Explicit human/LLM judgment stations that pause archival."""

    visual_review = "visual_review"
    diagnosis = "diagnosis"
    input_review = "input_review"


class ReviewDecision(StrEnum):
    """Decision recorded when clearing or rejecting a judgment gate."""

    approved = "approved"
    approved_with_caveats = "approved_with_caveats"
    rejected = "rejected"


def _normalize_relative(value: str, *, allow_root: bool = True) -> str:
    return safe_relative_path(value, allow_root=allow_root).as_posix()


def _require_finite(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{label} must be a finite number.")
    return float(value)


def _normalize_optional_strings(values: list[str] | None, *, max_items: int, max_len: int) -> list[str] | None:
    if values is None:
        return None
    if len(values) > max_items or not values:
        raise ValueError(f"Expected 1..{max_items} items.")
    cleaned = [item.strip() for item in values]
    if any(not item or len(item) > max_len for item in cleaned):
        raise ValueError("Items must be non-empty bounded strings.")
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("Items must be unique.")
    return cleaned


class RelaxToStaticSpec(BaseModel):
    """Typed specification for a relaxation-to-static verification recipe."""

    model_config = ConfigDict(extra="forbid")

    recipe_name: Literal["relax_to_static"] = RECIPE_RELAX_TO_STATIC
    recipe_version: Literal["1.0"] = "1.0"
    workspace_id: str
    task_name: str
    source_workspace_id: str | None = None
    relax_path: str
    static_path: str
    include_structure_relaxation: bool = False
    periodic_axes: _PERIODIC_AXES = "abc"
    constraint_tolerance: float = 1e-6
    require_approval: bool = False

    @field_validator("workspace_id")
    @classmethod
    def _check_workspace_id(cls, value: str) -> str:
        return validate_workspace_id(value)

    @field_validator("source_workspace_id")
    @classmethod
    def _check_source_workspace_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_workspace_id(value)

    @field_validator("relax_path", "static_path")
    @classmethod
    def _check_relative_paths(cls, value: str) -> str:
        try:
            return _normalize_relative(value, allow_root=True)
        except WorkbenchError as exc:
            raise ValueError(exc.message) from None

    @field_validator("constraint_tolerance")
    @classmethod
    def _check_tolerance(cls, value: float) -> float:
        number = _require_finite(value, "constraint_tolerance")
        if number < 0.0 or number > 0.1:
            raise ValueError("constraint_tolerance must be within [0, 0.1].")
        return number

    @model_validator(mode="after")
    def _check_distinct_paths(self) -> RelaxToStaticSpec:
        if self.relax_path == self.static_path:
            raise ValueError("relax_path and static_path must refer to distinct directories.")
        return self

    def effective_source_workspace_id(self) -> str:
        return self.source_workspace_id or self.workspace_id


class ElectronicBundleSpec(BaseModel):
    """Typed specification for a bundled electronic analysis, export, and optional plot."""

    model_config = ConfigDict(extra="forbid")

    recipe_name: Literal["electronic_bundle"] = RECIPE_ELECTRONIC_BUNDLE
    recipe_version: Literal["1.0"] = "1.0"
    workspace_id: str
    task_name: str
    source_workspace_id: str | None = None
    calculation_path: str = "."
    scf_path: str | None = None
    energy_reference: _ENERGY_REFERENCE = "calculation_fermi"
    export_datasets: list[_ELECTRONIC_DATASET] = Field(default_factory=lambda: ["dos"])
    export_format: Literal["csv", "json"] = "csv"
    include_band_gap: bool = False
    include_d_band_center: bool = False
    d_band_e_min: float | None = None
    d_band_e_max: float | None = None
    elements: list[str] | None = None
    orbitals: list[_ORBITAL_NAME] | None = None
    atom_indices: list[int] | None = None
    spin: Literal["channels", "up", "down", "sum"] | None = None
    group_by: Literal["selection", "element", "atom", "orbital"] | None = None
    include_sumo_plot: bool = False
    sumo_operation: Literal["dosplot", "bandplot"] | None = None
    sumo_filenames: list[str] | None = None
    require_approval: bool = False

    @field_validator("workspace_id")
    @classmethod
    def _check_workspace_id(cls, value: str) -> str:
        return validate_workspace_id(value)

    @field_validator("source_workspace_id")
    @classmethod
    def _check_source_workspace_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_workspace_id(value)

    @field_validator("calculation_path")
    @classmethod
    def _check_calc_path(cls, value: str) -> str:
        try:
            return _normalize_relative(value, allow_root=True)
        except WorkbenchError as exc:
            raise ValueError(exc.message) from None

    @field_validator("scf_path")
    @classmethod
    def _check_scf_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return _normalize_relative(value, allow_root=True)
        except WorkbenchError as exc:
            raise ValueError(exc.message) from None

    @field_validator("export_datasets")
    @classmethod
    def _check_export_datasets(cls, value: list[_ELECTRONIC_DATASET]) -> list[_ELECTRONIC_DATASET]:
        if not 1 <= len(value) <= 4:
            raise ValueError("export_datasets must contain 1..4 unique datasets.")
        if len(set(value)) != len(value):
            raise ValueError("export_datasets must not contain duplicates.")
        return value

    @field_validator("d_band_e_min", "d_band_e_max")
    @classmethod
    def _check_d_band_bounds(cls, value: float | None) -> float | None:
        if value is None:
            return None
        return _require_finite(value, "d-band energy bound")

    @field_validator("elements")
    @classmethod
    def _check_elements(cls, value: list[str] | None) -> list[str] | None:
        return _normalize_optional_strings(value, max_items=16, max_len=2)

    @field_validator("orbitals")
    @classmethod
    def _check_orbitals(cls, value: list[_ORBITAL_NAME] | None) -> list[_ORBITAL_NAME] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 16 or len(set(value)) != len(value):
            raise ValueError("orbitals must contain 1..16 unique orbital selectors.")
        return value

    @field_validator("atom_indices")
    @classmethod
    def _check_atom_indices(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 128 or len(set(value)) != len(value):
            raise ValueError("atom_indices must contain 1..128 unique site indices.")
        if any(type(index) is not int or index < 1 or index > 4096 for index in value):
            raise ValueError("atom_indices entries must be integers in [1, 4096].")
        return value

    @field_validator("sumo_filenames")
    @classmethod
    def _check_sumo_filenames(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 16:
            raise ValueError("sumo_filenames must contain 1..16 relative paths.")
        normalized: list[str] = []
        for entry in value:
            try:
                normalized.append(_normalize_relative(entry, allow_root=False))
            except WorkbenchError as exc:
                raise ValueError(exc.message) from None
        if len(set(normalized)) != len(normalized):
            raise ValueError("sumo_filenames must not contain duplicates.")
        return normalized

    @model_validator(mode="after")
    def _check_cross_fields(self) -> ElectronicBundleSpec:
        if self.energy_reference == "scf_fermi" and not self.scf_path:
            raise ValueError("scf_path is required when energy_reference is scf_fermi.")
        if self.energy_reference != "scf_fermi" and self.scf_path is not None:
            raise ValueError("scf_path may only be set when energy_reference is scf_fermi.")

        needs_d_band = self.include_d_band_center or "d_band_center_summary" in self.export_datasets
        if needs_d_band:
            if self.d_band_e_min is None or self.d_band_e_max is None:
                raise ValueError("d_band_e_min and d_band_e_max are required for d-band center.")
            if not (self.d_band_e_min < self.d_band_e_max):
                raise ValueError("d_band_e_min must be strictly less than d_band_e_max.")

        if self.include_sumo_plot:
            if self.sumo_operation is None or not self.sumo_filenames:
                raise ValueError("sumo_operation and sumo_filenames are required when include_sumo_plot is true.")
        elif self.sumo_operation is not None or self.sumo_filenames is not None:
            raise ValueError("sumo_operation and sumo_filenames require include_sumo_plot=true.")
        return self

    def effective_source_workspace_id(self) -> str:
        return self.source_workspace_id or self.workspace_id


class DerivedComputeResources(BaseModel):
    """Strict resource bounds for optional offline Slurm script preview."""

    model_config = ConfigDict(extra="forbid")

    nodes: int = Field(ge=1, le=64, strict=True)
    mpi_ranks: int = Field(ge=1, le=4096, strict=True)
    threads_per_rank: int = Field(ge=1, le=256, strict=True)
    memory_mib_per_node: int = Field(ge=1, le=4_194_304, strict=True)
    walltime_min: int = Field(ge=1, le=525_600, strict=True)

    @model_validator(mode="after")
    def _check_ranks_per_node(self) -> DerivedComputeResources:
        if self.mpi_ranks < self.nodes:
            raise ValueError("mpi_ranks must be greater than or equal to nodes.")
        return self


def _reject_bool_int(value: Any, label: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{label} must be an integer, not a boolean.")
    return value


def _check_kgrid(grid: list[int], label: str) -> list[int]:
    if len(grid) != 3:
        raise ValueError(f"{label} must contain exactly 3 integers.")
    for item in grid:
        if type(item) is not int or not 1 <= item <= 64:
            raise ValueError(f"{label} entries must be integers in [1, 64].")
    return list(grid)


class DerivedInputsSpec(BaseModel):
    """Typed specification for controlled offline VASP derived input generation (ADR 0029, ADR 0035)."""

    model_config = ConfigDict(extra="forbid")

    recipe_name: Literal["derived_inputs"] = RECIPE_DERIVED_INPUTS
    recipe_version: Literal["1.0", "1.1"] = "1.1"
    workspace_id: str
    task_name: str
    source_workspace_id: str | None = None
    source_calculation_path: str = "."
    source_structure: Literal["POSCAR", "CONTCAR"] = "POSCAR"
    source_run_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    require_source_converged: bool = Field(default=True, strict=True)
    calculation_type: Literal["static", "relax", "cell_relax", "dos", "freq"] = "static"
    scan_mode: Literal["single", "encut", "kmesh", "lattice"] = "single"
    potcar_aliases: dict[str, str]
    encut_ev: float | None = None
    encut_values_ev: list[float] | None = None
    kmesh: list[int] | None = None
    kmesh_values: list[list[int]] | None = None
    kmesh_scheme: Literal["Gamma", "Monkhorst-Pack"] = "Gamma"
    kmesh_shift: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0])
    lattice_scales: list[float] | None = None
    ediff: float = 1e-6
    ismear: Literal[-5, -1, 0, 1, 2] = 0
    sigma: float | None = None
    ispin: Literal[1, 2] = 1
    magmom: list[float] | None = None
    nupdown: float | None = None
    nelm: int = Field(default=120, ge=10, le=500, strict=True)
    prec: Literal["Normal", "Accurate"] = "Accurate"
    lreal: Literal["False", "Auto"] = "False"
    algo: Literal["Normal", "Fast", "All", "Damped"] = "Normal"
    gga: Literal["PE", "RP", "PS"] | None = "PE"
    ivdw: Literal[10, 11, 12, 202] | None = None
    ldipol: bool | None = Field(default=None, strict=True)
    idipol: Literal[1, 2, 3, 4] | None = None
    dipol: list[float] | None = None
    nsw: int | None = None
    ibrion: Literal[-1, 1, 2, 5] | None = None
    isif: Literal[2, 3] | None = None
    ediffg: float | None = None
    nfree: Literal[2, 4] | None = None
    potim: float | None = None
    lorbit: Literal[10, 11] | None = None
    nedos: int | None = None
    lwave: bool = Field(default=False, strict=True)
    lcharg: bool = Field(default=False, strict=True)
    ncore: int | None = None
    compute_profile_id: str | None = Field(default=None, pattern=_PROFILE_ID_RE)
    compute_resources: DerivedComputeResources | None = None
    require_approval: Literal[True] = True
    rationale_note: str | None = None

    @field_validator("workspace_id")
    @classmethod
    def _check_workspace_id(cls, value: str) -> str:
        return validate_workspace_id(value)

    @field_validator("source_workspace_id")
    @classmethod
    def _check_source_workspace_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_workspace_id(value)

    @field_validator("source_calculation_path")
    @classmethod
    def _check_source_calc_path(cls, value: str) -> str:
        try:
            return _normalize_relative(value, allow_root=True)
        except WorkbenchError as exc:
            raise ValueError(exc.message) from None

    @field_validator("potcar_aliases")
    @classmethod
    def _check_potcar_aliases(cls, value: dict[str, str]) -> dict[str, str]:
        import re

        if not 1 <= len(value) <= 32:
            raise ValueError("potcar_aliases must contain 1..32 entries.")
        alias_re = re.compile(_ALIAS_RE)
        cleaned: dict[str, str] = {}
        for element, alias in value.items():
            if not isinstance(element, str) or element not in _ELEMENT_SYMBOLS:
                raise ValueError(f"Invalid element symbol in potcar_aliases: {element!r}.")
            if not isinstance(alias, str) or alias_re.fullmatch(alias) is None or ".." in alias:
                raise ValueError("potcar_aliases values must match [A-Za-z0-9][A-Za-z0-9._-]{0,31} without '..'.")
            cleaned[element] = alias
        return dict(sorted(cleaned.items()))

    @field_validator("ismear", "ispin", "ivdw", "idipol", "nsw", "ibrion", "isif", "nfree", "lorbit", "nedos", "ncore", mode="before")
    @classmethod
    def _check_int_not_bool(cls, value: Any, info: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_int(value, str(info.field_name))

    @field_validator("potim")
    @classmethod
    def _check_potim(cls, value: float | None) -> float | None:
        if value is None:
            return None
        number = _require_finite(value, "potim")
        if not 0.001 <= number <= 0.1:
            raise ValueError("potim must be within [0.001, 0.1].")
        return 0.0 if number == 0.0 else number

    @field_validator("dipol")
    @classmethod
    def _check_dipol(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        if len(value) != 3:
            raise ValueError("dipol must contain exactly 3 numbers.")
        parsed = [_require_finite(item, "dipol") for item in value]
        if any(not 0.0 <= item <= 1.0 for item in parsed):
            raise ValueError("dipol entries must be within [0.0, 1.0].")
        return [0.0 if item == 0.0 else item for item in parsed]

    @field_validator("magmom")
    @classmethod
    def _check_magmom(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        if not 1 <= len(value) <= 4096:
            raise ValueError("magmom must contain 1..4096 entries.")
        parsed = [_require_finite(item, "magmom") for item in value]
        if any(not -20.0 <= item <= 20.0 for item in parsed):
            raise ValueError("magmom entries must be within [-20.0, 20.0].")
        return [0.0 if item == 0.0 else item for item in parsed]

    @field_validator("nupdown")
    @classmethod
    def _check_nupdown(cls, value: float | None) -> float | None:
        if value is None:
            return None
        number = _require_finite(value, "nupdown")
        if number == -1.0:
            return -1.0
        rounded = float(round(number))
        if number < 0.0 or rounded > 100.0 or abs(number - rounded) > 1e-8:
            raise ValueError("nupdown must be -1.0 or a non-negative integer within [0, 100].")
        return 0.0 if rounded == 0.0 else rounded

    @field_validator("encut_ev")
    @classmethod
    def _check_encut_ev(cls, value: float | None) -> float | None:
        if value is None:
            return None
        number = _require_finite(value, "encut_ev")
        if not 100.0 <= number <= 2000.0:
            raise ValueError("encut_ev must be within [100.0, 2000.0].")
        return 0.0 if number == 0.0 else number

    @field_validator("encut_values_ev")
    @classmethod
    def _check_encut_values(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        if not 2 <= len(value) <= 20:
            raise ValueError("encut_values_ev must contain 2..20 values.")
        parsed = [_require_finite(item, "encut_values_ev") for item in value]
        if any(not 100.0 <= item <= 2000.0 for item in parsed):
            raise ValueError("encut_values_ev entries must be within [100.0, 2000.0].")
        if any(parsed[i] >= parsed[i + 1] for i in range(len(parsed) - 1)):
            raise ValueError("encut_values_ev must be strictly increasing.")
        return parsed

    @field_validator("kmesh", mode="before")
    @classmethod
    def _check_kmesh(cls, value: Any) -> list[int] | None:
        if value is None:
            return None
        if not isinstance(value, list):
            raise ValueError("kmesh must be a list of 3 integers.")
        return _check_kgrid(value, "kmesh")

    @field_validator("kmesh_values", mode="before")
    @classmethod
    def _check_kmesh_values(cls, value: Any) -> list[list[int]] | None:
        if value is None:
            return None
        if not isinstance(value, list) or not 2 <= len(value) <= 20:
            raise ValueError("kmesh_values must contain 2..20 grids.")
        parsed: list[list[int]] = []
        seen: set[tuple[int, int, int]] = set()
        for entry in value:
            if not isinstance(entry, list):
                raise ValueError("Each kmesh_values entry must be a list of 3 integers.")
            grid = _check_kgrid(entry, "kmesh_values")
            key = (grid[0], grid[1], grid[2])
            if key in seen:
                raise ValueError("kmesh_values must not contain duplicate grids.")
            seen.add(key)
            parsed.append(grid)
        return parsed

    @field_validator("kmesh_shift")
    @classmethod
    def _check_kmesh_shift(cls, value: list[float]) -> list[float]:
        if len(value) != 3:
            raise ValueError("kmesh_shift must contain exactly 3 numbers.")
        parsed = [_require_finite(item, "kmesh_shift") for item in value]
        if any(not -0.5 <= item <= 0.5 for item in parsed):
            raise ValueError("kmesh_shift entries must be within [-0.5, 0.5].")
        return [0.0 if item == 0.0 else item for item in parsed]

    @field_validator("lattice_scales")
    @classmethod
    def _check_lattice_scales(cls, value: list[float] | None) -> list[float] | None:
        if value is None:
            return None
        if not 2 <= len(value) <= 20:
            raise ValueError("lattice_scales must contain 2..20 values.")
        parsed = [_require_finite(item, "lattice_scales") for item in value]
        if any(not 0.80 <= item <= 1.20 for item in parsed):
            raise ValueError("lattice_scales entries must be within [0.80, 1.20].")
        if any(parsed[i] >= parsed[i + 1] for i in range(len(parsed) - 1)):
            raise ValueError("lattice_scales must be strictly increasing.")
        return parsed

    @field_validator("ediff")
    @classmethod
    def _check_ediff(cls, value: float) -> float:
        number = _require_finite(value, "ediff")
        if not 1e-9 <= number <= 1e-2:
            raise ValueError("ediff must be within [1e-9, 1e-2].")
        return number

    @field_validator("sigma")
    @classmethod
    def _check_sigma(cls, value: float | None) -> float | None:
        if value is None:
            return None
        number = _require_finite(value, "sigma")
        if not 0.001 <= number <= 0.5:
            raise ValueError("sigma must be within [0.001, 0.5].")
        return number

    @field_validator("ediffg")
    @classmethod
    def _check_ediffg(cls, value: float | None) -> float | None:
        if value is None:
            return None
        number = _require_finite(value, "ediffg")
        if number == 0.0 or not -1.0 <= number <= 1.0:
            raise ValueError("ediffg must be finite, nonzero, and within [-1.0, 1.0].")
        return number

    @field_validator("nsw")
    @classmethod
    def _check_nsw_bounds(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if type(value) is not int or not 0 <= value <= 1000:
            raise ValueError("nsw must be an integer within [0, 1000].")
        return value

    @field_validator("nedos")
    @classmethod
    def _check_nedos(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if type(value) is not int or not 301 <= value <= 20001:
            raise ValueError("nedos must be an integer within [301, 20001].")
        return value

    @field_validator("ncore")
    @classmethod
    def _check_ncore(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if type(value) is not int or not 1 <= value <= 64:
            raise ValueError("ncore must be an integer within [1, 64].")
        return value

    @field_validator("rationale_note")
    @classmethod
    def _check_rationale_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if len(value) > 500 or any(ord(ch) < 0x20 for ch in value):
            raise ValueError("rationale_note must be at most 500 printable characters without control characters.")
        cleaned = value.strip()
        return cleaned or None

    @model_validator(mode="after")
    def _check_cross_fields(self) -> DerivedInputsSpec:
        # Legacy v1.0 guard: forbid v1.1-only fields on frozen v1.0 specs.
        if self.recipe_version == "1.0":
            v11_violations = (
                self.calculation_type == "freq"
                or self.ivdw == 10
                or self.ibrion == 5
                or self.nfree is not None
                or self.potim is not None
                or self.ldipol is not None
                or self.idipol is not None
                or self.dipol is not None
                or self.magmom is not None
                or self.nupdown is not None
                or self.source_run_id is not None
                or self.require_source_converged is False
            )
            if v11_violations:
                raise ValueError("v1.1 derived_inputs features require recipe_version='1.1'.")

        # Scan mode cross checks
        if self.scan_mode == "encut":
            if self.encut_ev is not None or self.encut_values_ev is None:
                raise ValueError("scan_mode='encut' requires encut_values_ev and forbids encut_ev.")
        elif self.encut_values_ev is not None:
            raise ValueError("encut_values_ev is only valid when scan_mode='encut'.")

        if self.scan_mode == "kmesh":
            if self.kmesh is not None or self.kmesh_values is None:
                raise ValueError("scan_mode='kmesh' requires kmesh_values and forbids kmesh.")
        elif self.kmesh_values is not None:
            raise ValueError("kmesh_values is only valid when scan_mode='kmesh'.")

        if self.scan_mode == "lattice":
            if self.lattice_scales is None:
                raise ValueError("scan_mode='lattice' requires lattice_scales.")
        elif self.lattice_scales is not None:
            raise ValueError("lattice_scales is only valid when scan_mode='lattice'.")

        # Smearing cross check
        if self.ismear == -5 and self.sigma is not None:
            raise ValueError("sigma cannot be set when ismear=-5.")

        # Dipole correction cross checks
        if self.ldipol is True:
            if self.idipol is None:
                raise ValueError("ldipol=True requires idipol in {1, 2, 3, 4}.")
        else:
            if self.idipol is not None or self.dipol is not None:
                raise ValueError("idipol and dipol require ldipol=True.")

        # Collinear spin cross checks
        if self.ispin != 2 and (self.magmom is not None or self.nupdown is not None):
            raise ValueError("magmom and nupdown require ispin=2.")

        # Source run chaining cross checks
        if self.source_run_id is not None:
            if self.source_workspace_id is not None or self.source_calculation_path != ".":
                raise ValueError("source_run_id cannot be combined with source_workspace_id or source_calculation_path.")
        elif not self.require_source_converged:
            raise ValueError("require_source_converged=False is only valid with source_run_id.")

        # Calculation type cross checks
        if self.calculation_type == "freq":
            if self.scan_mode != "single":
                raise ValueError("calculation_type='freq' requires scan_mode='single'.")
            if self.ibrion not in {None, 5}:
                raise ValueError("ibrion must be omitted or 5 for calculation_type='freq'.")
            if self.nsw not in {None, 1}:
                raise ValueError("nsw must be omitted or 1 for calculation_type='freq'.")
            if self.isif is not None:
                raise ValueError("isif cannot be set for calculation_type='freq'.")
            if self.ediffg is not None:
                raise ValueError("ediffg cannot be set for calculation_type='freq'.")
        else:
            if self.nfree is not None or self.potim is not None:
                raise ValueError("nfree and potim are only valid for calculation_type='freq'.")
            if self.ibrion == 5:
                raise ValueError("ibrion=5 is only valid for calculation_type='freq'.")
            if self.calculation_type in {"static", "dos"}:
                if self.nsw not in {None, 0}:
                    raise ValueError(f"nsw must be omitted or 0 for calculation_type={self.calculation_type!r}.")
                if self.ibrion not in {None, -1}:
                    raise ValueError(f"ibrion must be omitted or -1 for calculation_type={self.calculation_type!r}.")
                if self.isif is not None:
                    raise ValueError(f"isif cannot be set for calculation_type={self.calculation_type!r}.")
                if self.ediffg is not None:
                    raise ValueError(f"ediffg cannot be set for calculation_type={self.calculation_type!r}.")
            else:
                if self.nsw is not None and self.nsw < 1:
                    raise ValueError(f"nsw must be >= 1 for calculation_type={self.calculation_type!r}.")
                if self.ibrion == -1:
                    raise ValueError(f"ibrion=-1 is not allowed for calculation_type={self.calculation_type!r}.")
                expected_isif = 2 if self.calculation_type == "relax" else 3
                if self.isif is not None and self.isif != expected_isif:
                    raise ValueError(f"isif must be {expected_isif} for calculation_type={self.calculation_type!r}.")

        # Optional Slurm preview pairing
        if (self.compute_profile_id is None) != (self.compute_resources is None):
            raise ValueError("compute_profile_id and compute_resources must both be set or both omitted.")
        return self

    def effective_source_workspace_id(self) -> str:
        return self.source_workspace_id or self.workspace_id


WorkflowSpec = RelaxToStaticSpec | ElectronicBundleSpec | DerivedInputsSpec


class WorkflowStepRecord(BaseModel):
    """Status and immutable artifact binding for one recipe step."""

    model_config = ConfigDict(extra="forbid")

    step_id: str
    command: str
    status: _STEP_STATUS = "pending"
    artifact_relative_path: str | None = None
    artifact_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    warnings_count: int = Field(default=0, ge=0)
    reused: bool = False
    updated_at: str | None = None


class WorkflowApprovalRecord(BaseModel):
    """Approval bound to one frozen recipe specification digest."""

    model_config = ConfigDict(extra="forbid")

    spec_sha256: str = Field(pattern=_SHA256_PATTERN)
    approved_at: str
    actor_kind: ActorKind
    consumed: bool = False
    consumed_at: str | None = None
    reason: str | None = None


class WorkflowReviewRecord(BaseModel):
    """Human/reviewer judgment bound to one frozen recipe manifest digest."""

    model_config = ConfigDict(extra="forbid")

    gate: JudgmentGate
    decision: ReviewDecision
    manifest_sha256: str = Field(pattern=_SHA256_PATTERN)
    reviewed_at: str
    actor_kind: ActorKind
    note: str = Field(min_length=1, max_length=1000)


class LinkedComputeRun(BaseModel):
    """Offline-verified reference to a published local Slurm run archive."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    plan_sha256: str = Field(pattern=_SHA256_PATTERN)
    manifest_sha256: str = Field(pattern=_SHA256_PATTERN)
    schema_version: str
    linked_at: str


class WorkflowStateRecord(BaseModel):
    """Current task-board state persisted at ``runs/<task>/workflow_state.json``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = WORKFLOW_SCHEMA_VERSION
    workbench_version: str
    workspace_id: str
    task_name: str
    recipe_name: str
    recipe_version: str
    spec_sha256: str = Field(pattern=_SHA256_PATTERN)
    require_approval: bool = False
    state: WorkflowState
    execution_status: _EXEC_STATUS = "not_started"
    visual_reviewed: bool = False
    pending_gates: list[JudgmentGate] = Field(default_factory=list)
    steps: list[WorkflowStepRecord] = Field(default_factory=list)
    manifest_relative_path: str | None = None
    manifest_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    exported_manifests: list[dict[str, Any]] = Field(default_factory=list)
    sumo_manifests: list[dict[str, Any]] = Field(default_factory=list)
    derived_bundle_manifest: dict[str, Any] | None = None
    linked_compute_runs: list[LinkedComputeRun] = Field(default_factory=list)
    approval: WorkflowApprovalRecord | None = None
    reviews: list[WorkflowReviewRecord] = Field(default_factory=list)
    created_at: str
    updated_at: str
    last_event_seq: int = Field(default=0, ge=0)
    last_event_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)


class WorkflowEventRecord(BaseModel):
    """One append-only hash-chained entry in ``runs/<task>/events.jsonl``."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"] = WORKFLOW_SCHEMA_VERSION
    seq: int = Field(ge=1)
    ts: str
    event_type: str
    actor_kind: ActorKind
    from_state: WorkflowState | None = None
    to_state: WorkflowState
    spec_sha256: str = Field(pattern=_SHA256_PATTERN)
    step_id: str | None = None
    command: str | None = None
    status: str | None = None
    artifact_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    gate: JudgmentGate | None = None
    decision: ReviewDecision | None = None
    note: str | None = None
    prev_event_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    event_sha256: str = Field(pattern=_SHA256_PATTERN)
