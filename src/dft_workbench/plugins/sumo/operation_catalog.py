"""Capability tables, warning assembly, and schema 2.0 manifests for Sumo operations."""

from __future__ import annotations

from datetime import UTC, datetime

from ...core.models import ResultEnvelope
from .operation_inputs import _OPERATIONS

_SERVER_MANAGED = {"prefix", "directory", "plt"}
_ALIASES = {
    "phonon_bandplot": {"dos": "dos_mode + dos_file", "to_json": "export_json", "to_web": "export_web_json"},
    "kgen": {"make_folders": "fixed false; calculation-file copying is disabled"},
}
_STRUCTURED = {
    "bandplot": {"projection_selection", "elements", "lm_orbitals", "atoms", "colours", "spin", "style", "fonts"},
    "dosplot": {"elements", "lm_orbitals", "atoms", "colours", "spin", "style", "fonts"},
    "phonon_bandplot": {"dim", "primitive_axis", "kpt_list", "labels", "qmesh", "from_json", "style", "fonts"},
    "optplot": {"band_gaps", "codes", "modes", "labels", "colours", "style", "fonts", "ymin", "ymax"},
    "bandstats": set(),
    "kgen": {"kpt_list", "labels", "ibzkpt"},
}
_SUPPORTED_CODES = {
    "bandplot": ["vasp", "castep", "questaal"],
    "dosplot": ["vasp", "castep", "questaal"],
    "phonon_bandplot": ["vasp-phonopy", "castep"],
    "optplot": ["vasp", "questaal"],
    "bandstats": ["vasp"],
    "kgen": ["vasp", "castep", "questaal"],
}
_INPUT_REQUIREMENTS = {
    "bandplot": ["band XML/.bands/bnds.ext", "matching VASP KPOINTS (and KPOINTS_OPT for the optional path) or code-specific companions", "optional DOS input"],
    "dosplot": ["VASP XML, CASTEP .bands, or Questaal dos.ext", "optional code-specific projection files"],
    "phonon_bandplot": ["phonopy FORCE_SETS/FORCE_CONSTANTS/HDF5 or safe band.yaml; CASTEP .phonon", "POSCAR and optional BORN for force-derived VASP data"],
    "optplot": ["VASP vasprun.xml with dielectric data or Questaal opt.ext"],
    "bandstats": ["VASP band XML and matching KPOINTS (and KPOINTS_OPT for the optional path)"],
    "kgen": ["VASP structure, CASTEP .cell, or Questaal site/init structure"],
}
_FEATURE_STATUS = {
    "bandplot": {
        "spin": "upstream selector available; calculation-dependent behavior is unverified",
        "soc_and_hybrid": "input-dependent parsing; hybrid bands require a matching explicit zero-weight path",
        "stacked_spin_projection": "upstream source contains a spin-handling TODO",
        "questaal_band_plus_dos": "upstream unsupported; request is rejected with a stable error",
    },
    "dosplot": {
        "spin": "upstream selector available; calculation-dependent behavior is unverified",
        "soc_and_hybrid": "input-dependent DOS and projection channels; see P0_STATUS for archived sample coverage",
        "questaal_fermi_shift": "upstream does not implement Fermi shifting for Questaal",
    },
    "phonon_bandplot": {
        "phonopy_4_10": "fixed public-method adapter for computed DOS; tetrahedron defaults may differ from older phonopy",
        "yaml_and_json": "safe parser and fixed Pymatgen class construction; not a scientific acceptance",
        "born_nac": "input and structure compatibility require independent review",
    },
    "optplot": {
        "modes": "six upstream response modes; tensor and unit conventions remain input-dependent",
        "questaal": "upstream optical reader available; not locally scientifically accepted",
    },
    "bandstats": {
        "metallic_inputs": "upstream bandstats exits for metallic band structures",
        "temperature": "upstream branch is not implemented and is not exposed",
        "spin_soc_hybrid": "input-dependent effective-mass semantics; no local scientific acceptance",
    },
    "kgen": {
        "hybrid_ibzkpt": "guarded VASP IBZKPT input is supported; generated path still needs calculation review",
        "make_folders": "server-fixed false to prevent copying calculation files",
        "phonon_path": "upstream supports CASTEP only",
    },
}


def build_capabilities_response(registry, probe: dict, requested: str | None) -> ResultEnvelope:
    """Assemble the public sumo.capabilities payload from declared schemas and probe metadata."""
    commands = [f"sumo.{item}" for item in _OPERATIONS]
    rows = []
    for operation, command in zip(_OPERATIONS, commands, strict=True):
        if requested and operation != requested:
            continue
        tool = registry.get_tool_for_command(command)
        operation_probe = probe.get("operations", {}).get(operation, {})
        backend = operation_probe.get("available", False)
        upstream_parameters = operation_probe.get("python_parameters", [])
        coverage = {}
        for name in upstream_parameters:
            if operation == "bandstats" and name == "temperature":
                coverage[name] = {"status": "upstream_unimplemented", "reason": "Sumo 3.0.0 does not implement this branch."}
            elif operation == "kgen" and name == "make_folders":
                coverage[name] = {"status": "server_restricted", "mapping": "fixed false to prevent calculation-file copying."}
            elif name in _SERVER_MANAGED:
                coverage[name] = {"status": "server_managed"}
            elif name in _ALIASES.get(operation, {}):
                coverage[name] = {"status": "adapter_alias", "mapping": _ALIASES[operation][name]}
            elif name in _STRUCTURED.get(operation, set()):
                coverage[name] = {"status": "structured_safe_mapping"}
            elif name in tool.declaration["parameters"]:
                coverage[name] = {"status": "direct"}
            else:
                coverage[name] = {"status": "unmapped"}
        rows.append(
            {
                "operation": operation,
                "tool_name": command,
                "upstream_available": bool(operation_probe.get("available")),
                "adapter_available": True,
                "backend_available": bool(backend),
                "upstream_python_parameters": upstream_parameters,
                "parameter_coverage": coverage,
                "schema_parameters": list(tool.declaration["parameters"]),
                "required_parameters": list(tool.declaration.get("required", [])),
                "supported_codes": _SUPPORTED_CODES[operation],
                "input_requirements": _INPUT_REQUIREMENTS[operation],
                "feature_status": _FEATURE_STATUS[operation],
                "local_evidence": {"status": "unvalidated", "scope": "Capability discovery only; consult the versioned developer/tester evidence for executed combinations."},
                "scientific_status": "not_assessed_by_capability_discovery",
                "unsupported_upstream_parameters": (
                    {"temperature": "Sumo 3.0.0 documents this branch as not implemented; it is not exposed."}
                    if operation == "bandstats"
                    else {}
                ),
                "unverified_features": (
                    ["stacked spin projections contain an upstream TODO; inspect channel behavior on the selected input"]
                    if operation == "bandplot"
                    else []
                ),
            }
        )
    selected_statuses = [probe.get("operations", {}).get(row["operation"], {}).get("available", False) for row in rows]
    all_available = bool(rows) and all(selected_statuses)
    any_available = any(selected_statuses)
    return ResultEnvelope(
        command="sumo.capabilities",
        status="ok" if all_available else "partial",
        data={
            "sumo_version": probe.get("sumo_version"),
            "backend_available": bool(any_available),
            "phonopy_compatibility": probe.get("phonopy_compatibility", {}),
            "operations": rows,
        },
        warnings=[] if all_available else ["One or more isolated Sumo operation APIs or dependencies are unavailable."],
    )


def build_operation_warnings(operation: str, p: dict, result: dict, completeness: list[dict]) -> tuple[list[str], list[str]]:
    """Combine worker, adapter capability, and missing-optional-input warnings."""
    warnings = list(result.get("warnings", []))
    warnings.extend(result.get("metadata", {}).get("warnings", []))
    capability_warnings = []
    if operation in {"bandplot", "dosplot"} and p.get("spin") is not None:
        capability_warnings.append("The requested spin channel follows Sumo's selector; spin/SOC semantics are not locally scientifically accepted.")
    if operation == "bandplot" and p.get("projection_selection") and p.get("mode", "rgb") == "stacked" and p.get("spin") is not None:
        capability_warnings.append("Sumo 3.0.0 documents incomplete spin handling for stacked projections.")
    if operation == "kgen" and p.get("ibzkpt"):
        capability_warnings.append("The guarded hybrid IBZKPT path was generated; its suitability for a hybrid calculation was not assessed.")
    if operation == "phonon_bandplot" and result["metadata"].get("phonopy_compatibility_adapter"):
        capability_warnings.append("Computed phonon DOS used the public Phonopy 4.10 adapter; numerical equivalence with older Phonopy releases is not established.")
    warnings.extend(capability_warnings)
    for check in completeness:
        for missing in check["missing_optional"]:
            warnings.append(f"Optional input missing for {check['main_input']}: {missing['role']} ({missing['expected']}).")
    return warnings, capability_warnings


def build_operation_manifest(
    *,
    operation: str,
    run_id: str,
    workspace_id: str,
    p: dict,
    result: dict,
    current_sources: list[dict],
    completeness: list[dict],
    output_files: list[dict],
    validation_path: str,
    warnings: list[str],
    capability_warnings: list[str],
    readback: dict,
) -> dict:
    """Build the schema 2.0 manifest dictionary for a completed Sumo operation run."""
    return {
        "schema_version": "2.0",
        "kind": "sumo.operation",
        "operation": operation,
        "run_id": run_id,
        "created_at": datetime.now(UTC).isoformat(),
        "workspace_id": workspace_id,
        "status": "partial",
        "scientific_status": "not_assessed",
        "adapter": {"version": "0.1.0", "public_api": result["metadata"]["api"]},
        "backend_versions": result["versions"],
        "parameters": p,
        "resolved_parameters": result["metadata"],
        "source_files": current_sources,
        "input_completeness": completeness,
        "source_hashes_unchanged": True,
        "output_files": output_files,
        "validation_path": validation_path,
        "verified": True,
        "numeric_readback": True,
        "visual_reviewed": False if result.get("visual_reviewed") is False else None,
        "capability_status": {
            "upstream_api": "available",
            "scientific_status": "not_assessed",
            "input_dependent_warnings": capability_warnings,
        },
        "warnings": warnings,
        "local_evidence": {
            "status": "unvalidated",
            "operation": operation,
            "codes": p.get("codes", [p.get("code", "vasp")]),
            "backend_versions": result["versions"],
            "scope": "This invocation passed artifact readback only; no external fixture or scientific acceptance is inferred.",
        },
        "numeric_scope": readback["numeric_files"],
    }
