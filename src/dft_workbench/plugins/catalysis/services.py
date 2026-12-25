"""Balance named cells exactly before evaluating conditional static energy differences."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import PAGE_BYTES, collect_pages
from .geometry_binding import geometries_match, read_structure_geometry

_AUDIT = "vasp.audit_static_terms"
_READ_VIBRATIONS = "vasp.read_vibrations"
_READ_NEB = "vasp.read_neb"
_THERMO_HARMONIC = "thermodynamics.harmonic"
_THERMO_IDEAL_GAS = "thermodynamics.ideal_gas"
_UNAVAILABLE_PLUGIN_CODES = frozenset({ErrorCode.COMMAND_UNKNOWN, ErrorCode.PLUGIN_DISABLED, ErrorCode.PLUGIN_NOT_FOUND})
_MIN_RIGID_PROJECTION = 0.99
_SCOPE = (
    "Conditional static electronic energies only. Verify spin and reference states, surface coverage, "
    "vacuum, potential identity and numerical convergence independently. No thermal corrections included."
)
_FREE_ENERGY_SCOPE = (
    "Conditional free energies combining static electronic terms with explicit harmonic/ideal-gas corrections. "
    "Verify potential identity, spin state, Hessian extent, symmetry, degeneracy and low-frequency treatment independently. "
    "No solvation correction is included."
)


def _invalid_evidence() -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, "The static term audit is incomplete or inconsistent.")


def _finite(value: Any) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def _join_rel(base: str, sub: str) -> str:
    return sub if base == "." else f"{base.rstrip('/')}/{sub}"


def _audit(context: PluginContext, params: dict, paths: list[str], roles: list[str]) -> dict:
    protocol = params.get("protocol", "neutral-static-pbe-v1")
    threshold = params.get("magnetization_jump_threshold_mub", 0.5)
    response = context.call(
        _AUDIT,
        workspace_id=params["workspace_id"],
        calculation_paths=paths,
        roles=roles,
        energy_quantity=params["energy_quantity"],
        protocol=protocol,
        magnetization_jump_threshold_mub=threshold,
    )
    if (not isinstance(response, ResultEnvelope) or response.command != _AUDIT or response.errors
            or not isinstance(response.data, dict)):
        raise _invalid_evidence()
    data = response.data
    state, terms = data.get("protocol_status"), data.get("terms")
    if (data.get("policy") != protocol or data.get("workspace_id") != params["workspace_id"]
            or data.get("energy_quantity") != params["energy_quantity"]
            or not isinstance(terms, list) or len(terms) != len(paths)
            or not isinstance(data.get("conflicts"), list) or not isinstance(data.get("unknowns"), list)):
        raise _invalid_evidence()
    expected = "inconsistent" if data["conflicts"] else "unknown" if data["unknowns"] else "conditional"
    if state != expected or response.status != (Status.PARTIAL if state == "conditional" else Status.UNKNOWN):
        raise _invalid_evidence()
    for index, (term, role) in enumerate(zip(terms, roles, strict=True), start=1):
        if not isinstance(term, dict) or term.get("input_index") != index or term.get("role") != role:
            raise _invalid_evidence()
        counts = term.get("composition")
        if counts is not None and (not isinstance(counts, dict) or not counts
                                   or not all(type(n) is int and n > 0 for n in counts.values())):
            raise _invalid_evidence()
        if state == "conditional":
            if (not counts or not term.get("species_order_sha256") or not term.get("potentials")
                    or not _finite(term.get("energy_eV")) or term.get("energy_alignment") != "aligned_agree"
                    or not _finite((term.get("settings") or {}).get("electron_count"))
                    or not term.get("source_files")):
                raise _invalid_evidence()
    return data


def _weighted_sum(values: list[float], coefficients: list[Fraction]) -> float | None:
    try:
        result = math.fsum(float(c) * v for c, v in zip(coefficients, values, strict=True))
    except (ValueError, OverflowError):
        return None
    return result if _finite(result) else None


def _balance(terms: list[dict], coefficients: list[Fraction]) -> dict:
    """Keep half-molecule counts exact. Never balance a readable subset."""
    for term, coefficient in zip(terms, coefficients, strict=True):
        term["coefficient"] = str(coefficient)
    residues = None
    if all(term["composition"] for term in terms):
        elements = sorted({symbol for term in terms for symbol in term["composition"]})
        residues = {
            name: str(sum(
                coeff * term["composition"].get(name, 0)
                for term, coeff in zip(terms, coefficients, strict=True)
            ))
            for name in elements
        }
    electrons = [term["settings"]["electron_count"] for term in terms]
    residual = None
    if all(_finite(count) for count in electrons):
        residual = _weighted_sum(electrons, coefficients)
    return {
        "element_residuals": residues,
        "electron_residual": residual,
        "periodic_cell_residual": int(sum(
            coeff for term, coeff in zip(terms, coefficients, strict=True) if term["role"] == "periodic"
        )),
    }


def _can_combine(data: dict, conflicts: list[str], extra_unknowns: list[str] | None = None) -> bool:
    return not conflicts and not (extra_unknowns or []) and data["protocol_status"] == "conditional"


def _policy_tag(audit: dict) -> str:
    return "catalysis-static-v2" if audit.get("policy") == "catalysis-static-pbe-v2" else "catalysis-static-v1"


def _spin_warnings(audit: dict) -> list[str]:
    spin = audit.get("spin_audit") or {}
    notes: list[str] = []
    if spin.get("has_anomalies"):
        notes.append("Spin/magnetization anomalies were detected in the static audit. Review audit.spin_audit.")
    if spin.get("diagnostics"):
        notes.append("Projected collinear site moments were unavailable or unreadable for at least one spin-polarized term.")
    return notes


def _result(
    command: str,
    audit: dict,
    detail: dict,
    conflicts: list[str],
    warning: str,
    *,
    extra_unknowns: list[str] | None = None,
    extra_warnings: list[str] | None = None,
    scope: str = _SCOPE,
    policy: str | None = None,
) -> ResultEnvelope:
    unknowns = list(extra_unknowns or [])
    usable = _can_combine(audit, conflicts, unknowns)
    invalid = bool(conflicts or audit["conflicts"])
    data = {
        "policy": policy or _policy_tag(audit),
        "audit": audit,
        "chemistry_conflicts": conflicts,
        "evidence_grade": ("CONDITIONALLY_USABLE" if usable else
                           "INVALID_FOR_STATED_PURPOSE" if invalid else "NOT_YET_TRUSTED"),
        **detail,
    }
    warnings = [scope, warning, *_spin_warnings(audit), *(extra_warnings or [])] if usable else [
        "No derived energy was licensed. Review chemistry_conflicts and the audit conflicts and unknowns.",
        *_spin_warnings(audit),
        *(extra_warnings or []),
    ]
    result = ResultEnvelope(
        command=command, status=Status.PARTIAL if usable else Status.UNKNOWN, data=data, warnings=warnings,
    )
    if len(result.model_dump_json().encode()) > PAGE_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Catalysis evidence exceeds the 192 KiB response limit.")
    return result


def _reaction(
    context: PluginContext, params: dict, paths: list[str], roles: list[str],
    coefficients: list[Fraction], *, adsorption: bool,
) -> ResultEnvelope:
    audit = _audit(context, params, paths, roles)
    terms = [dict(term) for term in audit["terms"]]
    audit = {**audit, "terms": terms}
    balance = _balance(terms, coefficients)
    conflicts = []
    if balance["periodic_cell_residual"]:
        conflicts.append("periodic_cells_unbalanced")
    if balance["element_residuals"] and any(v != "0" for v in balance["element_residuals"].values()):
        conflicts.append("elements_unbalanced")
    if balance["electron_residual"] is not None and abs(balance["electron_residual"]) > 1e-6:
        conflicts.append("electrons_unbalanced")
    if adsorption and terms[2]["composition"]:
        counts = terms[2]["composition"]
        atoms, kind = sum(counts.values()), params["reference_kind"]
        if ((kind == "atom" and atoms != 1) or (kind == "molecule" and atoms < 2)
                or (kind == "half_diatomic" and (atoms != 2 or len(counts) != 1))):
            conflicts.append("reference_kind_mismatch")
    total = None
    if _can_combine(audit, conflicts):
        total = _weighted_sum([t["energy_eV"] for t in terms], coefficients)
        if total is None or balance["electron_residual"] is None:
            raise _invalid_evidence()
    detail = {"balance": balance, "reaction_energy_eV": total}
    if adsorption:
        count = params["adsorbate_count"]
        detail.update(
            reference_kind=params["reference_kind"], adsorbate_count=count,
            adsorption_energy_eV_per_adsorbate=total / count if total is not None else None,
        )
        return _result(
            "catalysis.adsorption_energy", audit, detail, conflicts,
            "Negative values lower the chosen energy relative to the declared clean surface and reference.",
        )
    return _result(
        "catalysis.reaction_energy", audit, detail, conflicts,
        "Energy is per written reaction with positive products and negative reactants.",
    )


def adsorption_energy(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    paths = [params[key] for key in ("adsorbed_path", "clean_path", "reference_path")]
    divisor = 2 if params["reference_kind"] == "half_diatomic" else 1
    coefficients = [Fraction(1), Fraction(-1), Fraction(-params["adsorbate_count"], divisor)]
    return _reaction(context, params, paths, ["periodic", "periodic", "isolated"], coefficients, adsorption=True)


def reaction_energy(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    paths, roles, coefficients = params["calculation_paths"], params["roles"], params["coefficients"]
    if len(roles) != len(paths) or len(coefficients) != len(paths) or 0 in coefficients:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Supply one role and one nonzero coefficient per path.")
    cells = [value for role, value in zip(roles, coefficients, strict=True) if role == "periodic"]
    if not any(c < 0 for c in cells) or not any(c > 0 for c in cells):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Include periodic reactant and product cells.")
    return _reaction(context, params, paths, roles, list(map(Fraction, coefficients)), adsorption=False)


def _evaluate_saddle_vibration(
    context: PluginContext,
    params: dict[str, Any],
    transition_path: str,
    conflicts: list[str],
) -> tuple[dict[str, Any], list[str]]:
    workspace = params["workspace_id"]
    vib_path = params["vibration_path"]
    assume_defaults = params.get("assume_default_masses", False)
    min_imag = float(params.get("min_imaginary_wavenumber_cm_inverse", 50.0))
    reaction_coord = params.get("reaction_coordinate")
    saddle_unknowns: list[str] = []

    modes, first = collect_pages(
        context,
        _READ_VIBRATIONS,
        {"workspace_id": workspace, "calculation_path": vib_path, "assume_default_masses": assume_defaults},
        limit=256,
        allowed_statuses=(Status.OK, Status.PARTIAL),
        allow_warnings=True,
        max_rows=3072,
        require_non_empty=True,
    )
    meta = first.header
    if reaction_coord is not None and not 1 <= reaction_coord <= len(modes):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "reaction_coordinate exceeds the OUTCAR mode count.")

    ts_geom = read_structure_geometry(context, workspace, transition_path, source="POSCAR")
    vib_geom = read_structure_geometry(context, workspace, vib_path, source="POSCAR")
    if ts_geom is None or vib_geom is None:
        geometry_verified = False
        saddle_unknowns.append("vibration_geometry_unverified")
    elif geometries_match(ts_geom, vib_geom):
        geometry_verified = True
    else:
        geometry_verified = False
        conflicts.append("vibration_geometry_mismatch")

    completed = meta.get("completed") is True
    diagnostics = list(meta.get("diagnostics") or [])
    if not completed:
        saddle_unknowns.append("vibration_incomplete")
    if diagnostics:
        saddle_unknowns.append("vibration_diagnostics")

    significant: list[dict[str, Any]] = []
    small: list[dict[str, Any]] = []
    for row in modes:
        if row.get("kind") != "imaginary":
            continue
        trans_frac = row.get("translation_fraction")
        if trans_frac is not None and trans_frac >= _MIN_RIGID_PROJECTION:
            continue
        entry = {
            "mode_index": row["mode_index"],
            "wavenumber_cm_inverse": row["wavenumber_cm_inverse"],
            "energy_meV": row["energy_meV"],
        }
        if row["energy_meV"] > 0 and row["wavenumber_cm_inverse"] >= min_imag:
            significant.append(entry)
        else:
            small.append(entry)

    coord_ok = True
    if reaction_coord is not None:
        target = modes[reaction_coord - 1]
        if target.get("kind") != "imaginary" or target.get("energy_meV", 0) <= 0:
            conflicts.append("saddle_reaction_coordinate_not_imaginary")
            coord_ok = False
        elif (target.get("translation_fraction") or 0.0) >= _MIN_RIGID_PROJECTION:
            conflicts.append("saddle_reaction_coordinate_is_translation")
            coord_ok = False
        elif target.get("wavenumber_cm_inverse", 0.0) < min_imag:
            conflicts.append("saddle_reaction_coordinate_too_small")
            coord_ok = False

    if len(significant) == 0:
        conflicts.append("saddle_no_imaginary_mode")
    elif len(significant) >= 2:
        conflicts.append("saddle_multiple_imaginary_modes")
    if small:
        saddle_unknowns.append("saddle_additional_small_imaginary_modes")

    unique_imag = (
        len(significant) == 1
        and len(small) == 0
        and (reaction_coord is None or significant[0]["mode_index"] == reaction_coord)
        and geometry_verified
        and completed
        and not diagnostics
        and coord_ok
    )
    evidence = {
        "status": "verified" if unique_imag else "conflict" if any(c.startswith("saddle_") or c == "vibration_geometry_mismatch" for c in conflicts) else "unknown",
        "vibration_path": vib_path,
        "source_dataset_id": meta.get("dataset_id"),
        "source_files": meta.get("source_files") or [],
        "geometry_verified": geometry_verified,
        "completed": completed,
        "diagnostics": diagnostics,
        "unique_imaginary_mode": unique_imag,
        "reaction_coordinate_mode": reaction_coord if reaction_coord is not None else (significant[0]["mode_index"] if len(significant) == 1 else None),
        "significant_imaginary_modes": significant,
        "small_imaginary_modes": small,
        "blocking_reasons": sorted(set(saddle_unknowns)),
    }
    return evidence, saddle_unknowns


def _evaluate_neb_linkage(
    context: PluginContext,
    params: dict[str, Any],
    paths: list[str],
    conflicts: list[str],
) -> tuple[dict[str, Any], list[str]]:
    workspace = params["workspace_id"]
    neb_path = params["neb_path"]
    requested_climb = params.get("neb_climbing_image")
    neb_unknowns: list[str] = []

    neb_resp = context.call(
        _READ_NEB,
        workspace_id=workspace,
        calculation_path=neb_path,
        energy_quantity=params["energy_quantity"],
        magnetization_jump_threshold_mub=params.get("magnetization_jump_threshold_mub", 0.5),
    )
    if (not isinstance(neb_resp, ResultEnvelope) or neb_resp.command != _READ_NEB
            or neb_resp.errors or not isinstance(neb_resp.data, dict)):
        raise _invalid_evidence()
    neb = neb_resp.data
    image_count = neb["image_count"]
    if requested_climb is not None and not 1 <= requested_climb <= image_count:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "neb_climbing_image exceeds the NEB intermediate image count.")
    climb_idx = requested_climb if requested_climb is not None else (neb.get("highest_energy_image") or {}).get("image_index")

    if neb.get("conflicts"):
        conflicts.append("neb_path_conflicts")

    init_geom = read_structure_geometry(context, workspace, paths[0], source="POSCAR")
    ts_geom = read_structure_geometry(context, workspace, paths[1], source="POSCAR")
    final_geom = read_structure_geometry(context, workspace, paths[2], source="POSCAR")
    neb_00 = read_structure_geometry(context, workspace, _join_rel(neb_path, "00"), source="POSCAR")
    neb_end = read_structure_geometry(context, workspace, _join_rel(neb_path, f"{image_count + 1:02d}"), source="POSCAR")

    geometry_matched = False
    if climb_idx is None:
        neb_unknowns.append("neb_climbing_image_unavailable")
    else:
        climb_row = next((row for row in neb["images"] if row["image_index"] == climb_idx), None)
        climb_source = climb_row["geometry_source"] if climb_row else "POSCAR"
        neb_climb = read_structure_geometry(context, workspace, _join_rel(neb_path, f"{climb_idx:02d}"), source=climb_source)
        if any(item is None for item in (init_geom, ts_geom, final_geom, neb_00, neb_end, neb_climb)):
            neb_unknowns.append("neb_geometry_unverified")
        elif (
            geometries_match(init_geom, neb_00)  # type: ignore[arg-type]
            and geometries_match(final_geom, neb_end)  # type: ignore[arg-type]
            and geometries_match(ts_geom, neb_climb)  # type: ignore[arg-type]
        ):
            geometry_matched = True
        else:
            conflicts.append("neb_geometry_mismatch")

    converged = bool(neb.get("all_intermediate_images_converged")) and neb_resp.status != Status.UNKNOWN
    if not converged:
        neb_unknowns.append("neb_path_not_converged")

    evidence = {
        "status": "verified" if (converged and geometry_matched and not neb.get("conflicts")) else "conflict" if any(c.startswith("neb_") for c in conflicts) else "unknown",
        "neb_path": neb_path,
        "image_count": image_count,
        "climbing_image_requested": requested_climb,
        "matched_climbing_image": climb_idx,
        "all_intermediate_images_converged": bool(neb.get("all_intermediate_images_converged")),
        "geometry_matched": geometry_matched,
        "neb_forward_barrier_eV": neb.get("forward_barrier_eV"),
        "neb_reverse_barrier_eV": neb.get("reverse_barrier_eV"),
        "source_files": neb.get("source_files") or [],
        "blocking_reasons": sorted(set(neb_unknowns)),
    }
    return evidence, neb_unknowns


def barrier(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    if params.get("reaction_coordinate") is not None and not params.get("vibration_path"):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "reaction_coordinate requires vibration_path.")
    if params.get("neb_climbing_image") is not None and not params.get("neb_path"):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "neb_climbing_image requires neb_path.")

    paths = [params[key] for key in ("initial_path", "transition_path", "final_path")]
    audit = _audit(context, params, paths, ["periodic"] * 3)
    terms = [dict(term) for term in audit["terms"]]
    audit = {**audit, "terms": terms}
    conflicts: list[str] = []
    extra_unknowns: list[str] = []
    for term, label in zip(terms, ("initial", "candidate", "final"), strict=True):
        term["state"] = label
    if len({t["species_order_sha256"] for t in terms if t["species_order_sha256"]}) > 1:
        conflicts.append("ordered_species_mismatch")

    saddle_evidence: dict[str, Any] | None = None
    neb_evidence: dict[str, Any] | None = None
    if params.get("vibration_path"):
        saddle_evidence, vib_unknowns = _evaluate_saddle_vibration(context, params, paths[1], conflicts)
        extra_unknowns.extend(vib_unknowns)
    if params.get("neb_path"):
        neb_evidence, neb_unknowns = _evaluate_neb_linkage(context, params, paths, conflicts)
        extra_unknowns.extend(neb_unknowns)

    has_vib = bool(saddle_evidence and saddle_evidence["unique_imaginary_mode"])
    has_neb = bool(
        neb_evidence
        and neb_evidence["all_intermediate_images_converged"]
        and neb_evidence["geometry_matched"]
        and not any(u.startswith("neb_") for u in extra_unknowns)
        and not any(c.startswith("neb_") for c in conflicts)
    )
    if has_vib and has_neb:
        verification_level = "neb_and_unique_imaginary_verified"
    elif has_vib:
        verification_level = "local_first_order_saddle"
    elif has_neb:
        verification_level = "neb_path_linked"
    else:
        verification_level = "none"

    spin_audit = audit.get("spin_audit") or {}
    if not spin_audit.get("active"):
        spin_consistent: bool | None = None
    else:
        bad_spin_codes = {"spin.total_moment_jump", "spin.transition_metal_moment_jump", "spin.transition_metal_spin_flip"}
        spin_consistent = not any(item.get("code") in bad_spin_codes for item in spin_audit.get("anomalies") or [])

    ts_verified = (
        verification_level == "neb_and_unique_imaginary_verified"
        and audit["protocol_status"] == "conditional"
        and not conflicts
        and not extra_unknowns
    )
    detail: dict[str, Any] = {
        "forward_barrier_eV": None,
        "reverse_barrier_eV": None,
        "reaction_energy_eV": None,
        "transition_state_verified": ts_verified,
        "saddle_verification_level": verification_level,
        "spin_state_consistent": spin_consistent,
        "saddle_evidence": saddle_evidence,
        "neb_evidence": neb_evidence,
        "extra_unknowns": sorted(set(extra_unknowns)),
    }
    if _can_combine(audit, conflicts, extra_unknowns):
        start, candidate, end = (t["energy_eV"] for t in terms)
        if candidate < max(start, end):
            conflicts.append("candidate_below_endpoint")
            detail["transition_state_verified"] = False
        else:
            forward, reverse, delta = candidate - start, candidate - end, end - start
            if not all(_finite(value) for value in (forward, reverse, delta)):
                raise _invalid_evidence()
            detail.update(forward_barrier_eV=forward, reverse_barrier_eV=reverse, reaction_energy_eV=delta)

    note = (
        "Both converged CI-NEB path linkage and unique significant imaginary mode matched the geometries; "
        "weak potential identity and IRC/connectivity beyond the discrete NEB band still require independent review."
        if detail["transition_state_verified"]
        else "A candidate maximum does not verify a saddle point, connectivity, NEB convergence or a rate."
    )
    return _result("catalysis.barrier", audit, detail, conflicts, note, extra_unknowns=extra_unknowns)


def _parse_excluded_spec(spec: str) -> list[int]:
    stripped = spec.strip()
    if not stripped:
        return []
    parts = [part.strip() for part in stripped.split(",")]
    try:
        indices = [int(part) for part in parts]
    except ValueError:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Invalid excluded_modes_specs entry.") from None
    if any(idx < 1 or idx > 3072 for idx in indices) or len(indices) != len(set(indices)):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "excluded_modes_specs contains duplicate or out-of-range indices.")
    return indices


def _call_thermo(context: PluginContext, command: str, kwargs: dict[str, Any]) -> ResultEnvelope:
    try:
        resp = context.call(command, **kwargs)
    except WorkbenchError as exc:
        if exc.code in _UNAVAILABLE_PLUGIN_CODES:
            raise WorkbenchError(
                ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                "Enable the thermodynamics plugin before evaluating catalysis free energy.",
            ) from None
        raise
    if not isinstance(resp, ResultEnvelope):
        raise _invalid_evidence()
    if resp.status in {Status.INVALID, Status.ERROR}:
        err = resp.errors[0] if resp.errors else None
        if err and err.code in _UNAVAILABLE_PLUGIN_CODES:
            raise WorkbenchError(
                ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                "Enable the thermodynamics plugin before evaluating catalysis free energy.",
            )
        raise WorkbenchError(
            err.code if err else ErrorCode.CALCULATION_INVALID,
            err.message if err else "Thermodynamic evaluation failed.",
            details=err.details if err else {},
        )
    if not isinstance(resp.data, dict):
        raise _invalid_evidence()
    return resp


def free_energy(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    paths: list[str] = params["calculation_paths"]
    n = len(paths)
    roles: list[str] = params["roles"]
    coefficients: list[int] = params["coefficients"]
    temperature: float = float(params["temperature_k"])
    models: list[str] = params["thermal_models"]
    vib_paths: list[str | None] = params["vibration_paths"]
    specs: list[str] = params.get("excluded_modes_specs") or ([""] * n)
    rxn_coords: list[int | None] = params.get("reaction_coordinates") or ([None] * n)
    pressures: list[float | None] = params.get("pressures_pa") or ([None] * n)
    geometries: list[str | None] = params.get("geometries") or ([None] * n)
    symmetries: list[int | None] = params.get("symmetry_numbers") or ([None] * n)
    degeneracies: list[int | None] = params.get("electronic_degeneracies") or ([None] * n)
    cutoff_cm = params.get("low_frequency_cutoff_cm_inverse")
    assume_defaults = params.get("assume_default_masses", False)

    for label, arr in (
        ("roles", roles),
        ("coefficients", coefficients),
        ("thermal_models", models),
        ("vibration_paths", vib_paths),
        ("excluded_modes_specs", specs),
        ("reaction_coordinates", rxn_coords),
        ("pressures_pa", pressures),
        ("geometries", geometries),
        ("symmetry_numbers", symmetries),
        ("electronic_degeneracies", degeneracies),
    ):
        if len(arr) != n:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{label}' must match calculation_paths length.")
    if 0 in coefficients:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Coefficients must be nonzero integers.")
    cells = [value for role, value in zip(roles, coefficients, strict=True) if role == "periodic"]
    if not any(c < 0 for c in cells) or not any(c > 0 for c in cells):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Include periodic reactant and product cells.")

    parsed_excluded: list[list[int]] = []
    for i in range(n):
        model = models[i]
        excluded = _parse_excluded_spec(specs[i])
        parsed_excluded.append(excluded)
        if model == "ideal_gas":
            if roles[i] != "isolated":
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "ideal_gas thermal model requires role='isolated'.")
            if temperature < 1.0:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "ideal_gas thermal model requires temperature_k >= 1.")
            if not vib_paths[i]:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "ideal_gas thermal model requires vibration_paths entry.")
            if any(val is None for val in (pressures[i], geometries[i], symmetries[i], degeneracies[i])):
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "ideal_gas term requires pressure_pa, geometry, symmetry_number and electronic_degeneracy.")
            if rxn_coords[i] is not None:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "ideal_gas term does not accept reaction_coordinate.")
            expected_rigid = 5 if geometries[i] == "linear" else 6
            if len(excluded) != expected_rigid:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"ideal_gas {geometries[i]} term requires {expected_rigid} rigid mode indices.")
        elif model == "harmonic":
            if not vib_paths[i]:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "harmonic thermal model requires vibration_paths entry.")
            if any(val is not None for val in (pressures[i], geometries[i], symmetries[i], degeneracies[i])):
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "harmonic term does not accept gas-phase parameters.")
            if len(excluded) not in {0, 3}:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "harmonic term accepts 0 or 3 translation mode indices.")
        else:  # "none"
            if vib_paths[i] is not None or rxn_coords[i] is not None or excluded:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "thermal_model='none' forbids vibration_path, reaction_coordinate and excluded modes.")
            if any(val is not None for val in (pressures[i], geometries[i], symmetries[i], degeneracies[i])):
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "thermal_model='none' forbids gas-phase parameters.")

    audit = _audit(context, params, paths, roles)
    terms = [dict(term) for term in audit["terms"]]
    audit = {**audit, "terms": terms}
    frac_coeffs = list(map(Fraction, coefficients))
    balance = _balance(terms, frac_coeffs)
    conflicts: list[str] = []
    if balance["periodic_cell_residual"]:
        conflicts.append("periodic_cells_unbalanced")
    if balance["element_residuals"] and any(v != "0" for v in balance["element_residuals"].values()):
        conflicts.append("elements_unbalanced")
    if balance["electron_residual"] is not None and abs(balance["electron_residual"]) > 1e-6:
        conflicts.append("electrons_unbalanced")

    thermal_unknowns: list[str] = []
    extra_warnings: list[str] = []
    term_summaries: list[dict[str, Any]] = []
    any_omitted = False

    for i in range(n):
        model = models[i]
        term = terms[i]
        if model == "none":
            any_omitted = True
            term_summaries.append({
                "input_index": i + 1,
                "calculation_path": paths[i],
                "thermal_model": "none",
                "explicitly_omitted": True,
                "status": "omitted",
                "zpe_eV": 0.0,
                "enthalpy_correction_eV": 0.0,
                "entropy_eV_per_K": 0.0,
                "TS_eV": 0.0,
                "free_energy_correction_eV": 0.0,
                "electronic_energy_eV": term.get("energy_eV"),
                "total_free_energy_eV": term.get("energy_eV"),
                "clamped_low_frequency_modes": [],
                "blocking_reasons": [],
                "source_dataset_id": None,
                "source_files": [],
            })
            continue

        vpath = vib_paths[i]
        assert vpath is not None
        static_geom = read_structure_geometry(context, params["workspace_id"], paths[i], source="POSCAR")
        vib_geom = read_structure_geometry(context, params["workspace_id"], vpath, source="POSCAR")
        if static_geom is None or vib_geom is None:
            thermal_unknowns.append(f"term_{i + 1}_vibration_geometry_unverified")
        elif not geometries_match(static_geom, vib_geom):
            conflicts.append("vibration_geometry_mismatch")

        common_kwargs: dict[str, Any] = {
            "workspace_id": params["workspace_id"],
            "calculation_path": vpath,
            "assume_default_masses": assume_defaults,
            "temperature_k": temperature,
        }
        if cutoff_cm is not None:
            common_kwargs["low_frequency_cutoff_cm_inverse"] = cutoff_cm
        if model == "harmonic":
            if parsed_excluded[i]:
                common_kwargs["translation_modes"] = parsed_excluded[i]
            if rxn_coords[i] is not None:
                common_kwargs["reaction_coordinate"] = rxn_coords[i]
            resp = _call_thermo(context, _THERMO_HARMONIC, common_kwargs)
        else:
            common_kwargs.update(
                pressure_pa=pressures[i],
                geometry=geometries[i],
                symmetry_number=symmetries[i],
                electronic_degeneracy=degeneracies[i],
                rigid_modes=parsed_excluded[i],
            )
            resp = _call_thermo(context, _THERMO_IDEAL_GAS, common_kwargs)

        tdata = resp.data
        reasons = list(tdata.get("blocking_reasons") or [])
        if resp.status == Status.UNKNOWN or reasons or not isinstance(tdata.get("vibrations"), dict):
            thermal_unknowns.append(f"term_{i + 1}_thermal_unknown")
            term_summaries.append({
                "input_index": i + 1,
                "calculation_path": paths[i],
                "vibration_path": vpath,
                "thermal_model": model,
                "explicitly_omitted": False,
                "status": "unknown",
                "zpe_eV": None,
                "enthalpy_correction_eV": None,
                "entropy_eV_per_K": None,
                "TS_eV": None,
                "free_energy_correction_eV": None,
                "electronic_energy_eV": term.get("energy_eV"),
                "total_free_energy_eV": None,
                "clamped_low_frequency_modes": tdata.get("clamped_low_frequency_modes") or [],
                "blocking_reasons": reasons,
                "source_dataset_id": tdata.get("source_dataset_id"),
                "source_files": tdata.get("source_files") or [],
            })
            continue

        vib = tdata["vibrations"]
        if model == "harmonic":
            h_corr = float(vib["vibrational_internal_energy_eV"])
            s_corr = float(vib["vibrational_entropy_eV_per_K"])
            ts_corr = float(vib["vibrational_TS_eV"])
            g_corr = float(vib["vibrational_helmholtz_eV"])
        else:
            gas = tdata["ideal_gas"]
            h_corr = float(gas["enthalpy_correction_eV"])
            s_corr = float(gas["total_entropy_eV_per_K"])
            ts_corr = temperature * s_corr
            g_corr = float(gas["gibbs_correction_eV"])
        elec = term.get("energy_eV")
        total_g = float(elec) + g_corr if _finite(elec) else None
        term_summaries.append({
            "input_index": i + 1,
            "calculation_path": paths[i],
            "vibration_path": vpath,
            "thermal_model": model,
            "explicitly_omitted": False,
            "status": "partial",
            "zpe_eV": float(vib["zpe_eV"]),
            "enthalpy_correction_eV": h_corr,
            "entropy_eV_per_K": s_corr,
            "TS_eV": ts_corr,
            "free_energy_correction_eV": g_corr,
            "electronic_energy_eV": elec,
            "total_free_energy_eV": total_g,
            "clamped_low_frequency_modes": tdata.get("clamped_low_frequency_modes") or [],
            "blocking_reasons": [],
            "source_dataset_id": tdata.get("source_dataset_id"),
            "source_files": tdata.get("source_files") or [],
        })

    if any_omitted:
        extra_warnings.append("One or more terms explicitly selected thermal_model='none'; verify rigid-substrate cancellation independently.")
    if cutoff_cm is not None:
        extra_warnings.append(f"Truhlar low-frequency entropy floor of {cutoff_cm} cm^-1 was applied where real modes fell below cutoff.")

    detail: dict[str, Any] = {
        "temperature_K": temperature,
        "low_frequency_cutoff_cm_inverse": cutoff_cm,
        "balance": balance,
        "thermal_terms": term_summaries,
        "thermal_unknowns": sorted(set(thermal_unknowns)),
        "electronic_reaction_energy_eV": None,
        "delta_zpe_eV": None,
        "delta_enthalpy_correction_eV": None,
        "delta_entropy_eV_per_K": None,
        "delta_TS_eV": None,
        "thermal_free_energy_correction_eV": None,
        "reaction_enthalpy_eV": None,
        "reaction_free_energy_eV": None,
        "solvation_correction_eV": None,
    }
    if _can_combine(audit, conflicts, thermal_unknowns):
        elec_delta = _weighted_sum([float(t["energy_eV"]) for t in terms], frac_coeffs)
        zpe_delta = _weighted_sum([float(s["zpe_eV"]) for s in term_summaries], frac_coeffs)
        h_delta = _weighted_sum([float(s["enthalpy_correction_eV"]) for s in term_summaries], frac_coeffs)
        s_delta = _weighted_sum([float(s["entropy_eV_per_K"]) for s in term_summaries], frac_coeffs)
        ts_delta = _weighted_sum([float(s["TS_eV"]) for s in term_summaries], frac_coeffs)
        g_corr_delta = _weighted_sum([float(s["free_energy_correction_eV"]) for s in term_summaries], frac_coeffs)
        if any(v is None for v in (elec_delta, zpe_delta, h_delta, s_delta, ts_delta, g_corr_delta)):
            raise _invalid_evidence()
        detail.update(
            electronic_reaction_energy_eV=elec_delta,
            delta_zpe_eV=zpe_delta,
            delta_enthalpy_correction_eV=h_delta,
            delta_entropy_eV_per_K=s_delta,
            delta_TS_eV=ts_delta,
            thermal_free_energy_correction_eV=g_corr_delta,
            reaction_enthalpy_eV=elec_delta + h_delta,  # type: ignore[operator]
            reaction_free_energy_eV=elec_delta + g_corr_delta,  # type: ignore[operator]
        )

    return _result(
        "catalysis.free_energy",
        audit,
        detail,
        conflicts,
        "Reaction free energy equals electronic energy change plus explicitly selected thermal corrections (positive products, negative reactants).",
        extra_unknowns=thermal_unknowns,
        extra_warnings=extra_warnings,
        scope=_FREE_ENERGY_SCOPE,
        policy="catalysis-free-energy-v1",
    )
