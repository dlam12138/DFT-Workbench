"""Auditable corrections for a specified OUTCAR normal-mode spectrum."""

from __future__ import annotations

import math
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.registry import CommandRegistry
from .partition import CM_INV_TO_EV, gas_terms, harmonic_entropy, harmonic_terms
from .source import read_modes

_MIN_PROJECTION = 0.99


def _rigid_evidence(
    metadata: dict, modes: list[dict], indices: list[int], *, gas: bool, geometry: str | None,
) -> str | None:
    if not indices:
        return None
    if metadata["mode_scope"] != "full_3N":
        return "partial_hessian_rigid_motion"
    details = metadata.get("rigid_motion")
    if not isinstance(details, dict):
        return "missing_mass_evidence"
    if gas:
        rank = 2 if geometry == "linear" else 3
        if details.get("rotation_rank") != rank or len(modes) <= rank + 3:
            return "molecular_geometry_mismatch"
    key = "rigid_motion_fraction" if gas else "translation_fraction"
    if any(row.get(key) is None for row in modes):
        return "missing_rigid_projection"
    if any(modes[i - 1][key] < _MIN_PROJECTION for i in indices):
        return "rigid_projection_too_small"
    # A trace alone cannot detect a repeated direction and a missing direction.
    residual = details["rigid_coverage_error" if gas else "translation_coverage_error"]
    if residual > 0.05 or abs(math.fsum(row[key] for row in modes) - len(indices)) > 0.05:
        return "rigid_projection_incomplete"
    return None


def _evaluate(context: PluginContext, params: dict, *, gas: bool) -> ResultEnvelope:
    command = "thermodynamics.ideal_gas" if gas else "thermodynamics.harmonic"
    temperature = params["temperature_k"]
    cutoff_cm = params.get("low_frequency_cutoff_cm_inverse")
    rigid = params["rigid_modes"] if gas else params.get("translation_modes", [])
    coordinate = params.get("reaction_coordinate")
    geometry = params.get("geometry")
    if gas and len(rigid) != (5 if geometry == "linear" else 6):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Select five rigid modes for linear or six for nonlinear.")
    excluded = [*rigid, *([coordinate] if coordinate is not None else [])]
    if len(excluded) != len(set(excluded)):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Do not repeat excluded mode indices.")
    metadata, modes = read_modes(context, params)
    if any(index > len(modes) for index in excluded):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "An excluded mode index exceeds the OUTCAR mode count.")
    kept = [row for row in modes if row["mode_index"] not in excluded]
    reasons = list(metadata["diagnostics"])
    if not metadata["completed"]:
        reasons.append("completion_unverified")
    if not kept:
        reasons.append("no_vibrational_modes")
    if blocking := _rigid_evidence(metadata, modes, rigid, gas=gas, geometry=geometry):
        reasons.append(blocking)
    if coordinate is not None:
        target = modes[coordinate - 1]
        if target["kind"] != "imaginary" or target["energy_meV"] <= 0:
            reasons.append("reaction_coordinate_not_imaginary")
        if (target.get("translation_fraction") or 0) >= _MIN_PROJECTION:
            reasons.append("reaction_coordinate_is_translation")
    if any(row["kind"] == "imaginary" for row in kept):
        reasons.append("imaginary_modes_remaining")
    if any(row["energy_meV"] * 0.001 <= 0 for row in kept):
        reasons.append("zero_modes_remaining")
    clamped = (
        [
            {
                "mode_index": row["mode_index"],
                "wavenumber_cm_inverse": row["wavenumber_cm_inverse"],
                "replaced_with_cm_inverse": cutoff_cm,
            }
            for row in kept
            if row["kind"] == "real" and row["energy_meV"] > 0 and row["wavenumber_cm_inverse"] < cutoff_cm
        ]
        if cutoff_cm is not None
        else []
    )
    data = {
        "model": "ideal-gas-rrho-1" if gas else "harmonic-1",
        "temperature_K": temperature,
        "pressure_Pa": params.get("pressure_pa"),
        "source_dataset_id": metadata["dataset_id"],
        "source_files": metadata["source_files"],
        "vasp_version": metadata.get("vasp_version"),
        "mode_scope": metadata["mode_scope"],
        "mass_evidence": metadata["mass_evidence"],
        "rigid_motion": metadata.get("rigid_motion"),
        "reported_modes": len(modes),
        "retained_modes": len(kept),
        "imaginary_count": metadata["imaginary_count"],
        "zero_energy_count": metadata["zero_energy_count"],
        "requested_exclusions": [
            {**modes[i - 1], "reason": (
                "reaction_coordinate" if i == coordinate else "rigid_body" if gas else "translation"
            )} for i in excluded
        ],
        "minimum_projection": _MIN_PROJECTION if rigid else None,
        "unresolved_mode_indices": [
            row["mode_index"] for row in kept if row["kind"] == "imaginary" or row["energy_meV"] == 0
        ],
        "low_frequency_cutoff_cm_inverse": cutoff_cm,
        "low_frequency_treatment": "truhlar_entropy_floor" if cutoff_cm is not None else "pure_harmonic",
        "clamped_low_frequency_modes": clamped,
        "unclamped_vibrational_entropy_eV_per_K": None,
        "transition_state_verified": False,
        "vibrations": None,
        "ideal_gas": None,
        "gibbs_correction_eV": None,
        "electronic_energy_eV": None,
        "gibbs_free_energy_eV": None,
        "solvation_correction_eV": None,
        "blocking_reasons": reasons,
    }
    if gas:
        data.update(
            geometry=geometry, symmetry_number=params["symmetry_number"],
            electronic_degeneracy=params["electronic_degeneracy"],
        )
    warnings = []
    if metadata["mass_evidence"]["source"] == "assumed_potential_defaults":
        warnings.append(
            "No run mass summary. Projections assume unmodified potential masses. Verify the absence of overrides."
        )
    if reasons:
        return ResultEnvelope(
            command=command, status=Status.UNKNOWN, data=data,
            warnings=[*warnings, "Thermal corrections withheld. Inspect blocking_reasons and the reported OUTCAR modes."],
        )
    quanta_eV = [r["energy_meV"] * 0.001 for r in kept]
    floor_eV = cutoff_cm * CM_INV_TO_EV if cutoff_cm is not None else None
    vibrations = harmonic_terms(quanta_eV, temperature, entropy_floor_eV=floor_eV)
    data["vibrations"] = vibrations
    if cutoff_cm is not None:
        data["unclamped_vibrational_entropy_eV_per_K"] = harmonic_entropy(quanta_eV, temperature)
        if clamped:
            warnings.append(
                f"Truhlar entropy floor raised {len(clamped)} real mode(s) below {cutoff_cm} cm^-1 "
                "for vibrational entropy only; ZPE, internal energy and heat capacity remain unclamped."
            )
    warnings.append(
        "Corrections use the reported modes. Independently check electronic convergence, geometry and the Hessian."
    )
    if gas:
        terms = gas_terms(
            vibrations, metadata["rigid_motion"], temperature, params["pressure_pa"],
            params["symmetry_number"], params["electronic_degeneracy"],
        )
        data.update(ideal_gas=terms, gibbs_correction_eV=terms["gibbs_correction_eV"])
        warnings.append(
            "Per molecule. Verify a single unwrapped gas molecule, masses, symmetry, degeneracy, ideal gas "
            "behavior and the classical rotation approximation. No electronic energy or solvation is included."
        )
    else:
        warnings.append("Fixed-geometry vibrational Helmholtz contribution only. No gas pressure term is included.")
        if coordinate is not None:
            warnings.append("A declared imaginary reaction coordinate does not demonstrate a connected saddle point.")
        if metadata["mode_scope"] != "full_3N":
            warnings.append("The correction covers only the reported Hessian subspace.")
    if rigid:
        warnings.append("Rigid modes were explicitly selected. Projection checks alone cannot assign physical modes.")
    return ResultEnvelope(command=command, status=Status.PARTIAL, data=data, warnings=warnings)


def harmonic(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return _evaluate(context, params, gas=False)


def ideal_gas(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return _evaluate(context, params, gas=True)


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command("thermodynamics.harmonic", harmonic, description="Calculate harmonic vibrational corrections.")
    registry.command("thermodynamics.ideal_gas", ideal_gas, description="Calculate ideal-gas Gibbs corrections.")
    context.log("thermodynamics_plugin_loaded")
