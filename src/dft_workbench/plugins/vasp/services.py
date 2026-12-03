"""Read-only VASP P0 services: scan, inspect, convergence, series, comparison."""

from __future__ import annotations

import itertools
import json
import math
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ConvergenceStatus, Status
from ...core.provenance import source_file
from .comparison_policy import (
    ENERGY_QUANTITIES,
    FIELD_UNITS,
    POLICY_FIELDS,
    POLICY_VERSION,
    PURPOSES,
    SCAN_PROTOCOLS,
    SUPPORTED_VASP_VERSIONS,
    UNSUPPORTED_ACTIVE_FIELDS,
    _ordered_potential_type_count,
    evaluate_comparison,
    parameter_values_equal,
    regular_gamma_mesh,
)
from .parser.inputs import parse_incar, parse_kpoints, parse_potcar_metadata, parse_structure, pymatgen_version
from .parser.oszicar import _is_access_denied, parse_oszicar
from .parser.outcar import is_safe_version_token, parse_outcar
from .parser.vasprun import parse_vasprun

P0_FILES = ("OUTCAR", "OSZICAR", "vasprun.xml", "INCAR", "KPOINTS", "POSCAR", "CONTCAR")


def _finite_energy(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _outcar_potcar_fallback(
    outcar: dict[str, Any] | None,
    structure: Any,
    source_identity: dict[str, Any],
) -> dict[str, Any] | None:
    candidate = outcar.get("potcar_metadata") if isinstance(outcar, dict) else None
    if not isinstance(candidate, dict) or candidate.get("status") != "ok":
        return None
    structure_data = structure.model_dump(mode="json") if hasattr(structure, "model_dump") else structure
    species = structure_data.get("species") if isinstance(structure_data, dict) else None
    titles, enmax, vrhfin = (
        candidate.get("titel"), candidate.get("enmax"), candidate.get("vrhfin_elements")
    )
    if (
        not isinstance(species, list)
        or not species
        or not isinstance(titles, list)
        or not isinstance(enmax, list)
        or not isinstance(vrhfin, list)
        or len(titles) != len(enmax)
        or len(titles) != len(vrhfin)
        or not all(type(title) is str and title for title in titles)
        or not all(_finite_energy(value) is not None and value > 0 for value in enmax)
    ):
        return None
    ordered_groups: list[str] = []
    for symbol in species:
        if type(symbol) is not str or not symbol:
            return None
        if not ordered_groups or symbol != ordered_groups[-1]:
            ordered_groups.append(symbol)
    if not ordered_groups or len(set(ordered_groups)) != len(ordered_groups):
        return None

    blocks = list(zip(titles, enmax, vrhfin, strict=True))
    expected_count = len(ordered_groups)
    if len(blocks) == 2 * expected_count and expected_count >= 2 and blocks[:expected_count] == blocks[expected_count:]:
        blocks = blocks[:expected_count]
    if (
        len(blocks) != expected_count
        or [block[2] for block in blocks] != ordered_groups
    ):
        return None
    metadata = {"status": "ok", "titel": [block[0] for block in blocks], "enmax": [block[1] for block in blocks]}
    record = {"structure_final": structure_data, "potcar_metadata": metadata}
    if _ordered_potential_type_count(record) != expected_count:
        return None
    relative_path = source_identity.get("relative_path")
    sha256 = source_identity.get("sha256")
    if (
        source_identity.get("role") != "OUTCAR"
        or not isinstance(relative_path, str)
        or not relative_path
        or relative_path.startswith(("/", "\\"))
        or (len(relative_path) > 1 and relative_path[1] == ":")
        or any(part == ".." for part in relative_path.replace("\\", "/").split("/"))
        or not isinstance(sha256, str)
        or len(sha256) != 64
        or any(character not in "0123456789abcdef" for character in sha256)
    ):
        return None
    return {
        **metadata,
        "max_enmax": max(block[1] for block in blocks),
        "evidence_kind": "outcar_potcar_headers_weak",
        "source_role": "OUTCAR",
        "source_file": relative_path,
        "sha256": sha256,
    }


@dataclass
class ServiceResult:
    status: Status
    data: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def _handoff_flag_status(value: Any) -> str:
    if type(value) is bool:
        return ConvergenceStatus.CONVERGED.value if value else ConvergenceStatus.NOT_CONVERGED.value
    return ConvergenceStatus.UNKNOWN.value


def _evaluate_handoff_convergence(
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
    if type(outcar_electronic) is bool and type(xml_electronic) is bool and outcar_electronic != xml_electronic:
        electronic = ConvergenceStatus.UNKNOWN.value
    elif type(outcar_electronic) is bool:
        electronic = _handoff_flag_status(outcar_electronic)
    else:
        electronic = _handoff_flag_status(xml_electronic)
    electronic_files = []
    if type(outcar_electronic) is bool:
        electronic_files.append("OUTCAR")
    if type(xml_electronic) is bool:
        electronic_files.append("vasprun.xml")

    nsw = parameters.get("NSW")
    ibrion = parameters.get("IBRION")
    if type(nsw) is int and nsw == 0 or type(ibrion) is int and ibrion == -1:
        ionic = ConvergenceStatus.NOT_APPLICABLE.value
        ionic_files = list(dict.fromkeys(parameter_sources.get("NSW", []) + parameter_sources.get("IBRION", [])))
        ionic_evidence = "No ionic relaxation was requested by the reported stage settings."
    elif outcar.get("ionic_reached_accuracy") is True:
        ionic = ConvergenceStatus.CONVERGED.value
        ionic_files = ["OUTCAR"]
        ionic_evidence = "OUTCAR reports reached required accuracy."
    elif type(vasprun.get("converged_ionic")) is bool:
        ionic = _handoff_flag_status(vasprun["converged_ionic"])
        ionic_files = ["vasprun.xml"]
        ionic_evidence = "vasprun.xml reports ionic convergence."
    elif type(nsw) is int and nsw > 0 and oszicar_ionic_steps >= nsw:
        ionic = ConvergenceStatus.NOT_CONVERGED.value
        ionic_files = list(dict.fromkeys(parameter_sources.get("NSW", []) + ["OSZICAR"]))
        ionic_evidence = "OSZICAR reached the requested NSW step count without convergence evidence."
    else:
        ionic = ConvergenceStatus.UNKNOWN.value
        ionic_files = []
        ionic_evidence = "No decisive ionic-convergence evidence was found."

    completed = (
        ConvergenceStatus.CONVERGED.value
        if outcar.get("completed") is True
        else ConvergenceStatus.UNKNOWN.value
    )
    return {
        "electronic": {
            "status": electronic,
            "evidence_files": electronic_files,
            "evidence": "Electronic convergence evidence was read from OUTCAR and/or vasprun.xml."
            if electronic_files else "No electronic-convergence evidence was found.",
        },
        "ionic": {"status": ionic, "evidence_files": ionic_files, "evidence": ionic_evidence},
        "job_completed": {
            "status": completed,
            "evidence_files": ["OUTCAR"] if outcar else [],
            "evidence": "OUTCAR reports the general timing/accounting block."
            if completed == ConvergenceStatus.CONVERGED.value else "Normal job-completion evidence is unavailable.",
        },
    }


def _try_parse(path: Path | None, parser: Callable[[Path], Any], label: str, warnings: list[str]) -> Any:
    if path is None:
        return None
    try:
        return parser(path)
    except WorkbenchError:
        raise
    except Exception:
        warnings.append(f"{label} could not be parsed; the raw file was not modified.")
        return None


def _try_parse_series_oszicar(path: Path | None, warnings: list[str]) -> dict[str, Any] | None:
    parsed = _try_parse(path, parse_oszicar, "OSZICAR", warnings)
    if isinstance(parsed, dict) and parsed.get("failure_kind") == "access_denied":
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read OSZICAR.") from None
    return parsed


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _cell_volume(lattice: list[list[float]] | None) -> float | None:
    if not lattice or len(lattice) != 3:
        return None
    a, b, c = lattice
    cross = [
        b[1] * c[2] - b[2] * c[1],
        b[2] * c[0] - b[0] * c[2],
        b[0] * c[1] - b[1] * c[0],
    ]
    return abs(sum(a[index] * cross[index] for index in range(3)))


def _kpoints_signature(item: dict[str, Any]) -> tuple[Any, str, str]:
    kpoints = item.get("kpoints") or {}
    return (
        kpoints.get("style"),
        json.dumps(kpoints.get("kpts"), sort_keys=True),
        json.dumps(kpoints.get("kpts_shift"), sort_keys=True),
    )


def _volumes_differ(values: list[float | None]) -> bool:
    if any(value is None for value in values):
        return len(set(values)) > 1
    return any(
        not math.isclose(value, values[0], rel_tol=1e-6, abs_tol=1e-6)  # type: ignore[arg-type]
        for value in values[1:]
    )


class VaspService:
    def __init__(self, context: PluginContext) -> None:
        self.context = context

    def _workspace_root(self, workspace_id: str) -> Path:
        return self.context.workspaces.get(workspace_id).root

    def _calculation_file(
        self,
        workspace_id: str,
        root: Path,
        base: Path,
        name: str,
        *,
        report_metadata_errors: bool = False,
    ) -> Path | None:
        """Resolve one optional calculation file through the path guard.

        This rejects file symlinks/junctions, paths escaping the workspace, and
        files above ``security.max_file_size_mb`` before any parser opens them.
        The strict metadata probe distinguishes absence/access denial; the required
        resolution still runs with ``must_exist=True`` to enforce the configured size.
        """
        path = base / name
        if report_metadata_errors:
            try:
                info = path.stat()
            except (FileNotFoundError, NotADirectoryError):
                return None
            except OSError as exc:
                if _is_access_denied(exc):
                    raise WorkbenchError(ErrorCode.FILE_UNREADABLE, f"Could not inspect {name}.") from None
                raise
            if not stat.S_ISREG(info.st_mode):
                return None
            try:
                return self.context.workspaces.resolve(
                    workspace_id,
                    path.relative_to(root).as_posix(),
                    must_exist=True,
                    must_be_file=True,
                )
            except WorkbenchError as exc:
                if exc.code == ErrorCode.FILE_UNREADABLE:
                    try:
                        path.stat()
                    except (FileNotFoundError, NotADirectoryError):
                        return None
                    except OSError as stat_error:
                        if _is_access_denied(stat_error):
                            raise WorkbenchError(
                                ErrorCode.FILE_UNREADABLE, f"Could not inspect {name}."
                            ) from None
                        raise
                raise
            except OSError as exc:
                if _is_access_denied(exc):
                    raise WorkbenchError(ErrorCode.FILE_UNREADABLE, f"Could not inspect {name}.") from None
                raise
        if not path.is_file():
            return None
        return self.context.workspaces.resolve(
            workspace_id,
            path.relative_to(root).as_posix(),
            must_exist=True,
            must_be_file=True,
        )

    def inspect(self, workspace_id: str, calculation_path: str = ".") -> ServiceResult:
        root = self._workspace_root(workspace_id)
        base = self.context.workspaces.resolve(
            workspace_id,
            calculation_path,
            must_exist=True,
            must_be_dir=True,
            allow_root=True,
        )
        files = {name: self._calculation_file(workspace_id, root, base, name) for name in P0_FILES}
        present = {name: path is not None for name, path in files.items()}
        if not any(present.values()):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "No recognized P0 VASP files were found.")
        warnings: list[str] = []
        missing = [name for name, exists in present.items() if not exists]
        if missing:
            warnings.append("Missing P0 files: " + ", ".join(missing) + ".")

        incar = _try_parse(files["INCAR"], parse_incar, "INCAR", warnings)
        kpoints = _try_parse(files["KPOINTS"], parse_kpoints, "KPOINTS", warnings)
        outcar = _try_parse(files["OUTCAR"], parse_outcar, "OUTCAR", warnings)
        oszicar = _try_parse(files["OSZICAR"], parse_oszicar, "OSZICAR", warnings)
        vasprun = _try_parse(files["vasprun.xml"], parse_vasprun, "vasprun.xml", warnings)

        initial_structure = _try_parse(files["POSCAR"], parse_structure, "POSCAR", warnings)
        final_structure = _try_parse(files["CONTCAR"], parse_structure, "CONTCAR", warnings)
        if initial_structure is None and vasprun and vasprun.get("structures"):
            initial_structure = vasprun["structures"][0]
        if final_structure is None and vasprun and vasprun.get("structures"):
            final_structure = vasprun["structures"][-1]

        energies: dict[str, float | None] = {
            "free_energy_TOTEN_eV": _finite_energy(outcar.get("free_energy_TOTEN_eV")) if outcar else None,
            "energy_without_entropy_eV": _finite_energy(outcar.get("energy_without_entropy_eV")) if outcar else None,
            "energy_sigma_to_zero_eV": _finite_energy(outcar.get("energy_sigma_to_zero_eV")) if outcar else None,
        }
        energy_source_names = {key: "OUTCAR" if value is not None else None for key, value in energies.items()}
        if oszicar and oszicar.get("ionic_steps"):
            last = oszicar["ionic_steps"][-1]
            oszicar_free = _finite_energy(last.get("free_energy_TOTEN_eV"))
            oszicar_sigma = _finite_energy(last.get("energy_sigma_to_zero_eV"))
            if energies["free_energy_TOTEN_eV"] is None and oszicar_free is not None:
                energies["free_energy_TOTEN_eV"] = oszicar_free
                energy_source_names["free_energy_TOTEN_eV"] = "OSZICAR"
            if energies["energy_sigma_to_zero_eV"] is None and oszicar_sigma is not None:
                energies["energy_sigma_to_zero_eV"] = oszicar_sigma
                energy_source_names["energy_sigma_to_zero_eV"] = "OSZICAR"
        if vasprun and _finite_energy(vasprun.get("final_energy_eV")) is not None:
            energies["vasprun_final_energy_eV"] = _finite_energy(vasprun["final_energy_eV"])
        if vasprun and vasprun.get("ionic_steps"):
            last = vasprun["ionic_steps"][-1]
            xml_free = _finite_energy(last.get("free_energy_TOTEN_eV"))
            xml_without = _finite_energy(last.get("energy_without_entropy_eV"))
            xml_sigma = _finite_energy(last.get("energy_sigma_to_zero_eV"))
            if energies["free_energy_TOTEN_eV"] is None and xml_free is not None:
                energies["free_energy_TOTEN_eV"] = xml_free
                energy_source_names["free_energy_TOTEN_eV"] = "vasprun.xml"
            if energies["energy_without_entropy_eV"] is None and xml_without is not None:
                energies["energy_without_entropy_eV"] = xml_without
                energy_source_names["energy_without_entropy_eV"] = "vasprun.xml"
            if energies["energy_sigma_to_zero_eV"] is None and xml_sigma is not None:
                energies["energy_sigma_to_zero_eV"] = xml_sigma
                energy_source_names["energy_sigma_to_zero_eV"] = "vasprun.xml"

        if outcar and outcar.get("warnings"):
            warnings.extend(outcar["warnings"])
        if oszicar and oszicar.get("warnings"):
            warnings.extend(oszicar["warnings"])
        if vasprun and vasprun.get("warnings"):
            warnings.extend(vasprun["warnings"])

        incar_parameters: dict[str, Any] = incar if isinstance(incar, dict) else {}
        xml_parameters: dict[str, Any] = (
            vasprun.get("parameters", {})
            if isinstance(vasprun, dict) and isinstance(vasprun.get("parameters"), dict)
            else {}
        )
        parameters: dict[str, Any] = incar_parameters
        parameters_source = "INCAR" if parameters else None
        if not parameters and xml_parameters:
            parameters = xml_parameters
            parameters_source = "vasprun.xml"
        nsw = None
        raw_nsw = parameters.get("NSW")
        if isinstance(raw_nsw, int):
            nsw = raw_nsw
        ibrion = None
        raw_ibrion = parameters.get("IBRION")
        if isinstance(raw_ibrion, (int, float)):
            ibrion = int(raw_ibrion)
        ionic_steps = len(oszicar.get("ionic_steps", [])) if oszicar else 0
        electronic = ConvergenceStatus.UNKNOWN
        if outcar and outcar.get("electronic_converged") is not None:
            electronic = (
                ConvergenceStatus.CONVERGED if outcar["electronic_converged"] else ConvergenceStatus.NOT_CONVERGED
            )
        elif vasprun and vasprun.get("converged_electronic") is not None:
            electronic = (
                ConvergenceStatus.CONVERGED if vasprun["converged_electronic"] else ConvergenceStatus.NOT_CONVERGED
            )
        ionic = ConvergenceStatus.UNKNOWN
        if nsw == 0:
            ionic = ConvergenceStatus.NOT_APPLICABLE
        elif ibrion == -1:
            # IBRION=-1 means "no update of ions". NSW may still be >0 and VASP
            # can print repeated static cycles, but there is no ionic relaxation
            # criterion to satisfy, so ionic convergence is not applicable.
            ionic = ConvergenceStatus.NOT_APPLICABLE
        elif outcar and outcar.get("completion", {}).get("reached_required_accuracy"):
            ionic = ConvergenceStatus.CONVERGED
        elif vasprun and vasprun.get("converged_ionic") is not None:
            ionic = ConvergenceStatus.CONVERGED if vasprun["converged_ionic"] else ConvergenceStatus.NOT_CONVERGED
        elif nsw is not None and ionic_steps >= nsw:
            ionic = ConvergenceStatus.NOT_CONVERGED
        completed = ConvergenceStatus.UNKNOWN
        if outcar and outcar.get("completion", {}).get("general_timing_block"):
            completed = ConvergenceStatus.CONVERGED
        evidence: list[str] = []
        if nsw == 0:
            evidence.append("INCAR NSW=0: no ionic relaxation was requested.")
        if ibrion == -1:
            evidence.append(
                "INCAR IBRION=-1: VASP does not update ions; ionic convergence is not applicable."
            )
        if outcar:
            if outcar.get("completion", {}).get("reached_required_accuracy"):
                evidence.append("OUTCAR contains 'reached required accuracy'.")
            if outcar.get("completion", {}).get("general_timing_block"):
                evidence.append(
                    "OUTCAR contains the general timing/accounting block; this is normal job completion, "
                    "not scientific convergence."
                )
            if outcar.get("electronic_converged"):
                evidence.append("OUTCAR contains an EDIFF electronic-convergence event.")
        if vasprun:
            if vasprun.get("converged_electronic") is not None:
                evidence.append(
                    "vasprun.xml reports converged_electronic="
                    f"{str(vasprun['converged_electronic']).lower()}."
                )
            if vasprun.get("converged_ionic") is not None:
                if ionic == ConvergenceStatus.NOT_APPLICABLE:
                    evidence.append(
                        "vasprun.xml converged_ionic="
                        f"{str(vasprun['converged_ionic']).lower()} is not used because ionic update was not requested."
                    )
                else:
                    evidence.append(f"vasprun.xml reports converged_ionic={str(vasprun['converged_ionic']).lower()}.")
        if oszicar:
            evidence.append(f"OSZICAR contains {ionic_steps} ionic-step record(s).")
        if vasprun and vasprun.get("ionic_steps"):
            evidence.append(f"vasprun.xml contains {len(vasprun['ionic_steps'])} ionic-step record(s).")

        files_payload = {
            name: {
                "present": exists,
                "size_bytes": files[name].stat().st_size if exists and files[name] is not None else None,
            }
            for name, exists in present.items()
        }
        sources = []
        source_identities: dict[str, dict[str, Any]] = {}
        for name in P0_FILES:
            path = files[name]
            if path is not None:
                try:
                    source = source_file(root, path, name)
                    sources.append(source)
                    source_identities[name] = source.model_dump(mode="json")
                except (OSError, WorkbenchError):
                    warnings.append(f"Could not hash source file {name}.")
        parsed_versions = outcar.get("vasp_versions", []) if isinstance(outcar, dict) else []
        if not parsed_versions and isinstance(outcar, dict) and is_safe_version_token(outcar.get("vasp_version")):
            parsed_versions = [outcar["vasp_version"]]
        parsed_versions = sorted({value for value in parsed_versions if is_safe_version_token(value)})
        marker_count = outcar.get("vasp_version_marker_count") if isinstance(outcar, dict) else None
        if type(marker_count) is not int or marker_count < 0:
            marker_count = len(parsed_versions)
        unrecognized_count = outcar.get("vasp_version_unrecognized_count") if isinstance(outcar, dict) else None
        if type(unrecognized_count) is not int or unrecognized_count < 0 or unrecognized_count > marker_count:
            unrecognized_count = 0
        outcar_identity = source_identities.get("OUTCAR", {})
        version_observations = [
            {
                "version": value,
                "source_file": outcar_identity.get("relative_path"),
                "role": "OUTCAR",
                "sha256": outcar_identity.get("sha256"),
            }
            for value in parsed_versions
        ] if outcar_identity.get("sha256") else []
        if unrecognized_count or (marker_count and not parsed_versions):
            version_status = "unrecognized"
        elif len(parsed_versions) > 1:
            version_status = "conflicting"
        elif not parsed_versions:
            version_status = "missing"
        elif not version_observations:
            version_status = "identity_unavailable"
        elif parsed_versions[0] in SUPPORTED_VASP_VERSIONS:
            version_status = "observed_supported"
        else:
            version_status = "unsupported"
        version_evidence = {
            "status": version_status,
            "reported_versions": parsed_versions,
            "marker_count": marker_count,
            "unrecognized_marker_count": unrecognized_count,
            "observations": version_observations,
        }
        potcar_missing = False
        try:
            potcar_path = self._calculation_file(workspace_id, root, base, "POTCAR")
        except WorkbenchError as exc:
            warnings.append(f"POTCAR metadata skipped ({exc.code}).")
            potcar_path = None
        if potcar_path is None:
            try:
                (base / "POTCAR").lstat()
            except (FileNotFoundError, NotADirectoryError):
                potcar_missing = True
            except OSError:
                pass
        if potcar_path is not None:
            try:
                sources.append(source_file(root, potcar_path, "POTCAR_METADATA"))
            except (OSError, WorkbenchError):
                warnings.append("Could not hash POTCAR.")

        known_evidence_keys = set(POLICY_FIELDS) | set(UNSUPPORTED_ACTIVE_FIELDS)
        evidence_keys = sorted(known_evidence_keys | set(incar_parameters) | set(xml_parameters))
        unit_by_field = FIELD_UNITS

        def parameter_source_entry(field_name: str, source_name: str, values: dict[str, Any], evidence_kind: str) -> dict[str, Any]:
            identity = source_identities.get(source_name, {})
            present = field_name in values
            available = present and values[field_name] is not None
            source_parse = incar if source_name == "INCAR" else vasprun
            parsed = isinstance(source_parse, dict) and (
                source_name != "vasprun.xml" or source_parse.get("status") == "ok"
            )
            return {
                "present": present,
                "available": available,
                "value": values.get(field_name) if available else None,
                "source_file": identity.get("relative_path"),
                "role": source_name,
                "sha256": identity.get("sha256"),
                "evidence_kind": evidence_kind,
                "unit": unit_by_field.get(field_name),
                "read_status": "parsed" if parsed else (
                    "missing" if files[source_name] is None else "unavailable"
                ),
            }

        parameter_evidence: dict[str, Any] = {}
        for key in evidence_keys:
            incar_side = parameter_source_entry(key, "INCAR", incar_parameters, "input_request")
            xml_side = parameter_source_entry(key, "vasprun.xml", xml_parameters, "xml_reported_parameter")
            if incar_side["available"] and xml_side["available"]:
                agreement = "agree" if parameter_values_equal(key, incar_side["value"], xml_side["value"]) else "conflict"
            elif incar_side["available"] or xml_side["available"]:
                agreement = "single_source"
            else:
                agreement = "unknown"
            selected = xml_side if xml_side["available"] else incar_side
            parameter_evidence[key] = {
                "unit": unit_by_field.get(key),
                "applicability": (
                    "conditional" if key in {"AEXX", "HFSCREEN", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "SAXIS"}
                    else "policy_field" if key in POLICY_FIELDS
                    else "policy_not_evaluated"
                ),
                "incar_request": incar_side,
                "xml_reported": xml_side,
                "comparison_value": {
                    "available": selected["available"],
                    "value": selected["value"],
                    "selected_source": selected["role"] if selected["available"] else None,
                },
                "source_agreement": agreement,
                "policy_version": POLICY_VERSION,
            }

        parser_by_source = {"OUTCAR": outcar, "OSZICAR": oszicar, "vasprun.xml": vasprun}
        outcar_final_section = (
            outcar.get("final_energy_output_section_index") if isinstance(outcar, dict) else None
        )

        def records_for_energy(source_name: str, quantity: str) -> tuple[list[dict[str, Any]], int | None]:
            parsed = parser_by_source.get(source_name)
            if not isinstance(parsed, dict):
                return [], None
            if source_name == "OUTCAR":
                records = (parsed.get("energy_records") or {}).get(quantity, [])
                if not records and parsed.get(quantity) is not None:
                    records = [{"value_eV": parsed.get(quantity)}]
                return records if isinstance(records, list) else [], len(records) if isinstance(records, list) else None
            if source_name == "OSZICAR":
                records = (parsed.get("energy_records") or {}).get(quantity, [])
                return records if isinstance(records, list) else [], len(records) if isinstance(records, list) else None
            steps = parsed.get("ionic_steps")
            if not isinstance(steps, list):
                return [], None
            records = [
                {
                    "ionic_step": step.get("ionic_step", index + 1),
                    "value_eV": step.get(quantity),
                }
                for index, step in enumerate(steps)
                if isinstance(step, dict)
            ]
            return records, len(steps)

        def physical_step_sequence(
            source_name: str,
            parsed: dict[str, Any] | None,
            raw_records: list[dict[str, Any]],
        ) -> tuple[int | None, bool]:
            if not isinstance(parsed, dict):
                return None, False
            if source_name == "OUTCAR":
                count = parsed.get("energy_summary_block_count")
                step_records = [record for record in raw_records if type(record.get("ionic_step")) is int]
                steps = [record.get("ionic_step") for record in step_records]
                complete = (
                    type(count) is int
                    and count > 0
                    and all(record.get("ionic_step_sequence_complete") is True for record in raw_records)
                    and len(step_records) == count
                    and steps == list(range(1, count + 1))
                    and all(_finite_energy(record.get("value_eV")) is not None for record in step_records)
                )
            elif source_name == "OSZICAR":
                count = len(raw_records)
                steps = [record.get("ionic_step") for record in raw_records]
                complete = (
                    count > 0
                    and steps == list(range(1, count + 1))
                    and all(_finite_energy(record.get("value_eV")) is not None for record in raw_records)
                )
            else:
                source_steps = parsed.get("ionic_steps")
                if not isinstance(source_steps, list):
                    return None, False
                count = len(source_steps)
                steps = [record.get("ionic_step") for record in raw_records]
                complete = (
                    count > 0
                    and len(raw_records) == count
                    and steps == list(range(1, count + 1))
                    and all(_finite_energy(record.get("value_eV")) is not None for record in raw_records)
                )
            return (count if type(count) is int and count > 0 else None), complete

        energy_evidence: dict[str, Any] = {}
        for quantity in ENERGY_QUANTITIES:
            selected_name = energy_source_names.get(quantity)
            selected_identity = source_identities.get(selected_name, {}) if selected_name else {}
            observations: list[dict[str, Any]] = []
            availability: list[dict[str, Any]] = []
            records_by_source: dict[str, list[dict[str, Any]]] = {}
            step_counts_by_source: dict[str, int | None] = {}
            step_sequence_complete_by_source: dict[str, bool] = {}
            invalid_final_record_seen = False
            for source_name in ("OUTCAR", "OSZICAR", "vasprun.xml"):
                parsed = parser_by_source.get(source_name)
                raw_records, record_count = records_for_energy(source_name, quantity)
                records_by_source[source_name] = raw_records
                step_count, step_sequence_complete = physical_step_sequence(source_name, parsed, raw_records)
                step_counts_by_source[source_name] = step_count
                step_sequence_complete_by_source[source_name] = step_sequence_complete
                finite_count = 0
                nonfinite_count = 0
                invalid_final_record = (
                    bool(raw_records)
                    and (
                        not isinstance(raw_records[-1], dict)
                        or _finite_energy(raw_records[-1].get("value_eV")) is None
                    )
                )
                invalid_final_record_seen = invalid_final_record_seen or invalid_final_record
                identity = source_identities.get(source_name, {})
                for ordinal, raw_record in enumerate(raw_records, start=1):
                    if not isinstance(raw_record, dict):
                        continue
                    value = _finite_energy(raw_record.get("value_eV"))
                    if value is None:
                        nonfinite_count += 1
                        continue
                    finite_count += 1
                    raw_step = raw_record.get("ionic_step")
                    step_index = raw_step if type(raw_step) is int and raw_step > 0 else None
                    is_final_record = ordinal == record_count if type(record_count) is int else None
                    if source_name == "OUTCAR" and type(outcar_final_section) is int and is_final_record is not None:
                        is_final_record = (
                            is_final_record and raw_record.get("output_section_index") == outcar_final_section
                        )
                    observations.append(
                        {
                            "quantity": quantity,
                            "value_eV": value,
                            "source_file": identity.get("relative_path"),
                            "role": source_name,
                            "sha256": identity.get("sha256"),
                            "evidence_kind": "reported_energy",
                            "record_ordinal": ordinal,
                            "record_count": record_count,
                            "ionic_step_index": step_index,
                            "ionic_step_count": step_count,
                            "ionic_step_sequence_complete": step_sequence_complete,
                            "is_final_record": is_final_record,
                        }
                    )
                if files[source_name] is None:
                    state = "missing"
                elif parsed is None:
                    state = "unavailable"
                elif isinstance(parsed, dict) and parsed.get("status") == "unreadable":
                    state = "unreadable"
                elif invalid_final_record and finite_count:
                    state = "invalid_final_record"
                elif finite_count:
                    state = "available"
                elif nonfinite_count:
                    state = "nonfinite_only"
                else:
                    state = "parsed_no_value"
                availability.append(
                    {
                        "role": source_name,
                        "source_file": identity.get("relative_path"),
                        "sha256": identity.get("sha256"),
                        "status": state,
                    }
                )

            final_observations = [item for item in observations if item.get("is_final_record") is True]
            selected_value = _finite_energy(energies.get(quantity))
            selection_matches_final: bool | None = None
            if selected_name is not None and selected_value is not None:
                # A finite value is usable only when its legacy-selected source record is the observed final record.
                selected_final_observations = [
                    item for item in final_observations if item.get("role") == selected_name
                ]
                selection_matches_final = len(selected_final_observations) == 1
                if selection_matches_final:
                    final_observation = selected_final_observations[0]
                    selection_matches_final = (
                        final_observation.get("record_ordinal") == final_observation.get("record_count")
                        and math.isclose(final_observation["value_eV"], selected_value, rel_tol=0, abs_tol=1e-12)
                    )
                    if selected_name in {"OUTCAR", "OSZICAR"}:
                        selected_records = [
                            (ordinal, record)
                            for ordinal, record in enumerate(records_by_source.get(selected_name, []), start=1)
                            if isinstance(record, dict) and record.get("legacy_selected") is True
                        ]
                        selection_matches_final = selection_matches_final and len(selected_records) == 1
                        if selection_matches_final:
                            ordinal, selected_record = selected_records[0]
                            selected_record_value = _finite_energy(selected_record.get("value_eV"))
                            selection_matches_final = (
                                ordinal == final_observation.get("record_ordinal")
                                and selected_record_value is not None
                                and math.isclose(selected_record_value, selected_value, rel_tol=0, abs_tol=1e-12)
                            )
                        if selection_matches_final and selected_name == "OUTCAR" and type(outcar_final_section) is int:
                            selection_matches_final = selected_record.get("output_section_index") == outcar_final_section
            comparisons: list[dict[str, Any]] = []
            for left, right in itertools.combinations(final_observations, 2):
                if left["role"] == right["role"]:
                    continue
                left_step = left.get("ionic_step_index")
                right_step = right.get("ionic_step_index")
                left_record_count = left.get("record_count")
                right_record_count = right.get("record_count")
                left_step_count = step_counts_by_source.get(left["role"])
                right_step_count = step_counts_by_source.get(right["role"])
                left_sequence_complete = step_sequence_complete_by_source.get(left["role"]) is True
                right_sequence_complete = step_sequence_complete_by_source.get(right["role"]) is True
                has_identity = bool(
                    left.get("sha256")
                    and right.get("sha256")
                    and left.get("source_file")
                    and right.get("source_file")
                )
                aligned = (
                    has_identity
                    and type(left_step) is int
                    and type(right_step) is int
                    and left_step > 0
                    and type(left_step_count) is int
                    and left_step_count > 0
                    and type(right_step_count) is int
                    and right_step_count > 0
                    and left_sequence_complete
                    and right_sequence_complete
                    and left_step == right_step
                    and left_step_count == right_step_count
                    and left_step == left_step_count
                    and right_step == right_step_count
                )
                if (
                    not has_identity
                    or left_step is None
                    or right_step is None
                    or type(left_step_count) is not int
                    or type(right_step_count) is not int
                    or left_record_count is None
                    or right_record_count is None
                    or not left_sequence_complete
                    or not right_sequence_complete
                ):
                    relation = "unresolved"
                    delta = None
                elif left_step != right_step or left_step_count != right_step_count:
                    relation = "different_final_step"
                    delta = None
                elif not aligned:
                    relation = "unresolved"
                    delta = None
                else:
                    delta = abs(left["value_eV"] - right["value_eV"])
                    relation = "aligned_agree" if delta <= 1e-5 else "contradictory"
                comparisons.append(
                    {
                        "left_source": left["role"],
                        "right_source": right["role"],
                        "left_step_index": left_step,
                        "right_step_index": right_step,
                        "left_record_count": left_record_count,
                        "right_record_count": right_record_count,
                        "left_ionic_step_count": left_step_count,
                        "right_ionic_step_count": right_step_count,
                        "relation": relation,
                        "delta_eV": delta,
                    }
                )
            relations = {item["relation"] for item in comparisons}
            source_roles = {item["role"] for item in observations}
            has_invalid_final_record = invalid_final_record_seen
            if "contradictory" in relations:
                alignment_status = "contradictory"
                alignment_reason = "aligned_sources_disagree"
            elif has_invalid_final_record:
                alignment_status = "unresolved"
                alignment_reason = "source_final_record_invalid"
            elif selection_matches_final is False:
                alignment_status = "unresolved"
                alignment_reason = "selected_source_final_record_mismatch"
            elif not observations:
                alignment_status = "missing"
                alignment_reason = "no_finite_observation"
            elif len(source_roles) == 1:
                alignment_status = "single_source"
                alignment_reason = None
            elif "different_final_step" in relations:
                alignment_status = "different_final_step"
                alignment_reason = "final_records_do_not_align"
            elif "unresolved" in relations or not comparisons:
                alignment_status = "unresolved"
                alignment_reason = "final_record_alignment_unproven"
            else:
                alignment_status = "aligned_agree"
                alignment_reason = None

            energy_evidence[quantity] = {
                "value": energies.get(quantity),
                "unit": "eV",
                "selected_source": selected_name,
                "source_file": selected_identity.get("relative_path"),
                "role": selected_name,
                "sha256": selected_identity.get("sha256"),
                "evidence_kind": "reported_energy",
                "source_availability": availability,
                "observations": observations,
                "alignment": {
                    "status": alignment_status,
                    "reason": alignment_reason,
                    "selected_record_matches_final": selection_matches_final,
                    "tolerance_eV": 1e-5,
                    "relative_tolerance": 0,
                    "comparisons": comparisons,
                },
                "policy_version": POLICY_VERSION,
            }
        if _finite_energy((energies or {}).get("vasprun_final_energy_eV")) is not None:
            xml_identity = source_identities.get("vasprun.xml", {})
            xml_steps = vasprun.get("ionic_steps", []) if isinstance(vasprun, dict) else []
            final_step = len(xml_steps) if xml_steps else None
            energy_evidence["vasprun_final_energy_eV"] = {
                "value": energies["vasprun_final_energy_eV"],
                "unit": "eV",
                "selected_source": "vasprun.xml",
                "source_file": xml_identity.get("relative_path"),
                "role": "vasprun.xml",
                "sha256": xml_identity.get("sha256"),
                "evidence_kind": "pymatgen_final_energy_separate_definition",
                "observations": [
                    {
                        "quantity": "vasprun_final_energy_eV",
                        "value_eV": energies["vasprun_final_energy_eV"],
                        "source_file": xml_identity.get("relative_path"),
                        "role": "vasprun.xml",
                        "sha256": xml_identity.get("sha256"),
                        "evidence_kind": "pymatgen_final_energy_separate_definition",
                        "record_ordinal": final_step,
                        "record_count": len(xml_steps) if xml_steps else None,
                        "ionic_step_index": final_step,
                        "is_final_record": True if final_step is not None else None,
                    }
                ],
                "alignment": {
                    "status": "separate_definition_not_compared",
                    "reason": "pymatgen_final_energy_is_not_one_of_the_three_selected_definitions",
                    "comparisons": [],
                },
                "policy_version": POLICY_VERSION,
            }

        potcar_metadata = parse_potcar_metadata(potcar_path) if potcar_path is not None else None
        if potcar_metadata is None and potcar_missing:
            potcar_metadata = _outcar_potcar_fallback(outcar, final_structure, outcar_identity)

        data = {
            "schema_version": "1.0",
            "workspace_id": workspace_id,
            "calculation_path": base.relative_to(root).as_posix() or ".",
            "files": files_payload,
            "structure_initial": initial_structure.model_dump(mode="json")
            if hasattr(initial_structure, "model_dump")
            else initial_structure,
            "structure_final": final_structure.model_dump(mode="json")
            if hasattr(final_structure, "model_dump")
            else final_structure,
            "parameters": parameters,
            "parameters_source": parameters_source,
            "parameter_evidence": parameter_evidence,
            "version_evidence": version_evidence,
            "kpoints": kpoints,
            "potcar_metadata": potcar_metadata,
            "energies": energies,
            "energy_evidence": energy_evidence,
            "force_summary": outcar.get("force_summary") if outcar else None,
            "stress": {
                "kbar": outcar.get("stress_kbar") if outcar else None,
                "GPa": outcar.get("stress_GPa") if outcar else None,
            }
            if outcar
            else None,
            "magnetization": outcar.get("magnetization") if outcar else None,
            "convergence": {
                "electronic": electronic.value,
                "ionic": ionic.value,
                "completed": completed.value,
                "evidence": evidence,
                "warnings": _dedupe(warnings),
            },
            "completion": outcar.get("completion") if outcar else None,
            "parser": {"name": "pymatgen+regex", "version": pymatgen_version()},
            "source_files": [item.model_dump(mode="json") for item in sources],
            "warnings": _dedupe(warnings),
        }
        return ServiceResult(
            status=Status.PARTIAL if warnings else Status.OK,
            data=data,
            warnings=_dedupe(warnings),
        )

    def scan(self, workspace_id: str, relative_path: str = ".", max_depth: int | None = None) -> ServiceResult:
        root = self._workspace_root(workspace_id)
        base = self.context.workspaces.resolve(
            workspace_id,
            relative_path,
            must_exist=True,
            must_be_dir=True,
            allow_root=True,
        )
        depth_limit = self.context.config.security.max_workspace_depth if max_depth is None else max_depth
        max_results = self.context.config.security.max_scan_results
        stack: list[tuple[Path, int]] = [(base, 0)]
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        truncated = False
        while stack and len(records) < max_results:
            directory, depth = stack.pop()
            try:
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name.casefold())
            except OSError:
                warnings.append(f"Could not scan {directory.relative_to(root).as_posix() or '.'}.")
                continue
            present_entries = [
                entry for entry in entries if entry.is_file(follow_symlinks=False) and entry.name in P0_FILES
            ]
            present = [entry.name for entry in present_entries]
            if present:
                file_sizes: dict[str, int | None] = {}
                for entry in present_entries:
                    try:
                        file_sizes[entry.name] = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        file_sizes[entry.name] = None
                records.append(
                    {
                        "calculation_path": directory.relative_to(root).as_posix() or ".",
                        "files_present": present,
                        "files_missing": [name for name in P0_FILES if name not in present],
                        "file_sizes_bytes": file_sizes,
                        "p0_complete": all(name in present for name in P0_FILES),
                    }
                )
            if depth < depth_limit:
                for entry in entries:
                    if (
                        entry.is_dir(follow_symlinks=False)
                        and not entry.is_symlink()
                        and not getattr(entry, "is_junction", lambda: False)()
                    ):
                        stack.append((directory / entry.name, depth + 1))
            if len(records) >= max_results:
                truncated = True
        if not records:
            warnings.append("No VASP P0 files were found in the requested directory.")
        records.sort(key=lambda item: item["calculation_path"])
        return ServiceResult(
            status=Status.OK if records else Status.UNKNOWN,
            data={
                "workspace_id": workspace_id,
                "relative_path": base.relative_to(root).as_posix() or ".",
                "calculations": records,
                "count": len(records),
                "truncated": truncated,
                "max_depth": depth_limit,
            },
            warnings=_dedupe(warnings),
        )

    def check_convergence(self, workspace_id: str, calculation_path: str = ".") -> ServiceResult:
        inspected = self.inspect(workspace_id, calculation_path)
        data = inspected.data
        return ServiceResult(
            status=inspected.status,
            data={
                "workspace_id": workspace_id,
                "calculation_path": data["calculation_path"],
                "convergence": data["convergence"],
                "completion": data["completion"],
                "files": data["files"],
            },
            warnings=inspected.warnings,
        )

    def extract_series(self, workspace_id: str, calculation_path: str, series_name: str) -> ServiceResult:
        root = self._workspace_root(workspace_id)
        base = self.context.workspaces.resolve(
            workspace_id,
            calculation_path,
            must_exist=True,
            must_be_dir=True,
            allow_root=True,
        )
        warnings: list[str] = []
        used_files: list[tuple[str, Path]] = []
        if series_name == "ionic_energy":
            oszicar_path = self._calculation_file(
                workspace_id, root, base, "OSZICAR", report_metadata_errors=True
            )
            oszicar = _try_parse_series_oszicar(oszicar_path, warnings)
            steps = oszicar.get("ionic_steps", []) if oszicar else []
            if steps:
                values = [item["free_energy_TOTEN_eV"] for item in steps]
                series = {
                    "name": "ionic_energy",
                    "x_name": "ionic_step",
                    "x_unit": "1",
                    "y_name": "free_energy_TOTEN_eV",
                    "y_unit": "eV",
                    "x": [item["ionic_step"] for item in steps],
                    "y": values,
                    "source_type": "read",
                }
                if oszicar_path is not None:
                    used_files.append(("OSZICAR", oszicar_path))
            else:
                outcar_path = self._calculation_file(workspace_id, root, base, "OUTCAR")
                outcar = _try_parse(outcar_path, parse_outcar, "OUTCAR", warnings)
                if outcar and outcar.get("warnings"):
                    warnings.extend(outcar["warnings"])
                energy = outcar.get("free_energy_TOTEN_eV") if outcar else None
                series = None
                if energy is not None:
                    series = {
                        "name": "ionic_energy",
                        "x_name": "ionic_step",
                        "x_unit": "1",
                        "y_name": "free_energy_TOTEN_eV",
                        "y_unit": "eV",
                        "x": [0],
                        "y": [energy],
                        "source_type": "read",
                    }
                    if outcar_path is not None:
                        used_files.append(("OUTCAR", outcar_path))
                else:
                    vasprun_path = self._calculation_file(workspace_id, root, base, "vasprun.xml")
                    vasprun = _try_parse(vasprun_path, parse_vasprun, "vasprun.xml", warnings)
                    vsteps = [
                        step
                        for step in (vasprun.get("ionic_steps", []) if vasprun else [])
                        if step.get("free_energy_TOTEN_eV") is not None
                    ]
                    if vsteps:
                        series = {
                            "name": "ionic_energy",
                            "x_name": "ionic_step",
                            "x_unit": "1",
                            "y_name": "free_energy_TOTEN_eV",
                            "y_unit": "eV",
                            "x": [step["ionic_step"] for step in vsteps],
                            "y": [step["free_energy_TOTEN_eV"] for step in vsteps],
                            "source_type": "read",
                        }
                        if vasprun_path is not None:
                            used_files.append(("vasprun.xml", vasprun_path))
                    else:
                        warnings.append("No ionic energy records were found.")
        elif series_name == "scf_energy":
            oszicar_path = self._calculation_file(
                workspace_id, root, base, "OSZICAR", report_metadata_errors=True
            )
            oszicar = _try_parse_series_oszicar(oszicar_path, warnings)
            records = oszicar.get("scf_series", []) if oszicar else []
            series = (
                {
                    "name": "scf_energy",
                    "x_name": "SCF record index",
                    "x_unit": "1",
                    "y_name": "energy_eV",
                    "y_unit": "eV",
                    "x": list(range(1, len(records) + 1)),
                    "y": [item["energy_eV"] for item in records],
                    "source_type": "read",
                    "assumptions": [
                        "The sequence concatenates SCF records across ionic steps; use ionic_step and scf_step in the row data for grouping."
                    ],
                    "rows": records,
                }
                if records
                else None
            )
            if series is None:
                warnings.append("No SCF energy records were found.")
            elif oszicar_path is not None:
                used_files.append(("OSZICAR", oszicar_path))
        elif series_name == "force_summary":
            outcar_path = self._calculation_file(workspace_id, root, base, "OUTCAR")
            outcar = _try_parse(outcar_path, parse_outcar, "OUTCAR", warnings)
            if outcar and outcar.get("warnings"):
                warnings.extend(outcar["warnings"])
            blocks = outcar.get("force_blocks", []) if outcar else []
            series = (
                {
                    "name": "force_summary",
                    "x_name": "force block",
                    "x_unit": "1",
                    "y_name": "max_force_eV_per_A",
                    "y_unit": "eV/A",
                    "x": [item["block"] for item in blocks],
                    "y": [item["max_force_eV_per_A"] for item in blocks],
                    "source_type": "read",
                    "assumptions": ["max_force is max_i |F_i|; RMS is sqrt(mean_i |F_i|^2), not a per-component RMS."],
                    "rows": [
                        {
                            "block": item["block"],
                            "max_force_eV_per_A": item["max_force_eV_per_A"],
                            "rms_force_eV_per_A": item["rms_force_eV_per_A"],
                            "atom_count": item["atom_count"],
                        }
                        for item in blocks
                    ],
                }
                if blocks
                else None
            )
            if series is None:
                warnings.append("No force blocks were found.")
            elif outcar_path is not None:
                used_files.append(("OUTCAR", outcar_path))
        else:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown series name.")
        source_files_payload = []
        for role, path in used_files:
            try:
                source_files_payload.append(source_file(root, path, role).model_dump(mode="json"))
            except (OSError, WorkbenchError):
                warnings.append(f"Could not hash source file {role}.")
        unique_warnings = _dedupe(warnings)
        status = Status.PARTIAL if series and unique_warnings else Status.OK if series else Status.UNKNOWN
        return ServiceResult(
            status=status,
            data={
                "workspace_id": workspace_id,
                "calculation_path": base.relative_to(root).as_posix() or ".",
                "series": series,
                "source_files": source_files_payload,
            },
            warnings=unique_warnings,
        )

    def compare(
        self,
        workspace_id: str,
        calculation_paths: list[str],
        *,
        purpose: str = "settings_audit",
        energy_quantity: str = "free_energy_TOTEN_eV",
        scan_protocol: str = "uniform_fixed_fractional",
    ) -> ServiceResult:
        if purpose not in PURPOSES or energy_quantity not in ENERGY_QUANTITIES or scan_protocol not in SCAN_PROTOCOLS:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A VASP comparison option is unsupported.")
        if not 2 <= len(calculation_paths) <= 20:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Between two and twenty calculations are required.")

        root = self._workspace_root(workspace_id)
        resolved_inputs: list[dict[str, Any]] = []
        canonical_paths: set[str] = set()
        for index, requested_path in enumerate(calculation_paths, start=1):
            safe_requested = None
            if isinstance(requested_path, str):
                normalized = requested_path.replace("\\", "/")
                parts = normalized.split("/")
                if normalized and not normalized.startswith("/") and ":" not in normalized and not any(
                    part == ".." or (part == "" and normalized != ".") for part in parts
                ) and not any(ord(char) < 32 for char in normalized):
                    safe_requested = normalized
            try:
                base = self.context.workspaces.resolve(
                    workspace_id,
                    requested_path,
                    must_exist=True,
                    must_be_dir=True,
                    allow_root=True,
                )
            except WorkbenchError as exc:
                resolved_inputs.append(
                    {
                        "requested_index": index,
                        "calculation_path": safe_requested,
                        "base": None,
                        "error_code": str(exc.code),
                    }
                )
                continue
            except OSError:
                resolved_inputs.append(
                    {
                        "requested_index": index,
                        "calculation_path": safe_requested,
                        "base": None,
                        "error_code": str(ErrorCode.PATH_INVALID),
                    }
                )
                continue

            try:
                canonical_path = base.resolve(strict=True)
                canonical = os.path.normcase(str(canonical_path)).casefold()
                relative = canonical_path.relative_to(root.resolve(strict=True)).as_posix() or "."
            except (OSError, ValueError):
                resolved_inputs.append(
                    {
                        "requested_index": index,
                        "calculation_path": safe_requested,
                        "base": None,
                        "error_code": str(ErrorCode.PATH_INVALID),
                    }
                )
                continue
            if canonical in canonical_paths:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Duplicate calculation directories are not allowed.")
            canonical_paths.add(canonical)
            resolved_inputs.append(
                {
                    "requested_index": index,
                    "calculation_path": relative,
                    "base": base,
                    "error_code": None,
                }
            )

        calculations: list[dict[str, Any]] = []
        readable: list[dict[str, Any]] = []
        failed_inputs: list[dict[str, Any]] = []
        warnings: list[str] = []
        for item in resolved_inputs:
            base = item["base"]
            if base is None:
                failure = {
                    "requested_index": item["requested_index"],
                    "calculation_path": item["calculation_path"],
                    "error_code": item["error_code"] or str(ErrorCode.CALCULATION_INVALID),
                }
                failed_inputs.append(failure)
                warnings.append(f"Input {item['requested_index']} could not be inspected ({failure['error_code']}).")
                calculations.append(
                    {
                        "requested_index": item["requested_index"],
                        "calculation_path": item["calculation_path"],
                        "read_status": "failed",
                        "error_code": failure["error_code"],
                        "formula": None,
                        "atom_count": None,
                        "encut": None,
                        "ismear_sigma": None,
                        "energies": {energy_quantity: None},
                        "energy_evidence": {
                            energy_quantity: {
                                "value": None,
                                "selected_source": None,
                                "source_availability": [],
                                "observations": [],
                                "alignment": {"status": "missing", "reason": "input_not_read", "comparisons": []},
                            }
                        },
                        "version_evidence": {"status": "missing", "reported_versions": [], "observations": []},
                        "convergence": None,
                    }
                )
                continue
            relative = item["calculation_path"]
            try:
                result = self.inspect(workspace_id, relative)
            except WorkbenchError as exc:
                failure = {
                    "requested_index": item["requested_index"],
                    "calculation_path": relative,
                    "error_code": str(exc.code),
                }
                failed_inputs.append(failure)
                warnings.append(f"Input {item['requested_index']} could not be inspected ({failure['error_code']}).")
                calculations.append(
                    {
                        "requested_index": item["requested_index"],
                        "calculation_path": relative,
                        "read_status": "failed",
                        "error_code": failure["error_code"],
                        "formula": None,
                        "atom_count": None,
                        "encut": None,
                        "ismear_sigma": None,
                        "energies": {energy_quantity: None},
                        "energy_evidence": {
                            energy_quantity: {
                                "value": None,
                                "selected_source": None,
                                "source_availability": [],
                                "observations": [],
                                "alignment": {"status": "missing", "reason": "input_not_read", "comparisons": []},
                            }
                        },
                        "version_evidence": {"status": "missing", "reported_versions": [], "observations": []},
                        "convergence": None,
                    }
                )
                continue

            inspected = dict(result.data)
            inspected["requested_index"] = item["requested_index"]
            inspected["read_status"] = "read"
            readable.append(inspected)
            warnings.extend(result.warnings)
            structure = inspected.get("structure_final") or inspected.get("structure_initial") or {}
            parameters = inspected.get("parameters") or {}
            calculations.append(
                {
                    "requested_index": item["requested_index"],
                    "calculation_path": relative,
                    "read_status": "read",
                    "error_code": None,
                    "formula": structure.get("formula"),
                    "atom_count": structure.get("atom_count"),
                    "structure_initial": inspected.get("structure_initial"),
                    "structure_final": inspected.get("structure_final"),
                    "parameters": parameters,
                    "parameters_source": inspected.get("parameters_source"),
                    "parameter_evidence": inspected.get("parameter_evidence"),
                    "version_evidence": inspected.get("version_evidence"),
                    "encut": parameters.get("ENCUT"),
                    "ismear_sigma": [parameters.get("ISMEAR"), parameters.get("SIGMA")],
                    "kpoints": inspected.get("kpoints"),
                    "potcar_metadata": inspected.get("potcar_metadata"),
                    "energies": inspected.get("energies"),
                    "energy_evidence": inspected.get("energy_evidence"),
                    "convergence": inspected.get("convergence"),
                }
            )

        policy = evaluate_comparison(
            readable,
            purpose=purpose,
            energy_quantity=energy_quantity,
            scan_protocol=scan_protocol,
        )
        if failed_inputs:
            policy["readable_subset_conclusion"] = {
                "comparability": policy["comparability"],
                "evidence_grade": policy["evidence_grade"],
                "input_indices": [item["requested_index"] for item in readable],
            }
            policy["unknowns"].append(
                {
                    "code": "input_read_failure",
                    "input_indices": [item["requested_index"] for item in failed_inputs],
                    "reason": "failed_inputs_cannot_license_the_requested_group",
                }
            )
            if policy["comparability"] != "not_comparable":
                policy["comparability"] = "unknown"
                policy["evidence_grade"] = "NOT_YET_TRUSTED"

        axis_sources = {}
        if purpose in {"kmesh_convergence", "lattice_scan"}:
            axis_sources = {
                (record["requested_index"], source["role"]): {
                    "role": source["role"],
                    "path": source["relative_path"],
                    "sha256": source["sha256"],
                }
                for record in readable
                for source in record.get("source_files", ())
                if source["role"] in {"KPOINTS", "POSCAR", "CONTCAR", "vasprun.xml"}
            }
        scan_points: list[dict[str, Any]] = []
        if purpose == "encut_convergence":
            for item in calculations:
                parameter_evidence = item.get("parameter_evidence")
                encut_evidence = parameter_evidence.get("ENCUT") if isinstance(parameter_evidence, dict) else None
                comparison_value = encut_evidence.get("comparison_value") if isinstance(encut_evidence, dict) else None
                encut_available = isinstance(comparison_value, dict) and comparison_value.get("available") is True
                energy_evidence = ((item.get("energy_evidence") or {}).get(energy_quantity) or {})
                scan_points.append(
                    {
                        "requested_index": item["requested_index"],
                        "calculation_path": item["calculation_path"],
                        "encut_eV": comparison_value.get("value") if encut_available else None,
                        "encut_available": encut_available,
                        "encut_source": comparison_value.get("selected_source") if encut_available else None,
                        "encut_source_agreement": encut_evidence.get("source_agreement") if isinstance(encut_evidence, dict) else "unavailable",
                        "encut_source_conflict": isinstance(encut_evidence, dict) and encut_evidence.get("source_agreement") == "conflict",
                        "energy_eV": (item.get("energies") or {}).get(energy_quantity),
                        "energy_source": energy_evidence.get("selected_source"),
                    }
                )
        elif purpose == "kmesh_convergence":
            for item in calculations:
                mesh = regular_gamma_mesh(item.get("kpoints"))
                energy_evidence = ((item.get("energy_evidence") or {}).get(energy_quantity) or {})
                scan_points.append(
                    {
                        "requested_index": item["requested_index"],
                        "calculation_path": item["calculation_path"],
                        "kmesh": mesh,
                        "kmesh_source": "KPOINTS" if mesh is not None else None,
                        "axis_source": axis_sources.get((item["requested_index"], "KPOINTS")) if mesh is not None else None,
                        "energy_eV": (item.get("energies") or {}).get(energy_quantity),
                        "energy_source": energy_evidence.get("selected_source"),
                    }
                )
        elif purpose == "lattice_scan":
            for item in calculations:
                structure = item.get("structure_final") or item.get("structure_initial") or {}
                structure_role = structure.get("source_file", "vasprun.xml") if structure else None
                energy_evidence = ((item.get("energy_evidence") or {}).get(energy_quantity) or {})
                scan_points.append(
                    {
                        "requested_index": item["requested_index"],
                        "calculation_path": item["calculation_path"],
                        "lattice_angstrom": structure.get("lattice"),
                        "fractional_coordinates": structure.get("fractional_coordinates"),
                        "axis_source": axis_sources.get((item["requested_index"], structure_role)),
                        "energy_eV": (item.get("energies") or {}).get(energy_quantity),
                        "energy_source": energy_evidence.get("selected_source"),
                    }
                )

        warnings.append("This purpose-scoped evidence report does not execute energy ranking or certify scientific convergence.")
        if purpose == "energy_ranking" and policy["comparability"] == "unknown":
            warnings.append("R1 public evidence has no execution-bound potential identity; energy ranking remains NOT_YET_TRUSTED.")
        if failed_inputs:
            status = Status.PARTIAL
        elif policy["comparability"] == "not_comparable" and policy["unknowns"]:
            status = Status.PARTIAL
        elif policy["comparability"] == "unknown":
            status = Status.UNKNOWN
        elif policy["comparability"] == "partially_comparable":
            status = Status.PARTIAL
        else:
            status = Status.OK

        return ServiceResult(
            status=status,
            data={
                "workspace_id": workspace_id,
                "comparability": policy["comparability"],
                "purpose": purpose,
                "energy_quantity": energy_quantity,
                "scan_protocol": scan_protocol,
                "policy_version": policy["policy_version"],
                "evidence_grade": policy["evidence_grade"],
                "checks": policy["checks"],
                "allowed_variations": policy["allowed_variations"],
                "unknowns": policy["unknowns"],
                "conflicts": policy["conflicts"],
                "calculations": calculations,
                "differences": policy["differences"],
                "failed_inputs": failed_inputs,
                "coverage": {
                    "requested_count": len(calculation_paths),
                    "readable_count": len(readable),
                    "failed_count": len(failed_inputs),
                    "all_inputs_read": not failed_inputs,
                    "analysis_scope": "full_request" if not failed_inputs else "readable_subset_only",
                },
                "scan_points": scan_points,
            },
            warnings=_dedupe(warnings),
        )
