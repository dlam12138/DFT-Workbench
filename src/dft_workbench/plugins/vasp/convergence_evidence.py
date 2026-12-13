"""Convergence and completion evidence for inspection and stage handoff."""

from __future__ import annotations

from typing import Any

from ...core.models import ConvergenceStatus

IONIC_SETTING_NAMES = ("NSW", "IBRION")


def convergence_from_flags(
    outcar: Any, xml: Any, *, allow_xml_fallback: bool = True,
) -> tuple[ConvergenceStatus, bool]:
    conflict = type(outcar) is bool and type(xml) is bool and outcar != xml
    if conflict:
        return ConvergenceStatus.UNKNOWN, True
    if type(outcar) is bool:
        return (ConvergenceStatus.CONVERGED if outcar else ConvergenceStatus.NOT_CONVERGED), False
    if allow_xml_fallback and type(xml) is bool:
        return (ConvergenceStatus.CONVERGED if xml else ConvergenceStatus.NOT_CONVERGED), False
    return ConvergenceStatus.UNKNOWN, False


def allow_companion_convergence(outcar: dict[str, Any], completed: bool) -> bool:
    # A newer, unfinished OUTCAR run or step cannot inherit a companion's last result.
    return not outcar.get("unfinished_iteration") and (completed or (outcar.get("vasp_version_marker_count") or outcar.get("version_marker_count", 0)) <= 1)


def ionic_convergence_from_evidence(
    requested: dict[str, Any],
    outcar: dict[str, Any],
    vasprun: dict[str, Any],
    *,
    outcar_reached_accuracy: bool | None,
    allow_fallback: bool,
    oszicar_ionic_steps: int = 0,
) -> tuple[ConvergenceStatus, bool, list[str]]:
    reports: dict[str, list[tuple[str, Any]]] = {}
    conflicts: set[str] = set()
    sources = [("OUTCAR", outcar)]
    if allow_fallback:
        sources.append(("vasprun.xml", vasprun))
    for role, source in sources:
        parameters = source.get("parameters", {})
        for name in IONIC_SETTING_NAMES:
            if name in source.get("parameter_conflicts", ()):
                conflicts.add(name)
            if name in parameters:
                reports.setdefault(name, []).append((role, parameters[name]))
    if not reports and not conflicts:
        reports = {name: [("INCAR", requested[name])] for name in IONIC_SETTING_NAMES if name in requested}

    values: dict[str, int] = {}
    evidence = []
    for name, observations in reports.items():
        value = observations[0][1]
        if any(type(other) is not type(value) or other != value for _, other in observations[1:]):
            conflicts.add(name)
        if name not in conflicts and type(value) is int:
            values[name] = value
            roles = " and ".join(role for role, _ in observations)
            evidence.append(f"{name}={value} from {roles}.")

    if conflicts:
        evidence.append("Conflicting ionic execution settings: " + ", ".join(sorted(conflicts)) + ".")
    if values.get("NSW") == 0 or values.get("IBRION") == -1:
        return ConvergenceStatus.NOT_APPLICABLE, False, evidence
    if conflicts:
        return ConvergenceStatus.UNKNOWN, True, evidence

    xml_ionic = vasprun.get("converged_ionic")
    ionic, conflict = convergence_from_flags(
        True if outcar_reached_accuracy else None, xml_ionic, allow_xml_fallback=allow_fallback,
    )
    if outcar_reached_accuracy:
        evidence.append("OUTCAR contains 'reached required accuracy' in the final step.")
    if type(xml_ionic) is bool:
        evidence.append(f"vasprun.xml reports converged_ionic={str(xml_ionic).lower()}.")
    nsw = values.get("NSW")
    if not conflict and ionic == ConvergenceStatus.UNKNOWN and allow_fallback and nsw is not None and oszicar_ionic_steps >= nsw > 0:
        ionic = ConvergenceStatus.NOT_CONVERGED
    return ionic, conflict, evidence


def evaluate_handoff_convergence(
    parameters: dict[str, Any],
    outcar: dict[str, Any],
    vasprun: dict[str, Any],
    oszicar_ionic_steps: int,
    parameter_sources: dict[str, list[str]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Assess the three independent source-stage convergence/completion axes."""
    parameter_sources = parameter_sources or {}
    outcar_electronic = outcar.get("electronic_converged")
    xml_electronic = vasprun.get("converged_electronic")
    completed = outcar.get("completed") is True
    allow_fallback = allow_companion_convergence(outcar, completed)
    electronic, electronic_conflict = convergence_from_flags(
        outcar_electronic, xml_electronic, allow_xml_fallback=allow_fallback,
    )
    electronic_files = []
    if type(outcar_electronic) is bool:
        electronic_files.append("OUTCAR")
    if type(xml_electronic) is bool and (allow_fallback or type(outcar_electronic) is bool):
        electronic_files.append("vasprun.xml")

    nsw = parameters.get("NSW")
    ibrion = parameters.get("IBRION")
    xml_ionic = vasprun.get("converged_ionic")
    outcar_ionic = True if outcar.get("ionic_reached_accuracy") else None
    ionic_status, ionic_conflict = convergence_from_flags(outcar_ionic, xml_ionic, allow_xml_fallback=allow_fallback)
    if nsw == 0 or ibrion == -1:
        ionic = ConvergenceStatus.NOT_APPLICABLE.value
        ionic_files = list(dict.fromkeys(parameter_sources.get("NSW", []) + parameter_sources.get("IBRION", [])))
        ionic_evidence = "No ionic relaxation was requested by the reported stage settings."
    elif ionic_conflict:
        ionic = ConvergenceStatus.UNKNOWN.value
        ionic_files = ["OUTCAR", "vasprun.xml"]
        ionic_evidence = "OUTCAR and vasprun.xml report conflicting ionic convergence."
    elif outcar_ionic:
        ionic = ConvergenceStatus.CONVERGED.value
        ionic_files = ["OUTCAR"]
        ionic_evidence = "OUTCAR reports reached required accuracy."
    elif ionic_status != ConvergenceStatus.UNKNOWN:
        ionic = ionic_status.value
        ionic_files = ["vasprun.xml"]
        ionic_evidence = "vasprun.xml reports ionic convergence."
    elif allow_fallback and type(nsw) is int and nsw > 0 and oszicar_ionic_steps >= nsw:
        ionic = ConvergenceStatus.NOT_CONVERGED.value
        ionic_files = list(dict.fromkeys(parameter_sources.get("NSW", []) + ["OSZICAR"]))
        ionic_evidence = "OSZICAR reached the requested NSW step count without convergence evidence."
    else:
        ionic = ConvergenceStatus.UNKNOWN.value
        ionic_files = []
        ionic_evidence = "No decisive ionic-convergence evidence was found."

    return {
        "electronic": {
            "status": electronic.value,
            "evidence_files": electronic_files,
            "evidence": (
                "OUTCAR and vasprun.xml report conflicting electronic convergence."
                if electronic_conflict else "Electronic convergence evidence was read from OUTCAR and/or vasprun.xml."
                if electronic_files else "No electronic-convergence evidence was found."
            ),
        },
        "ionic": {"status": ionic, "evidence_files": ionic_files, "evidence": ionic_evidence},
        "job_completed": {
            "status": ConvergenceStatus.CONVERGED.value if completed else ConvergenceStatus.UNKNOWN.value,
            "evidence_files": ["OUTCAR"] if outcar else [],
            "evidence": "OUTCAR reports the general timing/accounting block."
            if completed else "Normal job-completion evidence is unavailable.",
        },
    }


def inspect_convergence(
    requested: dict[str, Any],
    outcar: dict[str, Any] | None,
    oszicar: dict[str, Any] | None,
    vasprun: dict[str, Any] | None,
) -> dict[str, Any]:
    outcar = outcar or {}
    vasprun = vasprun or {}
    oszicar = oszicar or {}
    ionic_steps = len(oszicar.get("ionic_steps", []))
    completion = outcar.get("completion", {})
    completed = completion.get("general_timing_block") is True
    allow_fallback = allow_companion_convergence(outcar, completed)
    evidence: list[str] = []
    conflicts: list[str] = []

    outcar_electronic = outcar.get("electronic_converged")
    xml_electronic = vasprun.get("converged_electronic")
    electronic, electronic_conflict = convergence_from_flags(
        outcar_electronic, xml_electronic, allow_xml_fallback=allow_fallback,
    )
    if outcar_electronic is True:
        evidence.append("OUTCAR contains an EDIFF electronic-convergence event in the final step.")
    elif outcar_electronic is False:
        evidence.append("OUTCAR reports that the final electronic step reached NELM.")
    if type(xml_electronic) is bool:
        evidence.append(f"vasprun.xml reports converged_electronic={str(xml_electronic).lower()}.")
    if electronic_conflict:
        conflicts.append("electronic")

    ionic, ionic_conflict, ionic_evidence = ionic_convergence_from_evidence(
        requested, outcar, vasprun, outcar_reached_accuracy=completion.get("reached_required_accuracy"),
        allow_fallback=allow_fallback, oszicar_ionic_steps=ionic_steps,
    )
    evidence.extend(ionic_evidence)
    if ionic_conflict:
        conflicts.append("ionic")

    if completed:
        evidence.append("OUTCAR contains the general timing/accounting block in the latest run.")
    if conflicts:
        evidence.append("Convergence evidence disagrees.")
    if not allow_fallback:
        evidence.append("OUTCAR has an unfinished run or step. Companion files alone cannot establish convergence.")
    if oszicar:
        evidence.append(f"OSZICAR contains {ionic_steps} ionic-step record(s).")
    if vasprun.get("ionic_steps"):
        evidence.append(f"vasprun.xml contains {len(vasprun['ionic_steps'])} ionic-step record(s).")
    return {
        "electronic": electronic.value,
        "ionic": ionic.value,
        "completed": ConvergenceStatus.CONVERGED.value if completed else ConvergenceStatus.UNKNOWN.value,
        "evidence": evidence,
        "evidence_conflicts": conflicts,
    }
