"""Shared constants, Fermi observation resolution, and SCF reference gating for VASP electronic analysis."""

from __future__ import annotations

from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from .bands import ENERGY_DEGENERACY_TOL
from .dos import finite_number

SPINS = ("up", "down")
ORBITALS = {"s", "p", "d", "px", "py", "pz", "dxy", "dyz", "dz2", "dxz", "dx2-y2", "x2-y2"}
_PARAMETER_KEYS = ("ENCUT", "GGA", "METAGGA", "LDAU", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "NUPDOWN")


def _invalid(message: str, *, code: ErrorCode | str = ErrorCode.ARGUMENT_INVALID, reason: str | None = None) -> None:
    details = {} if reason is None else {"reason": reason}
    raise WorkbenchError(code, message, details=details)


def context_parameters(context: dict[str, Any]) -> dict[str, Any]:
    """Merge requested and reported INCAR/XML parameters from an electronic context."""
    block = context.get("parameters")
    if type(block) is not dict:
        return {}
    requested = block.get("requested") if type(block.get("requested")) is dict else {}
    reported = block.get("reported") if type(block.get("reported")) is dict else {}
    return {**requested, **reported}


def analysis_gate_reason(context: dict[str, Any]) -> str | None:
    """Return an untrusted-analysis reason when electronic convergence or ionic mode blocks trust."""
    convergence = context.get("convergence")
    electronic = convergence.get("electronic") if type(convergence) is dict else None
    if electronic == "not_converged":
        return "electronic_not_converged"
    if electronic != "converged":
        return "electronic_convergence_unknown"

    parameters = context.get("parameters")
    if type(parameters) is not dict:
        parameters = {}
    evidence = parameters.get("evidence") if type(parameters.get("evidence")) is dict else {}
    conflicts = set(context.get("execution_parameter_conflicts", []))
    ibrion_evidence = evidence.get("IBRION")
    if ("IBRION" in conflicts
            or type(ibrion_evidence) is dict and ibrion_evidence.get("source_agreement") == "conflict"):
        return "ibrion_evidence_conflict"

    effective = context_parameters(context)
    ibrion = effective.get("IBRION")
    nsw = effective.get("NSW")
    if ibrion == 0 and nsw != 0:
        return "md_predicted_eigenvalues"
    if type(nsw) is int and nsw > 0 and ibrion is None:
        return "ionic_method_unknown"
    return None


def smearing_evidence(context: dict[str, Any]) -> dict[str, Any]:
    """Extract requested/reported ISMEAR and SIGMA evidence from electronic context."""
    parameters = context.get("parameters")
    if type(parameters) is not dict:
        parameters = {}
    requested = parameters.get("requested") if type(parameters.get("requested")) is dict else {}
    reported = parameters.get("reported") if type(parameters.get("reported")) is dict else {}
    evidence = parameters.get("evidence") if type(parameters.get("evidence")) is dict else {}
    result = {}
    for name in ("ISMEAR", "SIGMA"):
        item = evidence.get(name)
        result[name] = {
            "requested": requested.get(name),
            "reported": reported.get(name),
            "source_agreement": item.get("source_agreement") if type(item) is dict else "unknown",
        }
    return result


def fermi_tolerance(context: dict[str, Any], dos: dict[str, Any] | None) -> float:
    """Return the rounding tolerance derived from the preferred Fermi observation precision."""
    dos_resolution = dos.get("fermi_resolution_eV") if type(dos) is dict else None
    dos_fermi = dos.get("fermi_energy_eV") if type(dos) is dict else None
    if finite_number(dos_fermi):
        return max(ENERGY_DEGENERACY_TOL, 0.5 * float(dos_resolution) if finite_number(dos_resolution) else 0.0)
    observations = context.get("electronic_fermi_observations")
    if type(observations) is list:
        for source in ("vasprun.xml", "OUTCAR"):
            observation = next((
                item for item in observations
                if type(item) is dict and item.get("source") == source and finite_number(item.get("energy_eV"))
            ), None)
            resolution = observation.get("resolution_eV") if type(observation) is dict else None
            if finite_number(resolution) and resolution > 0:
                return max(ENERGY_DEGENERACY_TOL, 0.5 * float(resolution))
    return ENERGY_DEGENERACY_TOL


def mark_band_gap_untrusted(band_data: dict[str, Any], reason: str) -> None:
    """Clear band-edge and gap scalars in-place when scientific trust gating fails."""
    band_data["status"] = "unknown"
    band_data["trust_reason"] = reason
    band_data["vbm"] = {"energy_eV": None, "count": 0, "positions": [], "truncated": False}
    band_data["cbm"] = {"energy_eV": None, "count": 0, "positions": [], "truncated": False}
    for key in ("signed_separation_eV", "band_gap_eV", "minimum_direct_gap_eV"):
        band_data[key] = None
    band_data.update({"directness": "unknown", "spin_conserving_direct": None,
                      "metal_on_path": None, "overlap": None, "touching": None,
                      "crossings": [], "crossing_count": 0})
    for spin_data in band_data.get("per_spin", {}).values():
        spin_data["status"] = "unknown"
        spin_data["vbm"] = {"energy_eV": None, "count": 0, "positions": [], "truncated": False}
        spin_data["cbm"] = {"energy_eV": None, "count": 0, "positions": [], "truncated": False}
        spin_data["band_gap_eV"] = None
        spin_data["minimum_direct_gap_eV"] = None


def resolve_fermi(context: dict[str, Any], dos: dict[str, Any] | None) -> tuple[float | None, dict[str, Any], str | None]:
    """Cross-check DOSCAR, vasprun.xml, and OUTCAR Fermi energies within printed rounding."""
    observations: list[tuple[float, str, dict[str, Any] | None, float | None]] = []
    dos_fermi = dos.get("fermi_energy_eV") if type(dos) is dict else None
    dos_source = next((item for item in dos.get("source_files", []) if item.get("role") == "DOSCAR"), None) if type(dos) is dict else None
    if finite_number(dos_fermi):
        resolution = dos.get("fermi_resolution_eV") if type(dos) is dict else None
        observations.append((float(dos_fermi), "DOSCAR", dos_source,
                             float(resolution) if finite_number(resolution) and resolution > 0 else None))
    for item in context.get("electronic_fermi_observations", []) if type(context.get("electronic_fermi_observations")) is list else []:
        value = item.get("energy_eV") if type(item) is dict else None
        role = item.get("source") if type(item) is dict else None
        if not finite_number(value) or role not in {"OUTCAR", "vasprun.xml"}:
            continue
        source = next((source for source in context.get("source_files", []) if source.get("role") == role), None)
        resolution = item.get("resolution_eV")
        observations.append((float(value), role, source,
                             float(resolution) if finite_number(resolution) and resolution > 0 else None))
    metadata = {
        "observations": [
            {"energy_eV": value, "role": role, "relative_path": source.get("relative_path") if source else None,
             "resolution_eV": resolution, "sha256": source.get("sha256") if source else None}
            for value, role, source, resolution in observations
        ]
    }
    if not observations:
        return None, metadata, "missing_fermi"
    for index, (left, _left_role, _left_source, left_resolution) in enumerate(observations):
        for right, _right_role, _right_source, right_resolution in observations[index + 1:]:
            resolution_tolerance = 0.5 * ((left_resolution or 0.0) + (right_resolution or 0.0))
            float_tolerance = max(abs(left), abs(right), 1.0) * 1e-12
            if abs(left - right) > resolution_tolerance + float_tolerance:
                return None, metadata, "conflicting_fermi_observations"
    chosen = next((item for item in observations if item[1] == "DOSCAR"), None)
    if chosen is None:
        chosen = next((item for item in observations if item[1] == "vasprun.xml"), observations[0])
    value, role, source, _resolution = chosen
    metadata.update({
        "value_eV": value,
        "source": None if source is None else {
            "relative_path": source.get("relative_path"), "role": role,
            "size_bytes": source.get("size_bytes"), "sha256": source.get("sha256"),
        },
    })
    return value, metadata, None


def evaluate_scf_gate(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    context: dict[str, Any],
    dos: dict[str, Any] | None,
    scf_path: str,
    scf_context: dict[str, Any],
    scf_dos: dict[str, Any] | None,
) -> tuple[bool | None, str | None]:
    """Validate structural, Hamiltonian, SCF, and version compatibility for scf_fermi."""
    scf_params = context_parameters(scf_context)
    scf_parameter_block = scf_context.get("parameters")
    scf_reported = scf_parameter_block.get("reported") if type(scf_parameter_block) is dict else {}
    scf_requested = scf_parameter_block.get("requested") if type(scf_parameter_block) is dict else {}
    if type(scf_reported) is not dict:
        scf_reported = {}
    if type(scf_requested) is not dict:
        scf_requested = {}
    relevant_parameters = {*_PARAMETER_KEYS, "NELECT", "ISPIN", "ICHARG"}
    for label, candidate in (("calculation", context), ("scf", scf_context)):
        conflicts = set(candidate.get("execution_parameter_conflicts", [])) & relevant_parameters
        parameters = candidate.get("parameters")
        evidence = parameters.get("evidence") if type(parameters) is dict else None
        if type(evidence) is dict:
            conflicts |= {
                key for key in relevant_parameters
                if type(evidence.get(key)) is dict and evidence[key].get("source_agreement") == "conflict"
            }
        if conflicts:
            return False, f"{label}_{sorted(conflicts)[0].lower()}_evidence_conflict"
    distinct_calculations = context.get("calculation_path", calculation_path) != scf_context.get(
        "calculation_path", scf_path
    )
    version_evidence = [candidate.get("version_evidence", {}) for candidate in (context, scf_context)]
    if distinct_calculations and all(
        item.get("status") in {"observed_supported", "unsupported"} for item in version_evidence
    ) and version_evidence[0].get("reported_versions") != version_evidence[1].get("reported_versions"):
        return False, "vasp_version_mismatch"
    reported_icharg = scf_reported.get("ICHARG")
    requested_icharg = scf_requested.get("ICHARG")
    if any(type(value) is int and value >= 10 for value in (reported_icharg, requested_icharg)):
        _invalid("A fixed-charge DOS or band calculation cannot serve as an SCF reference.",
                 code=ErrorCode.CALCULATION_INVALID, reason="fixed_charge_reference")
    if type(reported_icharg) is not int or reported_icharg not in {0, 1, 2}:
        return None, "scf_icharg_unknown"
    if scf_context.get("convergence", {}).get("electronic") == "not_converged":
        _invalid("The SCF reference is not electronically converged.", code=ErrorCode.CALCULATION_INVALID,
                 reason="scf_not_converged")
    static = scf_params.get("NSW") == 0 or scf_params.get("IBRION") == -1
    if not static:
        if scf_params.get("NSW") is not None or scf_params.get("IBRION") is not None:
            return False, "scf_not_static"
        return None, "scf_static_unknown"
    if scf_context.get("convergence", {}).get("electronic") != "converged":
        return None, "scf_convergence_unknown"
    if not scf_context.get("kpoints") or "line" in str(scf_context["kpoints"]).lower():
        if scf_context.get("kpoints") is None:
            return None, "scf_kpoints_unknown"
        return False, "scf_kpoints_not_regular"

    current_params = context_parameters(context)
    required = ("NELECT", "ISPIN", "ENCUT", "GGA")
    if any(key not in current_params or key not in scf_params for key in required):
        return None, "compatibility_evidence_missing"
    if current_params.get("ISPIN") != scf_params.get("ISPIN"):
        return False, "spin_mismatch"
    for key in ("NELECT", "ENCUT"):
        left, right = current_params.get(key), scf_params.get(key)
        if not finite_number(left) or not finite_number(right):
            return None, "compatibility_evidence_missing"
        if abs(float(left) - float(right)) > 1e-8:
            return False, f"{key.lower()}_mismatch"
    current_xc = current_params.get("GGA")
    scf_xc = scf_params.get("GGA")
    if isinstance(current_xc, str) and isinstance(scf_xc, str):
        xc_matches = current_xc.casefold() == scf_xc.casefold()
    else:
        xc_matches = current_xc == scf_xc
    if not xc_matches:
        return False, "xc_mismatch"
    for key in _PARAMETER_KEYS[2:]:
        current_value, scf_value = current_params.get(key), scf_params.get(key)
        if key == "METAGGA" and isinstance(current_value, str) and isinstance(scf_value, str):
            equal = current_value.casefold() == scf_value.casefold()
        else:
            equal = current_value == scf_value
        if not equal:
            return False, f"{key.lower()}_mismatch"

    current_sites = service._sites(workspace_id, calculation_path)
    scf_sites = service._sites(workspace_id, scf_path)
    if len(current_sites) != len(scf_sites):
        return False, "site_count_mismatch"
    for left, right in zip(current_sites, scf_sites, strict=True):
        if left.get("element") != right.get("element"):
            return False, "site_order_mismatch"
        lcoords, rcoords = left.get("fractional_coordinates"), right.get("fractional_coordinates")
        if type(lcoords) is not list or type(rcoords) is not list or len(lcoords) != 3 or len(rcoords) != 3:
            return None, "structure_evidence_missing"
        if any(abs((float(a) - float(b)) - round(float(a) - float(b))) > 1e-4 for a, b in zip(lcoords, rcoords, strict=True)):
            return False, "fractional_coordinates_mismatch"
    lattices = (context.get("lattice"), scf_context.get("lattice"))
    if any(type(item) is not list or len(item) != 3 for item in lattices):
        return None, "lattice_evidence_missing"
    if any(abs(float(a) - float(b)) > 1e-4 for lr, rr in zip(lattices[0], lattices[1], strict=True)
           for a, b in zip(lr, rr, strict=True)):
        return False, "lattice_mismatch"
    if distinct_calculations and any(item.get("status") != "observed_supported" for item in version_evidence):
        return None, "vasp_version_unverified"
    return True, None


def resolve_energy_reference(
    service: Any,
    workspace_id: str,
    calculation_path: str,
    mode: str,
    scf_path: str | None,
    context: dict[str, Any],
    dos: dict[str, Any] | None,
) -> tuple[float | None, float | None, dict[str, Any], dict[str, Any] | None, str | None]:
    """Resolve E0 and reference provenance for file, calculation_fermi, or scf_fermi."""
    own_fermi, own_metadata, own_reason = resolve_fermi(context, dos)
    if mode == "file":
        return 0.0, own_fermi, {
            "mode": mode, "value_eV": 0.0, "relative_to_fermi": False,
            "formula": "energy_eV = energy_raw_eV - E0", "source": None,
            "observations": own_metadata.get("observations", []), "reason": None,
            "fermi_observation_reason": own_reason,
        }, None, None
    if mode == "calculation_fermi":
        metadata = {
            "mode": mode, "value_eV": own_fermi, "relative_to_fermi": True,
            "formula": "energy_eV = energy_raw_eV - E0", "source": own_metadata.get("source"),
            "observations": own_metadata.get("observations", []), "reason": own_reason,
        }
        return own_fermi, own_fermi, metadata, None, own_reason
    if mode != "scf_fermi" or not scf_path:
        _invalid("scf_path is required only with energy_reference=scf_fermi.")
    scf_context = service._context(workspace_id, scf_path)
    scf_dos = service._optional_dos_summary(workspace_id, scf_path)
    gate, gate_reason = evaluate_scf_gate(
        service, workspace_id, calculation_path, context, dos,
        scf_path, scf_context, scf_dos,
    )
    if gate is False:
        _invalid("The selected calculation is not compatible with the requested SCF Fermi reference.",
                 code=ErrorCode.CALCULATION_INVALID, reason=gate_reason or "incompatible_reference")
    scf_fermi, scf_metadata, scf_reason = resolve_fermi(scf_context, scf_dos)
    reason = scf_reason if scf_fermi is None else "compatibility_unknown" if gate is None else None
    zero = scf_fermi if gate is True and reason is None else None
    metadata = {
        "mode": mode, "value_eV": zero, "relative_to_fermi": True,
        "formula": "energy_eV = energy_raw_eV - E0", "source": scf_metadata.get("source"),
        "observations": scf_metadata.get("observations", []), "reason": reason,
        "scf_path": scf_path,
        "compatibility": {"status": "compatible" if gate is True else "unknown", "reason": gate_reason},
    }
    return zero, own_fermi, metadata, scf_context, reason
