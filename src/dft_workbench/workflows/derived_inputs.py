"""Controlled offline VASP derived input generation and independent verification (ADR 0029).

This module lives in the trusted local ``workflows`` layer, performs zero static
imports from ``dft_workbench.plugins.*``, never reads or creates ``POTCAR``
files/bodies, never opens SSH connections, and publishes all outputs via
``publish_recipe_artifact`` (no-replace) under ``runs/<task>/recipe/derived_inputs/``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
from pathlib import Path
from typing import Any

from ..compute_admin.config import load_compute_config, profile_or_error
from ..compute_admin.paths import is_link_like, reject_link_chain
from ..compute_admin.plans import PlanResources, render_script, validate_resources
from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError
from ..core.runtime import WORKBENCH_VERSION, Runtime
from ..core.security import safe_relative_path
from ..workspace_layout.paths import _validate_output_path
from ..workspace_layout.publication import _read_verified_file
from .board import canonical_json_bytes, publish_recipe_artifact, sha256_bytes, utc_now
from .models import DerivedInputsSpec

DERIVED_INPUT_SCHEMA_VERSION = "derived-input-1.0"
DERIVED_BUNDLE_SCHEMA_VERSION = "derived-input-bundle-1.0"
DERIVED_INPUTS_DIR_RELATIVE = "recipe/derived_inputs"
DERIVED_BUNDLE_MANIFEST_RELATIVE = "recipe/derived_inputs/bundle_manifest.json"
MAX_DERIVED_FILE_BYTES = 8 * 1024 * 1024

_MAX_ATOMS = 4096
_READ_PAGE_LIMIT = 256
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CASE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_INCAR_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")
_SBATCH_RE = re.compile(r"^#SBATCH\s+--([a-z-]+)=(.+)$")
_REL_TOL = 1e-12
_ABS_TOL = 1e-12
_DEFAULT_ENCUT_EV = 520.0
_DEFAULT_KMESH = (4, 4, 4)


def _lattice_det(matrix: list[list[float]]) -> float:
    a, b, c = matrix
    return math.fsum(
        a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] - b[(i + 2) % 3] * c[(i + 1) % 3])
        for i in range(3)
    )


def _validate_lattice(raw: Any) -> list[list[float]]:
    if not isinstance(raw, list) or len(raw) != 3:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure lattice must be a 3x3 matrix.")
    matrix: list[list[float]] = []
    for row in raw:
        if not isinstance(row, list) or len(row) != 3:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure lattice row must have 3 values.")
        vals: list[float] = []
        for entry in row:
            if isinstance(entry, bool) or not isinstance(entry, (int, float)) or not math.isfinite(float(entry)):
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure lattice contains invalid numbers.")
            vals.append(0.0 if float(entry) == 0.0 else float(entry))
        matrix.append(vals)
    norms = [math.hypot(*row) for row in matrix]
    if any(norm < 1e-6 or norm > 1e6 for norm in norms):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure lattice vectors are out of bounds.")
    det = _lattice_det(matrix)
    if not math.isfinite(det) or abs(det) <= max(1e-24, 1e-9 * math.prod(norms)):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure lattice is degenerate.")
    return matrix


def _validate_vec3(raw: Any, label: str) -> list[float]:
    if not isinstance(raw, list) or len(raw) != 3:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, f"{label} must contain 3 numeric entries.")
    vals: list[float] = []
    for entry in raw:
        if isinstance(entry, bool) or not isinstance(entry, (int, float)) or not math.isfinite(float(entry)):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, f"{label} contains non-finite numbers.")
        vals.append(0.0 if float(entry) == 0.0 else float(entry))
    return vals


def _group_species_runs(elements: list[str]) -> tuple[list[str], list[int]]:
    order: list[str] = []
    counts: list[int] = []
    for element in elements:
        if order and order[-1] == element:
            counts[-1] += 1
        else:
            order.append(element)
            counts.append(1)
    return order, counts


def _source_call_params(spec: DerivedInputsSpec, *, offset: int, limit: int, expected_id: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "workspace_id": spec.effective_source_workspace_id(),
        "calculation_path": spec.source_calculation_path,
        "source": spec.source_structure,
        "offset": offset,
        "limit": limit,
    }
    if expected_id is not None:
        params["expected_id"] = expected_id
    return params


def read_source_structure_via_runtime(runtime: Runtime, spec: DerivedInputsSpec) -> dict[str, Any]:
    """Read and validate the complete source structure exclusively via ``Runtime.call``."""
    envelope = runtime.call("vasp.read_structure", _source_call_params(spec, offset=0, limit=_READ_PAGE_LIMIT))
    payload = envelope.to_jsonable()
    status = payload.get("status")
    if status not in {"ok", "partial"}:
        errors = payload.get("errors") or []
        first_err = errors[0] if errors and isinstance(errors[0], dict) else {}
        raise WorkbenchError(
            first_err.get("code", ErrorCode.CALCULATION_INVALID),
            first_err.get("message", "Could not read source structure via vasp.read_structure."),
        )

    data = payload.get("data")
    if not isinstance(data, dict) or data.get("layout_version") != "structure-1":
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure response has an unsupported layout.")

    dataset_id = data.get("dataset_id")
    atom_count = data.get("atom_count")
    source_files = data.get("source_files")
    selective = data.get("selective_dynamics")
    if (
        not isinstance(dataset_id, str)
        or _SHA256_RE.fullmatch(dataset_id) is None
        or type(atom_count) is not int
        or not 1 <= atom_count <= _MAX_ATOMS
        or type(selective) is not bool
        or not isinstance(source_files, list)
        or len(source_files) != 1
        or not isinstance(source_files[0], dict)
    ):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure metadata is invalid.")

    source_entry = source_files[0]
    src_sha = source_entry.get("sha256")
    src_size = source_entry.get("size_bytes")
    src_rel = source_entry.get("relative_path") or source_entry.get("name")
    if (
        not isinstance(src_sha, str)
        or _SHA256_RE.fullmatch(src_sha) is None
        or type(src_size) is not int
        or src_size < 0
        or not isinstance(src_rel, str)
    ):
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure file identity is incomplete.")

    lattice = _validate_lattice(data.get("lattice_A"))
    formula = data.get("formula") if isinstance(data.get("formula"), str) else ""
    warnings = [str(item) for item in (payload.get("warnings") or []) if isinstance(item, str)]

    collected: list[dict[str, Any]] = []
    offset = 0
    current_data = data
    while True:
        rows = current_data.get("rows")
        if not isinstance(rows, list) or not rows:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure page returned no rows.")
        collected.extend(rows)
        if len(collected) > atom_count:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure returned more sites than declared.")
        next_offset = current_data.get("next_offset")
        if next_offset is None:
            break
        if type(next_offset) is not int or next_offset != len(collected):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure pagination cursor is inconsistent.")
        offset = next_offset
        page_env = runtime.call(
            "vasp.read_structure",
            _source_call_params(spec, offset=offset, limit=_READ_PAGE_LIMIT, expected_id=dataset_id),
        )
        page_payload = page_env.to_jsonable()
        if page_payload.get("status") not in {"ok", "partial"} or not isinstance(page_payload.get("data"), dict):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure continuation page failed.")
        current_data = page_payload["data"]
        if current_data.get("dataset_id") != dataset_id or current_data.get("atom_count") != atom_count:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure changed during pagination.")
        for item in page_payload.get("warnings") or []:
            if isinstance(item, str) and item not in warnings:
                warnings.append(item)

    if len(collected) != atom_count:
        raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure site count does not match atom_count.")

    sites: list[dict[str, Any]] = []
    elements: list[str] = []
    for expected_index, row in enumerate(collected, start=1):
        if not isinstance(row, dict) or row.get("site_index") != expected_index:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure site indices are not contiguous.")
        element = row.get("element")
        if not isinstance(element, str) or re.fullmatch(r"^[A-Z][a-z]?$", element) is None:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source structure contains an invalid element symbol.")
        frac = _validate_vec3(row.get("fractional"), "fractional coordinates")
        movable = row.get("movable")
        if selective:
            if not isinstance(movable, list) or len(movable) != 3 or any(type(flag) is not bool for flag in movable):
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Source selective dynamics flags are invalid.")
            movable_out: list[bool] | None = list(movable)
        else:
            if movable is not None:
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Unexpected movable flags without selective dynamics.")
            movable_out = None
        elements.append(element)
        sites.append(
            {
                "site_index": expected_index,
                "element": element,
                "fractional": frac,
                "movable": movable_out,
            }
        )

    species_order, species_counts = _group_species_runs(elements)
    return {
        "schema_version": "source-structure-1.0",
        "source_status": status,
        "dataset_id": dataset_id,
        "source_file": {
            "relative_path": src_rel,
            "role": spec.source_structure,
            "size_bytes": src_size,
            "sha256": src_sha,
        },
        "formula": formula,
        "atom_count": atom_count,
        "lattice_A": lattice,
        "selective_dynamics": selective,
        "species_order": species_order,
        "species_counts": species_counts,
        "sites": sites,
        "warnings": warnings,
    }


def validate_potcar_aliases(potcar_aliases: dict[str, str], species_order: list[str]) -> list[str]:
    """Ensure ``potcar_aliases`` exactly covers the unique elements in ``species_order``."""
    required = set(species_order)
    provided = set(potcar_aliases.keys())
    if required != provided:
        missing = sorted(required - provided)
        extra = sorted(provided - required)
        parts: list[str] = []
        if missing:
            parts.append(f"missing: {', '.join(missing)}")
        if extra:
            parts.append(f"extra: {', '.join(extra)}")
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID,
            f"potcar_aliases must exactly match source structure elements ({'; '.join(parts)}).",
        )
    return [potcar_aliases[element] for element in species_order]


def _scale_lattice(lattice: list[list[float]], scale: float) -> list[list[float]]:
    return [
        [0.0 if val * scale == 0.0 else float(val * scale) for val in row]
        for row in lattice
    ]


def _fmt_coord(value: float) -> str:
    normalized = 0.0 if value == 0.0 else float(value)
    return f"{normalized:.16f}"


def _fmt_incar_float(value: float) -> str:
    normalized = 0.0 if value == 0.0 else float(value)
    return repr(normalized)


def render_poscar(structure: dict[str, Any], *, scale: float, case_id: str) -> bytes:
    """Render a deterministic LF-only VASP 5 POSCAR with scaled lattice and preserved fractional coords."""
    scaled = _scale_lattice(structure["lattice_A"], scale)
    lines = [
        f"{case_id} generated by DFT Workbench (ADR 0029)",
        "1.0000000000000000",
    ]
    for row in scaled:
        lines.append(f"  {_fmt_coord(row[0])}  {_fmt_coord(row[1])}  {_fmt_coord(row[2])}")
    lines.append("  " + "  ".join(structure["species_order"]))
    lines.append("  " + "  ".join(str(count) for count in structure["species_counts"]))
    if structure["selective_dynamics"]:
        lines.append("Selective dynamics")
    lines.append("Direct")
    for site in structure["sites"]:
        fx, fy, fz = site["fractional"]
        line = f"  {_fmt_coord(fx)}  {_fmt_coord(fy)}  {_fmt_coord(fz)}"
        if structure["selective_dynamics"]:
            flags = " ".join("T" if flag else "F" for flag in site["movable"])
            line = f"{line}  {flags}"
        lines.append(line)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _param_entry(key: str, value: Any, formatted: str, source: str, rationale: str) -> dict[str, Any]:
    return {
        "key": key,
        "value": value,
        "formatted": formatted,
        "source": source,
        "rationale": rationale,
    }


def build_incar_parameters(spec: DerivedInputsSpec, *, encut_ev: float) -> list[dict[str, Any]]:
    """Build deterministic typed INCAR tags with per-parameter machine-readable rationale."""
    fields_set = spec.model_fields_set
    calc = spec.calculation_type
    params: list[dict[str, Any]] = []

    params.append(
        _param_entry("SYSTEM", f"dftw_{calc}", f"dftw_{calc}", "template", f"Deterministic label for {calc} calculation.")
    )
    params.append(
        _param_entry(
            "PREC",
            spec.prec,
            spec.prec,
            "user_override" if "prec" in fields_set else "default",
            "Precision setting controlling FFT grids and augmentation accuracy.",
        )
    )
    encut_source = (
        "scan_point"
        if spec.scan_mode == "encut"
        else ("user_override" if spec.encut_ev is not None else "default")
    )
    encut_rationale = (
        "Plane-wave cutoff varied as an ENCUT convergence scan point."
        if spec.scan_mode == "encut"
        else "Plane-wave cutoff energy in eV."
    )
    encut_norm = 0.0 if encut_ev == 0.0 else float(encut_ev)
    params.append(_param_entry("ENCUT", encut_norm, _fmt_incar_float(encut_norm), encut_source, encut_rationale))
    params.append(
        _param_entry(
            "EDIFF",
            spec.ediff,
            _fmt_incar_float(spec.ediff),
            "user_override" if "ediff" in fields_set else "default",
            "Electronic SCF energy convergence threshold in eV.",
        )
    )
    params.append(
        _param_entry(
            "NELM",
            spec.nelm,
            str(spec.nelm),
            "user_override" if "nelm" in fields_set else "default",
            "Maximum number of electronic self-consistency iterations.",
        )
    )
    params.append(
        _param_entry(
            "ALGO",
            spec.algo,
            spec.algo,
            "user_override" if "algo" in fields_set else "default",
            "Electronic minimization algorithm.",
        )
    )
    params.append(
        _param_entry(
            "LREAL",
            spec.lreal,
            spec.lreal,
            "user_override" if "lreal" in fields_set else "default",
            "Projection operator evaluation mode (reciprocal space False is exact for small cells).",
        )
    )
    params.append(
        _param_entry(
            "ISPIN",
            spec.ispin,
            str(spec.ispin),
            "user_override" if "ispin" in fields_set else "default",
            "Spin polarization switch (1 non-spin-polarized, 2 collinear spin-polarized).",
        )
    )
    params.append(
        _param_entry(
            "ISMEAR",
            spec.ismear,
            str(spec.ismear),
            "user_override" if "ismear" in fields_set else "default",
            "Brillouin-zone smearing / integration method.",
        )
    )
    if spec.ismear != -5:
        sigma_val = spec.sigma if spec.sigma is not None else 0.05
        params.append(
            _param_entry(
                "SIGMA",
                sigma_val,
                _fmt_incar_float(sigma_val),
                "user_override" if spec.sigma is not None else "default",
                "Smearing width in eV for electronic occupations.",
            )
        )
    if spec.gga is not None:
        params.append(
            _param_entry(
                "GGA",
                spec.gga,
                spec.gga,
                "user_override" if "gga" in fields_set else "default",
                "Semilocal exchange-correlation functional tag.",
            )
        )
    if spec.ivdw is not None:
        params.append(
            _param_entry("IVDW", spec.ivdw, str(spec.ivdw), "user_override", "Dispersion correction scheme.")
        )

    if calc in {"static", "dos"}:
        params.append(_param_entry("IBRION", -1, "-1", "user_override" if spec.ibrion is not None else "template", "No ionic updates for static/DOS calculation."))
        params.append(_param_entry("NSW", 0, "0", "user_override" if spec.nsw is not None else "template", "Zero ionic steps for static/DOS calculation."))
    else:
        ibrion_val = spec.ibrion if spec.ibrion is not None else 2
        nsw_val = spec.nsw if spec.nsw is not None else 100
        isif_val = spec.isif if spec.isif is not None else (2 if calc == "relax" else 3)
        ediffg_val = spec.ediffg if spec.ediffg is not None else -0.02
        params.append(
            _param_entry(
                "IBRION",
                ibrion_val,
                str(ibrion_val),
                "user_override" if spec.ibrion is not None else "template",
                "Ionic relaxation algorithm (2 = conjugate gradient, 1 = quasi-Newton).",
            )
        )
        params.append(
            _param_entry(
                "NSW",
                nsw_val,
                str(nsw_val),
                "user_override" if spec.nsw is not None else "template",
                "Maximum number of ionic relaxation steps.",
            )
        )
        params.append(
            _param_entry(
                "ISIF",
                isif_val,
                str(isif_val),
                "user_override" if spec.isif is not None else "template",
                "Degrees of freedom relaxed (2 = ions only, 3 = ions + cell).",
            )
        )
        params.append(
            _param_entry(
                "EDIFFG",
                ediffg_val,
                _fmt_incar_float(ediffg_val),
                "user_override" if spec.ediffg is not None else "template",
                "Ionic convergence criterion (negative = max force in eV/A).",
            )
        )

    if spec.lorbit is not None:
        params.append(_param_entry("LORBIT", spec.lorbit, str(spec.lorbit), "user_override", "Projected DOS/orbital output mode."))
    elif calc == "dos":
        params.append(_param_entry("LORBIT", 11, "11", "template", "Write lm-decomposed PROCAR/DOSCAR projections for DOS analysis."))

    if spec.nedos is not None:
        params.append(_param_entry("NEDOS", spec.nedos, str(spec.nedos), "user_override", "Number of grid points for DOS output."))
    elif calc == "dos":
        params.append(_param_entry("NEDOS", 2001, "2001", "template", "Dense DOS energy grid for electronic analysis."))

    params.append(
        _param_entry(
            "LWAVE",
            spec.lwave,
            ".TRUE." if spec.lwave else ".FALSE.",
            "user_override" if "lwave" in fields_set else "default",
            "Control writing of WAVECAR (disabled by default to save disk).",
        )
    )
    params.append(
        _param_entry(
            "LCHARG",
            spec.lcharg,
            ".TRUE." if spec.lcharg else ".FALSE.",
            "user_override" if "lcharg" in fields_set else "default",
            "Control writing of CHGCAR/CHG (disabled by default to save disk).",
        )
    )
    if spec.ncore is not None:
        params.append(_param_entry("NCORE", spec.ncore, str(spec.ncore), "user_override", "MPI parallelization band group factor."))
    return params


def render_incar(params: list[dict[str, Any]], *, case_id: str, calc_type: str) -> bytes:
    """Render deterministic LF-only INCAR bytes."""
    lines = [f"# Generated by DFT Workbench (ADR 0029) case={case_id} type={calc_type}"]
    for item in params:
        lines.append(f"{item['key']} = {item['formatted']}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_kpoints(scheme: str, grid: list[int], shift: list[float], *, case_id: str) -> bytes:
    """Render a deterministic LF-only 5-line VASP automatic KPOINTS file."""
    lines = [
        f"{case_id} generated by DFT Workbench (ADR 0029)",
        "0",
        scheme,
        f"{grid[0]} {grid[1]} {grid[2]}",
        f"{_fmt_incar_float(shift[0])} {_fmt_incar_float(shift[1])} {_fmt_incar_float(shift[2])}",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def render_slurm_preview(
    config: Config,
    spec: DerivedInputsSpec,
    *,
    case_id: str,
    spec_sha256: str,
) -> tuple[bytes, dict[str, Any]]:
    """Render a preview-only Slurm script without SSH or ledger mutation."""
    assert spec.compute_profile_id is not None and spec.compute_resources is not None
    compute_cfg = load_compute_config(config.home)
    profile = profile_or_error(compute_cfg, spec.compute_profile_id)
    resources = PlanResources(
        nodes=spec.compute_resources.nodes,
        mpi_ranks=spec.compute_resources.mpi_ranks,
        threads_per_rank=spec.compute_resources.threads_per_rank,
        memory_mib_per_node=spec.compute_resources.memory_mib_per_node,
        walltime_min=spec.compute_resources.walltime_min,
    )
    validate_resources(profile, resources)
    preview_run_id = hashlib.sha256(f"{spec_sha256}:{case_id}".encode()).hexdigest()[:32]
    script_bytes = render_script(profile, resources, preview_run_id)
    meta = {
        "profile_id": spec.compute_profile_id,
        "partition": profile.partition,
        "preview_run_id": preview_run_id,
        "resources": resources.model_dump(mode="json"),
        "script_sha256": sha256_bytes(script_bytes),
    }
    return script_bytes, meta


def _build_scan_cases(spec: DerivedInputsSpec) -> list[dict[str, Any]]:
    base_encut = spec.encut_ev if spec.encut_ev is not None else _DEFAULT_ENCUT_EV
    base_kmesh = list(spec.kmesh) if spec.kmesh is not None else list(_DEFAULT_KMESH)
    if spec.scan_mode == "single":
        return [{"case_id": "case_01_single", "encut_ev": base_encut, "kmesh": base_kmesh, "lattice_scale": 1.0, "scan_value": None}]
    if spec.scan_mode == "encut":
        assert spec.encut_values_ev is not None
        cases: list[dict[str, Any]] = []
        for idx, encut in enumerate(spec.encut_values_ev, start=1):
            label = f"{int(encut)}" if float(encut).is_integer() else f"{encut:.2f}".replace(".", "p")
            cases.append(
                {
                    "case_id": f"case_{idx:02d}_encut_{label}",
                    "encut_ev": float(encut),
                    "kmesh": base_kmesh,
                    "lattice_scale": 1.0,
                    "scan_value": float(encut),
                }
            )
        return cases
    if spec.scan_mode == "kmesh":
        assert spec.kmesh_values is not None
        return [
            {
                "case_id": f"case_{idx:02d}_k_{g[0]}x{g[1]}x{g[2]}",
                "encut_ev": base_encut,
                "kmesh": list(g),
                "lattice_scale": 1.0,
                "scan_value": list(g),
            }
            for idx, g in enumerate(spec.kmesh_values, start=1)
        ]
    assert spec.lattice_scales is not None
    return [
        {
            "case_id": f"case_{idx:02d}_scale_{scale:.4f}".replace(".", "p"),
            "encut_ev": base_encut,
            "kmesh": base_kmesh,
            "lattice_scale": float(scale),
            "scan_value": float(scale),
        }
        for idx, scale in enumerate(spec.lattice_scales, start=1)
    ]


def _scientific_advisories(spec: DerivedInputsSpec, structure: dict[str, Any], cases: list[dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    if structure.get("source_status") == "partial":
        warnings.append("source_structure_partial: Source structure read returned partial status; verify geometry caveats.")
    if any(case["encut_ev"] < 300.0 for case in cases):
        warnings.append("low_encut_advisory: ENCUT below 300 eV may under-converge typical PAW datasets.")
    if spec.ispin == 2:
        warnings.append("spin_polarized_no_magmom_advisory: ISPIN=2 without explicit MAGMOM uses default initial moments.")
    if spec.calculation_type == "cell_relax" and structure["selective_dynamics"]:
        warnings.append("selective_dynamics_with_cell_relax_advisory: Combining ISIF=3 cell relaxation with Selective dynamics requires physical review.")
    if spec.ismear == -5 and any(min(case["kmesh"]) < 4 for case in cases):
        warnings.append("tetrahedron_coarse_kmesh_advisory: ISMEAR=-5 with a coarse k-mesh (<4 along an axis) may be unreliable.")
    return warnings


def _parse_poscar_bytes(data: bytes) -> dict[str, Any]:
    if not data or b"\r" in data or not data.endswith(b"\n"):
        raise ValueError("POSCAR must be non-empty LF-terminated UTF-8.")
    lines = data.decode("utf-8", errors="strict")[:-1].split("\n")
    if len(lines) < 9:
        raise ValueError("POSCAR is truncated.")
    scale = float(lines[1].strip())
    if not math.isfinite(scale) or scale == 0.0:
        raise ValueError("POSCAR scale must be finite and nonzero.")
    lattice: list[list[float]] = []
    for row_line in lines[2:5]:
        parts = row_line.split()
        if len(parts) != 3:
            raise ValueError("POSCAR lattice row must have 3 floats.")
        vals = [float(tok) * scale for tok in parts]
        if any(not math.isfinite(v) for v in vals):
            raise ValueError("POSCAR lattice contains non-finite numbers.")
        lattice.append([0.0 if v == 0.0 else v for v in vals])
    norms = [math.hypot(*r) for r in lattice]
    if any(n < 1e-6 or n > 1e6 for n in norms) or abs(_lattice_det(lattice)) <= max(1e-24, 1e-9 * math.prod(norms)):
        raise ValueError("POSCAR lattice is degenerate.")
    species_order = lines[5].split()
    counts_raw = lines[6].split()
    if not species_order or len(species_order) != len(counts_raw):
        raise ValueError("POSCAR species and count lines disagree.")
    counts = [int(tok) for tok in counts_raw]
    if any(c < 1 for c in counts) or sum(counts) > _MAX_ATOMS:
        raise ValueError("POSCAR counts are invalid.")
    idx = 7
    selective = lines[idx].strip().lower() == "selective dynamics"
    if selective:
        idx += 1
    if idx >= len(lines) or lines[idx].strip().lower() != "direct":
        raise ValueError("POSCAR must use Direct coordinates.")
    idx += 1
    total = sum(counts)
    if idx + total != len(lines):
        raise ValueError("POSCAR coordinate row count mismatch.")
    coords: list[list[float]] = []
    flags: list[list[bool]] | None = [] if selective else None
    for row_line in lines[idx : idx + total]:
        parts = row_line.split()
        expected_cols = 6 if selective else 3
        if len(parts) != expected_cols:
            raise ValueError("POSCAR coordinate row shape mismatch.")
        vec = [float(parts[j]) for j in range(3)]
        if any(not math.isfinite(v) for v in vec):
            raise ValueError("POSCAR coordinate is non-finite.")
        coords.append([0.0 if v == 0.0 else v for v in vec])
        if flags is not None:
            if any(tok not in {"T", "F"} for tok in parts[3:6]):
                raise ValueError("POSCAR selective dynamics flags must be T or F.")
            flags.append([tok == "T" for tok in parts[3:6]])
    return {
        "lattice_A": lattice,
        "species_order": species_order,
        "species_counts": counts,
        "selective_dynamics": selective,
        "atom_count": total,
        "fractional": coords,
        "movable": flags,
    }


def _parse_incar_bytes(data: bytes) -> dict[str, str]:
    if not data or b"\r" in data or not data.endswith(b"\n"):
        raise ValueError("INCAR must be non-empty LF-terminated UTF-8.")
    parsed: dict[str, str] = {}
    for raw_line in data.decode("utf-8", errors="strict")[:-1].split("\n"):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise ValueError("Malformed INCAR line without '='.")
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip()
        if _INCAR_KEY_RE.fullmatch(key) is None or not value:
            raise ValueError("Invalid INCAR tag or value.")
        if key in parsed:
            raise ValueError(f"Duplicate INCAR tag: {key}")
        parsed[key] = value
    if not parsed:
        raise ValueError("INCAR contains no parameter tags.")
    return parsed


def _parse_kpoints_bytes(data: bytes) -> dict[str, Any]:
    if not data or b"\r" in data or not data.endswith(b"\n"):
        raise ValueError("KPOINTS must be non-empty LF-terminated UTF-8.")
    lines = data.decode("utf-8", errors="strict")[:-1].split("\n")
    if len(lines) != 5 or lines[1].strip() != "0":
        raise ValueError("KPOINTS must use the 5-line automatic mesh format.")
    scheme = lines[2].strip()
    if scheme not in {"Gamma", "Monkhorst-Pack"}:
        raise ValueError("Unsupported KPOINTS scheme.")
    grid_tokens = lines[3].split()
    shift_tokens = lines[4].split()
    if len(grid_tokens) != 3 or len(shift_tokens) != 3:
        raise ValueError("KPOINTS mesh or shift must have 3 entries.")
    grid = [int(tok) for tok in grid_tokens]
    shift = [float(tok) for tok in shift_tokens]
    if any(g < 1 or g > 64 for g in grid) or any(not math.isfinite(s) or not -0.5 <= s <= 0.5 for s in shift):
        raise ValueError("KPOINTS grid or shift out of bounds.")
    return {
        "scheme": scheme,
        "grid": grid,
        "shift": [0.0 if s == 0.0 else s for s in shift],
    }


def _parse_slurm_preview_bytes(data: bytes) -> dict[str, str]:
    if not data or b"\r" in data or not data.endswith(b"\n"):
        raise ValueError("Slurm preview script must be non-empty LF-terminated UTF-8.")
    lines = data.decode("utf-8", errors="strict")[:-1].split("\n")
    if not lines or lines[0] != "#!/bin/bash":
        raise ValueError("Slurm preview script missing bash shebang.")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        match = _SBATCH_RE.match(line)
        if match is not None:
            headers[match.group(1)] = match.group(2).strip()
    return headers


def _verify_case_semantics(
    manifest: dict[str, Any],
    file_bytes: dict[str, bytes],
) -> None:
    if manifest.get("schema_version") != DERIVED_INPUT_SCHEMA_VERSION:
        raise ValueError("Unexpected derived input manifest schema version.")
    potcar_binding = manifest.get("potcar_binding")
    if not isinstance(potcar_binding, dict) or potcar_binding.get("potcar_file_present") is not False:
        raise ValueError("potcar_binding must explicitly declare potcar_file_present=false.")
    if any(name.lower() == "potcar" or name.lower().startswith("potcar.") for name in file_bytes):
        raise ValueError("POTCAR file is forbidden in derived input directories.")

    # POSCAR semantic check
    expected_poscar = manifest.get("poscar")
    if not isinstance(expected_poscar, dict):
        raise ValueError("Missing poscar metadata in input manifest.")
    parsed_poscar = _parse_poscar_bytes(file_bytes["POSCAR"])
    exp_lat = expected_poscar["scaled_lattice_A"]
    if not all(
        math.isclose(a, b, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
        for lr, rr in zip(exp_lat, parsed_poscar["lattice_A"], strict=True)
        for a, b in zip(lr, rr, strict=True)
    ):
        raise ValueError("POSCAR lattice differs from input manifest.")
    if (
        parsed_poscar["species_order"] != expected_poscar["species_order"]
        or parsed_poscar["species_counts"] != expected_poscar["species_counts"]
        or parsed_poscar["selective_dynamics"] != expected_poscar["selective_dynamics"]
        or parsed_poscar["atom_count"] != expected_poscar["atom_count"]
    ):
        raise ValueError("POSCAR composition or selective dynamics metadata differs.")
    exp_coords = expected_poscar.get("fractional_coordinates")
    if not isinstance(exp_coords, list) or len(exp_coords) != parsed_poscar["atom_count"]:
        raise ValueError("POSCAR coordinate metadata missing or mismatched.")
    for left, right in zip(exp_coords, parsed_poscar["fractional"], strict=True):
        if not all(math.isclose(a, b, rel_tol=_REL_TOL, abs_tol=_ABS_TOL) for a, b in zip(left, right, strict=True)):
            raise ValueError("POSCAR fractional coordinates differ from manifest.")
    if parsed_poscar["selective_dynamics"] and parsed_poscar["movable"] != expected_poscar.get("movable"):
        raise ValueError("POSCAR selective dynamics flags differ from manifest.")

    # INCAR semantic check
    params = manifest.get("parameters")
    if not isinstance(params, list) or not params:
        raise ValueError("Missing INCAR parameters list in input manifest.")
    expected_incar = {str(item["key"]): str(item["formatted"]) for item in params}
    parsed_incar = _parse_incar_bytes(file_bytes["INCAR"])
    if parsed_incar != expected_incar:
        raise ValueError("INCAR tags/values differ from input manifest.")

    # KPOINTS semantic check
    exp_kp = manifest.get("kpoints")
    if not isinstance(exp_kp, dict):
        raise ValueError("Missing kpoints metadata in input manifest.")
    parsed_kp = _parse_kpoints_bytes(file_bytes["KPOINTS"])
    if (
        parsed_kp["scheme"] != exp_kp["scheme"]
        or parsed_kp["grid"] != exp_kp["grid"]
        or not all(
            math.isclose(a, b, rel_tol=_REL_TOL, abs_tol=_ABS_TOL)
            for a, b in zip(parsed_kp["shift"], exp_kp["shift"], strict=True)
        )
    ):
        raise ValueError("KPOINTS settings differ from input manifest.")

    # Optional Slurm preview script semantic check
    slurm_meta = manifest.get("slurm_preview")
    if slurm_meta is not None:
        if "run.sh" not in file_bytes:
            raise ValueError("Missing run.sh for declared slurm_preview.")
        for forbidden_key in ("host", "user", "known_hosts", "identity_file", "vasp_executable", "env_setup_script"):
            if forbidden_key in slurm_meta:
                raise ValueError(f"Forbidden field {forbidden_key} present in slurm_preview manifest.")
        headers = _parse_slurm_preview_bytes(file_bytes["run.sh"])
        res = slurm_meta["resources"]
        expected_headers = {
            "job-name": f"dftw-{slurm_meta['preview_run_id']}",
            "nodes": str(res["nodes"]),
            "ntasks": str(res["mpi_ranks"]),
            "cpus-per-task": str(res["threads_per_rank"]),
            "mem": f"{res['memory_mib_per_node']}M",
            "time": str(res["walltime_min"]),
            "partition": str(slurm_meta["partition"]),
        }
        for key, expected_val in expected_headers.items():
            if headers.get(key) != expected_val:
                raise ValueError(f"Slurm preview header --{key} differs from manifest.")
    elif "run.sh" in file_bytes:
        raise ValueError("Unexpected run.sh without slurm_preview metadata.")


def _recheck_source_identity(runtime: Runtime, spec: DerivedInputsSpec, structure: dict[str, Any]) -> None:
    env = runtime.call("vasp.read_structure", _source_call_params(spec, offset=0, limit=1))
    payload = env.to_jsonable()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    sources = data.get("source_files")
    if (
        payload.get("status") not in {"ok", "partial"}
        or data.get("dataset_id") != structure["dataset_id"]
        or not isinstance(sources, list)
        or len(sources) != 1
        or sources[0].get("sha256") != structure["source_file"]["sha256"]
    ):
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "Source structure changed before derived inputs could be published.",
        )


def generate_derived_inputs_bundle(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    spec: DerivedInputsSpec,
    spec_sha256: str,
    structure: dict[str, Any],
    runtime: Runtime,
) -> dict[str, Any]:
    """Validate, render, self-verify, and publish all derived input cases under ``recipe/derived_inputs/``."""
    ordered_potcars = validate_potcar_aliases(spec.potcar_aliases, structure["species_order"])
    cases = _build_scan_cases(spec)

    # Pre-validate optional Slurm preview profile and resources before publishing anything.
    slurm_previews: dict[str, tuple[bytes, dict[str, Any]]] = {}
    if spec.compute_profile_id is not None:
        for case in cases:
            slurm_previews[case["case_id"]] = render_slurm_preview(
                config, spec, case_id=case["case_id"], spec_sha256=spec_sha256
            )

    _recheck_source_identity(runtime, spec, structure)
    advisories = _scientific_advisories(spec, structure, cases)
    created_at = utc_now()

    published_files: list[dict[str, Any]] = []
    case_entries: list[dict[str, Any]] = []
    for case in cases:
        case_id = case["case_id"]
        if _CASE_ID_RE.fullmatch(case_id) is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Invalid derived case id: {case_id}.")
        case_dir_rel = f"{DERIVED_INPUTS_DIR_RELATIVE}/{case_id}"
        scaled_lattice = _scale_lattice(structure["lattice_A"], case["lattice_scale"])
        poscar_bytes = render_poscar(structure, scale=case["lattice_scale"], case_id=case_id)
        incar_params = build_incar_parameters(spec, encut_ev=case["encut_ev"])
        incar_bytes = render_incar(incar_params, case_id=case_id, calc_type=spec.calculation_type)
        kpoints_bytes = render_kpoints(spec.kmesh_scheme, case["kmesh"], spec.kmesh_shift, case_id=case_id)

        raw_files: dict[str, bytes] = {
            "POSCAR": poscar_bytes,
            "INCAR": incar_bytes,
            "KPOINTS": kpoints_bytes,
        }
        slurm_meta: dict[str, Any] | None = None
        if case_id in slurm_previews:
            script_bytes, slurm_meta = slurm_previews[case_id]
            raw_files["run.sh"] = script_bytes

        for name, data in raw_files.items():
            if len(data) > MAX_DERIVED_FILE_BYTES:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, f"Generated {name} exceeds derived file size limit.")

        input_manifest = {
            "schema_version": DERIVED_INPUT_SCHEMA_VERSION,
            "workbench_version": WORKBENCH_VERSION,
            "workspace_id": workspace_id,
            "task_name": task_name,
            "spec_sha256": spec_sha256,
            "case_id": case_id,
            "calculation_type": spec.calculation_type,
            "scan_mode": spec.scan_mode,
            "scan_value": case["scan_value"],
            "lattice_scale": case["lattice_scale"],
            "source_structure": {
                "workspace_id": spec.effective_source_workspace_id(),
                "calculation_path": spec.source_calculation_path,
                "role": spec.source_structure,
                "dataset_id": structure["dataset_id"],
                "relative_path": structure["source_file"]["relative_path"],
                "size_bytes": structure["source_file"]["size_bytes"],
                "sha256": structure["source_file"]["sha256"],
                "formula": structure["formula"],
            },
            "potcar_binding": {
                "potcar_file_present": False,
                "potcar_aliases": dict(spec.potcar_aliases),
                "species_order": list(structure["species_order"]),
                "ordered_potcar_sequence": ordered_potcars,
            },
            "poscar": {
                "scaled_lattice_A": scaled_lattice,
                "species_order": list(structure["species_order"]),
                "species_counts": list(structure["species_counts"]),
                "selective_dynamics": structure["selective_dynamics"],
                "atom_count": structure["atom_count"],
                "fractional_coordinates": [site["fractional"] for site in structure["sites"]],
                "movable": [site["movable"] for site in structure["sites"]] if structure["selective_dynamics"] else None,
            },
            "parameters": incar_params,
            "kpoints": {
                "scheme": spec.kmesh_scheme,
                "grid": list(case["kmesh"]),
                "shift": list(spec.kmesh_shift),
            },
            "slurm_preview": slurm_meta,
            "rationale_note": spec.rationale_note,
            "advisories": advisories,
            "files": [
                {
                    "name": name,
                    "size_bytes": len(data),
                    "sha256": sha256_bytes(data),
                }
                for name, data in raw_files.items()
            ],
            "created_at": created_at,
        }
        try:
            _verify_case_semantics(input_manifest, raw_files)
        except Exception as exc:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                f"Generated derived input failed self-verification: {exc}",
            ) from None

        manifest_bytes = canonical_json_bytes(input_manifest)
        for name, data in raw_files.items():
            rel, digest = publish_recipe_artifact(
                config,
                workspace_id=workspace_id,
                task_name=task_name,
                relative_path=f"{case_dir_rel}/{name}",
                payload=data,
            )
            published_files.append({"relative_path": rel, "size_bytes": len(data), "sha256": digest})

        m_rel, m_digest = publish_recipe_artifact(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            relative_path=f"{case_dir_rel}/input_manifest.json",
            payload=manifest_bytes,
        )
        published_files.append({"relative_path": m_rel, "size_bytes": len(manifest_bytes), "sha256": m_digest})
        case_entries.append(
            {
                "case_id": case_id,
                "relative_dir": case_dir_rel,
                "manifest_relative_path": m_rel,
                "manifest_sha256": m_digest,
                "manifest_size_bytes": len(manifest_bytes),
                "scan_value": case["scan_value"],
                "encut_ev": case["encut_ev"],
                "kmesh": list(case["kmesh"]),
                "lattice_scale": case["lattice_scale"],
                "has_slurm_preview": slurm_meta is not None,
            }
        )

    bundle_manifest = {
        "schema_version": DERIVED_BUNDLE_SCHEMA_VERSION,
        "workbench_version": WORKBENCH_VERSION,
        "workspace_id": workspace_id,
        "task_name": task_name,
        "spec_sha256": spec_sha256,
        "calculation_type": spec.calculation_type,
        "scan_mode": spec.scan_mode,
        "case_count": len(case_entries),
        "potcar_file_present": False,
        "potcar_aliases": dict(spec.potcar_aliases),
        "advisories": advisories,
        "cases": case_entries,
        "created_at": created_at,
    }
    bundle_bytes = canonical_json_bytes(bundle_manifest)
    b_rel, b_digest = publish_recipe_artifact(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        relative_path=DERIVED_BUNDLE_MANIFEST_RELATIVE,
        payload=bundle_bytes,
    )
    published_files.append({"relative_path": b_rel, "size_bytes": len(bundle_bytes), "sha256": b_digest})

    return {
        "bundle_manifest": {
            "schema_version": DERIVED_BUNDLE_SCHEMA_VERSION,
            "relative_path": b_rel,
            "sha256": b_digest,
            "size_bytes": len(bundle_bytes),
            "case_count": len(case_entries),
            "scan_mode": spec.scan_mode,
            "calculation_type": spec.calculation_type,
            "potcar_file_present": False,
        },
        "published_files": published_files,
        "advisories": advisories,
        "step_summary": {
            "schema_version": DERIVED_BUNDLE_SCHEMA_VERSION,
            "bundle_manifest_path": b_rel,
            "bundle_manifest_sha256": b_digest,
            "case_count": len(case_entries),
            "calculation_type": spec.calculation_type,
            "scan_mode": spec.scan_mode,
            "potcar_file_present": False,
            "advisories": advisories,
            "cases": [
                {
                    "case_id": item["case_id"],
                    "manifest_relative_path": item["manifest_relative_path"],
                    "manifest_sha256": item["manifest_sha256"],
                }
                for item in case_entries
            ],
        },
    }


def _scan_for_links_and_potcar(root: Path, allowed_root: Path) -> None:
    if is_link_like(root):
        raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived inputs root must not be a link.")
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        _validate_output_path(current_path, allowed_root)
        for name in dirnames:
            child = current_path / name
            if is_link_like(child):
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Symlink or junction denied in derived inputs.")
        for name in filenames:
            child = current_path / name
            if is_link_like(child):
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Symlink or junction denied in derived inputs.")
            low = name.lower()
            if low == "potcar" or low.startswith("potcar."):
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Forbidden POTCAR file found in derived inputs.")
            info = os.stat(child, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Non-regular file found in derived inputs.")


def _read_checked_bytes(
    task_dir: Path,
    allowed_root: Path,
    relative_path: str,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
) -> bytes:
    rel = safe_relative_path(relative_path)
    path = task_dir.joinpath(*rel.parts)
    try:
        _validate_output_path(path, allowed_root)
        reject_link_chain(allowed_root, path)
        data, _size, _digest = _read_verified_file(
            path,
            allowed_root=allowed_root,
            expected_size=expected_size,
            expected_sha256=expected_sha256,
            max_bytes=MAX_DERIVED_FILE_BYTES,
            include_bytes=True,
        )
        return data
    except WorkbenchError:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Derived input artifact failed integrity check.",
            details={"artifact": rel.as_posix()},
        ) from None


def verify_derived_inputs_bundle(
    task_dir: Path,
    output_root: Path,
    *,
    expected_spec_sha256: str,
    expected_bundle_rel: str,
    expected_bundle_sha256: str,
) -> int:
    """Independently verify derived input digests, forbidden POTCAR absence, and file semantics."""
    if expected_bundle_rel != DERIVED_BUNDLE_MANIFEST_RELATIVE:
        raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Unexpected derived bundle manifest path.")
    derived_root = task_dir / Path(*safe_relative_path(DERIVED_INPUTS_DIR_RELATIVE).parts)
    if not derived_root.is_dir():
        raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived inputs directory is missing.")
    _scan_for_links_and_potcar(derived_root, output_root)

    bundle_bytes = _read_checked_bytes(
        task_dir,
        output_root,
        expected_bundle_rel,
        expected_sha256=expected_bundle_sha256,
    )
    try:
        bundle = json.loads(bundle_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived bundle manifest is invalid JSON.") from None
    if (
        not isinstance(bundle, dict)
        or bundle.get("schema_version") != DERIVED_BUNDLE_SCHEMA_VERSION
        or bundle.get("spec_sha256") != expected_spec_sha256
        or bundle.get("potcar_file_present") is not False
    ):
        raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived bundle manifest metadata mismatch.")
    cases = bundle.get("cases")
    if not isinstance(cases, list) or not cases or len(cases) != bundle.get("case_count"):
        raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived bundle manifest case list is invalid.")

    verified_cases = 0
    for entry in cases:
        if not isinstance(entry, dict):
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived case entry is malformed.")
        case_dir = entry.get("relative_dir")
        manifest_rel = entry.get("manifest_relative_path")
        manifest_sha = entry.get("manifest_sha256")
        manifest_size = entry.get("manifest_size_bytes")
        if (
            not isinstance(case_dir, str)
            or not isinstance(manifest_rel, str)
            or not isinstance(manifest_sha, str)
            or _SHA256_RE.fullmatch(manifest_sha) is None
            or type(manifest_size) is not int
            or manifest_rel != f"{case_dir}/input_manifest.json"
        ):
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived case manifest reference is invalid.")
        m_bytes = _read_checked_bytes(
            task_dir,
            output_root,
            manifest_rel,
            expected_sha256=manifest_sha,
            expected_size=manifest_size,
        )
        try:
            manifest = json.loads(m_bytes.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived input manifest is invalid JSON.") from None
        if not isinstance(manifest, dict) or manifest.get("spec_sha256") != expected_spec_sha256:
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived input manifest spec digest mismatch.")
        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived input manifest lists no files.")
        file_bytes: dict[str, bytes] = {}
        for f_entry in files:
            if (
                not isinstance(f_entry, dict)
                or not isinstance(f_entry.get("name"), str)
                or type(f_entry.get("size_bytes")) is not int
                or not isinstance(f_entry.get("sha256"), str)
                or _SHA256_RE.fullmatch(f_entry["sha256"]) is None
            ):
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived file manifest entry is invalid.")
            name = f_entry["name"]
            if name in file_bytes or name not in {"POSCAR", "INCAR", "KPOINTS", "run.sh"}:
                raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Unexpected file name in derived input manifest.")
            file_bytes[name] = _read_checked_bytes(
                task_dir,
                output_root,
                f"{case_dir}/{name}",
                expected_sha256=f_entry["sha256"],
                expected_size=f_entry["size_bytes"],
            )
        if not {"POSCAR", "INCAR", "KPOINTS"}.issubset(file_bytes):
            raise WorkbenchError(ErrorCode.WORKFLOW_VERIFICATION_FAILED, "Derived case is missing required input files.")
        try:
            _verify_case_semantics(manifest, file_bytes)
        except Exception as exc:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_VERIFICATION_FAILED,
                f"Derived input semantic verification failed: {exc}",
            ) from None
        verified_cases += 1

    return verified_cases


__all__ = [
    "DERIVED_BUNDLE_MANIFEST_RELATIVE",
    "DERIVED_BUNDLE_SCHEMA_VERSION",
    "DERIVED_INPUTS_DIR_RELATIVE",
    "DERIVED_INPUT_SCHEMA_VERSION",
    "build_incar_parameters",
    "generate_derived_inputs_bundle",
    "read_source_structure_via_runtime",
    "render_incar",
    "render_kpoints",
    "render_poscar",
    "render_slurm_preview",
    "validate_potcar_aliases",
    "verify_derived_inputs_bundle",
]
