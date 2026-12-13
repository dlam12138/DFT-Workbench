"""Balance named cells exactly before evaluating conditional static energy differences."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import PAGE_BYTES

_AUDIT = "vasp.audit_static_terms"
_SCOPE = (
    "Conditional static electronic energies only. Verify spin and reference states, surface coverage, "
    "vacuum, potential identity and numerical convergence independently. No thermal corrections included."
)


def _invalid_evidence() -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, "The static term audit is incomplete or inconsistent.")


def _finite(value: Any) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


def _audit(context: PluginContext, params: dict, paths: list[str], roles: list[str]) -> dict:
    response = context.call(
        _AUDIT, workspace_id=params["workspace_id"], calculation_paths=paths,
        roles=roles, energy_quantity=params["energy_quantity"],
    )
    if (not isinstance(response, ResultEnvelope) or response.command != _AUDIT or response.errors
            or not isinstance(response.data, dict)):
        raise _invalid_evidence()
    data = response.data
    state, terms = data.get("protocol_status"), data.get("terms")
    if (data.get("policy") != "neutral-static-pbe-v1" or data.get("workspace_id") != params["workspace_id"]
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


def _can_combine(data: dict, conflicts: list[str]) -> bool:
    return not conflicts and data["protocol_status"] == "conditional"


def _result(command: str, audit: dict, detail: dict, conflicts: list[str], warning: str) -> ResultEnvelope:
    usable = _can_combine(audit, conflicts)
    invalid = conflicts or audit["conflicts"]
    data = {
        "policy": "catalysis-static-v1", "audit": audit, "chemistry_conflicts": conflicts,
        "evidence_grade": ("CONDITIONALLY_USABLE" if usable else
                           "INVALID_FOR_STATED_PURPOSE" if invalid else "NOT_YET_TRUSTED"),
        **detail,
    }
    result = ResultEnvelope(
        command=command, status=Status.PARTIAL if usable else Status.UNKNOWN, data=data,
        warnings=[_SCOPE, warning] if usable else [
            "No derived energy was licensed. Review chemistry_conflicts and the audit conflicts and unknowns."
        ],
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


def barrier(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    paths = [params[key] for key in ("initial_path", "transition_path", "final_path")]
    audit = _audit(context, params, paths, ["periodic"] * 3)
    terms = [dict(term) for term in audit["terms"]]
    audit = {**audit, "terms": terms}
    conflicts = []
    for term, label in zip(terms, ("initial", "candidate", "final"), strict=True):
        term["state"] = label
    if len({t["species_order_sha256"] for t in terms if t["species_order_sha256"]}) > 1:
        conflicts.append("ordered_species_mismatch")
    detail = {
        "forward_barrier_eV": None, "reverse_barrier_eV": None,
        "reaction_energy_eV": None, "transition_state_verified": False,
    }
    if _can_combine(audit, conflicts):
        start, candidate, end = (t["energy_eV"] for t in terms)
        if candidate < max(start, end):
            conflicts.append("candidate_below_endpoint")
        else:
            forward, reverse, delta = candidate - start, candidate - end, end - start
            if not all(_finite(value) for value in (forward, reverse, delta)):
                raise _invalid_evidence()
            detail.update(forward_barrier_eV=forward, reverse_barrier_eV=reverse, reaction_energy_eV=delta)
    return _result(
        "catalysis.barrier", audit, detail, conflicts,
        "A candidate maximum does not verify a saddle point, connectivity, NEB convergence or a rate.",
    )
