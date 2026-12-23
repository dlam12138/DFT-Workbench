"""Read-only VASP P0 services: scan, inspect, convergence, series, comparison."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import SourceFile, Status
from ...core.provenance import source_file
from .comparison_policy import (
    ENERGY_QUANTITIES,
    PURPOSES,
    SCAN_PROTOCOLS,
    evaluate_comparison,
    regular_gamma_mesh,
)
from .convergence_evidence import inspect_convergence
from .energy_evidence import build_energy_evidence, select_energies
from .inspection_evidence import build_parameter_evidence, build_version_evidence, outcar_potcar_fallback
from .parser.inputs import (
    MissingSpeciesError,
    parse_incar,
    parse_kpoints,
    parse_potcar_metadata,
    parse_structure,
    pymatgen_version,
)
from .parser.oszicar import _is_access_denied, parse_oszicar
from .parser.outcar import parse_outcar, parse_outcar_with_identity
from .parser.vasprun import parse_vasprun
from .scan_fingerprints import P0_FILES, fingerprint_scan

_DEFAULT_PARSE_OUTCAR = parse_outcar


@dataclass
class ServiceResult:
    status: Status
    data: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def _try_parse(path: Path | None, parser: Callable[[Path], Any], label: str, warnings: list[str]) -> Any:
    if path is None:
        return None
    try:
        return parser(path)
    except WorkbenchError:
        raise
    except MissingSpeciesError:
        warnings.append(f"{label} has no reliable element labels. Its structure was omitted.")
        return None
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
        return self.inspect_files(workspace_id, base, files, static_terms=False)

    def inspect_files(
        self, workspace_id: str, base: Path, files: dict[str, Path | None], *, static_terms: bool
    ) -> ServiceResult:
        """Inspect already guarded P0 files. Static terms never probe a sibling POTCAR."""
        root = self._workspace_root(workspace_id)
        present = {name: path is not None for name, path in files.items()}
        if not any(present.values()):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "No recognized P0 VASP files were found.")
        warnings: list[str] = []
        missing = [name for name, exists in present.items() if not exists]
        if missing:
            warnings.append("Missing P0 files: " + ", ".join(missing) + ".")

        incar = _try_parse(files["INCAR"], parse_incar, "INCAR", warnings)
        kpoints = _try_parse(files["KPOINTS"], parse_kpoints, "KPOINTS", warnings)
        outcar_size_bytes: int | None = None
        outcar_sha256: str | None = None
        read_outcar = partial(parse_outcar, static_terms=True) if static_terms else parse_outcar
        read_xml = partial(parse_vasprun, static_terms=True) if static_terms else parse_vasprun
        if files["OUTCAR"] is not None and parse_outcar is _DEFAULT_PARSE_OUTCAR:
            outcar, outcar_size_bytes, outcar_sha256 = parse_outcar_with_identity(
                files["OUTCAR"], static_terms=static_terms
            )
        else:
            outcar = _try_parse(files["OUTCAR"], read_outcar, "OUTCAR", warnings)
        oszicar = _try_parse(files["OSZICAR"], parse_oszicar, "OSZICAR", warnings)
        vasprun = _try_parse(files["vasprun.xml"], read_xml, "vasprun.xml", warnings)

        initial_structure = _try_parse(files["POSCAR"], parse_structure, "POSCAR", warnings)
        final_structure = _try_parse(files["CONTCAR"], parse_structure, "CONTCAR", warnings)
        if initial_structure is None and vasprun and vasprun.get("structures"):
            initial_structure = vasprun["structures"][0]
        if final_structure is None and vasprun and vasprun.get("structures"):
            final_structure = vasprun["structures"][-1]

        energies, energy_source_names = select_energies(outcar, oszicar, vasprun)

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
        convergence = inspect_convergence(incar_parameters, outcar, oszicar, vasprun)
        if convergence["evidence_conflicts"]:
            warnings.append("Conflicting convergence evidence was found.")

        files_payload = {
            name: {
                "present": exists,
                "size_bytes": files[name].stat().st_size if exists and files[name] is not None else None,
            }
            for name, exists in present.items()
        }
        sources = []
        source_identities: dict[str, dict[str, Any]] = {}
        resolved_root = root.resolve()
        for name in P0_FILES:
            path = files[name]
            if path is not None:
                try:
                    if name == "OUTCAR" and outcar_size_bytes is not None and outcar_sha256 is not None:
                        source = SourceFile(
                            relative_path=path.resolve().relative_to(resolved_root).as_posix(),
                            role="OUTCAR",
                            size_bytes=outcar_size_bytes,
                            sha256=outcar_sha256,
                        )
                    else:
                        source = source_file(root, path, name)
                    sources.append(source)
                    source_identities[name] = source.model_dump(mode="json")
                except (OSError, WorkbenchError):
                    warnings.append(f"Could not hash source file {name}.")
        version_evidence = build_version_evidence(outcar, vasprun, source_identities)
        outcar_identity = source_identities.get("OUTCAR", {})
        potcar_path = None
        potcar_missing = False
        if not static_terms:
            try:
                potcar_path = self._calculation_file(workspace_id, root, base, "POTCAR")
            except WorkbenchError as exc:
                warnings.append(f"POTCAR metadata skipped ({exc.code}).")
        if not static_terms and potcar_path is None:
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

        parameter_evidence = build_parameter_evidence(
            files, source_identities, incar, vasprun, incar_parameters, xml_parameters
        )
        energy_evidence = build_energy_evidence(
            files, source_identities, outcar, oszicar, vasprun, energies, energy_source_names
        )

        potcar_metadata = parse_potcar_metadata(potcar_path) if potcar_path is not None else None
        if potcar_metadata is None and (static_terms or potcar_missing):
            potcar_metadata = outcar_potcar_fallback(outcar, final_structure, outcar_identity)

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
            "convergence": {**convergence, "warnings": _dedupe(warnings)},
            "completion": outcar.get("completion") if outcar else None,
            "parser": {"name": "pymatgen+regex", "version": pymatgen_version()},
            "source_files": [item.model_dump(mode="json") for item in sources],
            "warnings": _dedupe(warnings),
        }
        if static_terms:
            # Internal evidence only. audit_static_terms publishes a bounded projection.
            data["_execution"] = {
                "outcar": outcar or {},
                "xml": vasprun or {},
            }
        return ServiceResult(
            status=Status.PARTIAL if warnings else Status.OK,
            data=data,
            warnings=_dedupe(warnings),
        )

    def scan(
        self, workspace_id: str, relative_path: str = ".", max_depth: int | None = None, fingerprint: str = "none"
    ) -> ServiceResult:
        root = self._workspace_root(workspace_id)
        base = self.context.workspaces.resolve(
            workspace_id,
            relative_path,
            must_exist=True,
            must_be_dir=True,
            allow_root=True,
        )
        configured_depth = self.context.config.security.max_workspace_depth
        depth_limit = configured_depth if max_depth is None else min(max_depth, configured_depth)
        max_results = self.context.config.security.max_scan_results
        stack: list[tuple[Path, int]] = [(base, 0)]
        records: list[dict[str, Any]] = []
        warnings: list[str] = []
        truncated = False
        while stack and len(records) < max_results:
            directory, depth = stack.pop()
            try:
                if directory != base:
                    checked = self.context.workspaces.resolve(
                        workspace_id, directory.relative_to(root).as_posix(), must_be_dir=True, allow_root=True
                    )
                    if checked != directory:
                        warnings.append("A scan directory changed or resolved to a different location.")
                        continue
                with os.scandir(directory) as children:
                    entries = sorted(children, key=lambda entry: entry.name.casefold())
                present_entries = [
                    entry for entry in entries if entry.name in P0_FILES and entry.is_file(follow_symlinks=False)
                ]
            except (OSError, WorkbenchError):
                warnings.append(f"Could not scan {directory.relative_to(root).as_posix() or '.'}.")
                continue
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
                    try:
                        if entry.is_dir(follow_symlinks=False) and not entry.is_symlink() and not getattr(entry, "is_junction", lambda: False)():
                            stack.append((directory / entry.name, depth + 1))
                    except OSError:
                        warnings.append("Could not inspect a directory entry.")
            if len(records) >= max_results:
                truncated = bool(stack)
        if not records:
            warnings.append("No VASP P0 files were found in the requested directory.")
        records.sort(key=lambda item: item["calculation_path"])
        status = Status.OK if records else Status.UNKNOWN
        data = {
            "workspace_id": workspace_id,
            "relative_path": base.relative_to(root).as_posix() or ".",
            "calculations": records,
            "count": len(records),
            "truncated": truncated,
            "max_depth": depth_limit,
        }
        if fingerprint == "p0_sha256":
            summary = fingerprint_scan(self.context, root, workspace_id, records)
            data["fingerprints"] = summary
            if summary["skipped"]:
                warnings.append("Some file sets were skipped. Check each p0_fingerprint status.")
            if truncated:
                warnings.append("The result limit was reached. Repeat with a narrower relative_path.")
            if records and warnings:
                status = Status.PARTIAL
        return ServiceResult(status=status, data=data, warnings=_dedupe(warnings))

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
