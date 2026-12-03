"""Orchestration for the public VASP electronic-data commands."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from .bands import ENERGY_DEGENERACY_TOL, analyze_band_gap, line_path_rows
from .dos import canonical_orbital, expand_orbitals, finite_number, piecewise_linear_moments

PAGE_BYTES = 192 * 1024
MAX_ANALYSIS_ROWS = 200_000
MAX_ANALYSIS_CACHE_BYTES = 32 * 1024 * 1024
MAX_EXPORT_ROWS = 50_000
SPINS = ("up", "down")
ORBITALS = {"s", "p", "d", "px", "py", "pz", "dxy", "dyz", "dz2", "dxz", "dx2-y2", "x2-y2"}
_PARAMETER_KEYS = ("ENCUT", "GGA", "METAGGA", "LDAU", "LDAUTYPE", "LDAUL", "LDAUU", "LDAUJ", "NUPDOWN")


def _invalid(message: str, *, code: ErrorCode | str = ErrorCode.ARGUMENT_INVALID, reason: str | None = None) -> None:
    details = {} if reason is None else {"reason": reason}
    raise WorkbenchError(code, message, details=details)


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))


def _merge_sources(target: list[dict[str, Any]], incoming: Any) -> None:
    if type(incoming) is not list:
        return
    by_path = {item["relative_path"]: item for item in target}
    for source in incoming:
        if type(source) is not dict or set(source) != {"relative_path", "role", "size_bytes", "sha256"}:
            _invalid("The VASP source identity is malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        path = source["relative_path"]
        previous = by_path.get(path)
        if previous is not None and previous != source:
            _invalid("A VASP source changed during electronic analysis.", code=ErrorCode.CALCULATION_INVALID, reason="source_changed")
        if previous is None:
            by_path[path] = source
            target.append(dict(source))
    if len(target) > 32:
        _invalid("Electronic analysis source metadata exceeds its limit.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")


class ElectronicStructureService:
    """Call-only analysis service. It does not open source files or import VASP internals."""

    def __init__(self, context: PluginContext) -> None:
        self.context = context
        self.storage = context.temporary_storage
        self.cache = self.storage.setdefault("_electronic_structure_results", {})
        self.sources: list[dict[str, Any]] = []
        self.dataset_ids: list[str] = []

    def _call(self, command: str, **params: Any) -> dict[str, Any]:
        result = self.context.call(command, **params)
        if isinstance(result, ResultEnvelope):
            if result.status in {Status.INVALID, Status.ERROR}:
                error = result.errors[0] if result.errors else None
                raise WorkbenchError(
                    error.code if error else ErrorCode.CALCULATION_INVALID,
                    error.message if error else "A VASP electronic source could not be read.",
                    details=error.details if error else {},
                )
            if type(result.data) is not dict:
                _invalid("The VASP electronic response is malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            data = result.data
        elif type(result) is dict:
            data = result
        else:
            _invalid("The VASP electronic response is malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        _merge_sources(self.sources, data.get("source_files"))
        dataset_id = data.get("dataset_id")
        if type(dataset_id) is str and re.fullmatch(r"[0-9a-f]{64}", dataset_id):
            if dataset_id not in self.dataset_ids:
                self.dataset_ids.append(dataset_id)
        return data

    def _all_pages(self, command: str, params: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        first = self._call(command, **params, offset=0, limit=256)
        rows = first.get("rows")
        total = first.get("total_rows")
        dataset_id = first.get("dataset_id")
        if (
            type(rows) is not list
            or type(total) is not int
            or total < 0
            or type(dataset_id) is not str
            or re.fullmatch(r"[0-9a-f]{64}", dataset_id) is None
            or first.get("offset") != 0
            or first.get("returned_rows") != len(rows)
            or len(rows) > 256
            or (total > 0 and not rows)
            or (total == 0 and rows)
            or first.get("next_offset") != (len(rows) if len(rows) < total else None)
        ):
            _invalid("A VASP electronic page is malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        if total > MAX_ANALYSIS_ROWS:
            _invalid("Electronic source rows exceed the analysis limit.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        collected = list(rows)
        offset = len(rows)
        page_id = dataset_id
        while offset < total:
            page = self._call(command, **params, offset=offset, limit=256, expected_id=page_id)
            page_rows = page.get("rows")
            if (
                page.get("dataset_id") != dataset_id
                or page.get("total_rows") != total
                or type(page_rows) is not list
                or not page_rows
                or len(page_rows) > 256
                or page.get("offset") != offset
                or page.get("returned_rows") != len(page_rows)
                or page.get("next_offset") != (offset + len(page_rows) if offset + len(page_rows) < total else None)
                or page.get("source_files") != first.get("source_files")
                or page.get("units") != first.get("units")
            ):
                _invalid("VASP electronic pages are incomplete or inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            collected.extend(page_rows)
            offset += len(page_rows)
        if len(collected) != total:
            _invalid("VASP electronic page coverage is incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        return collected, first

    def _context(self, workspace_id: str, calculation_path: str) -> dict[str, Any]:
        return self._call(
            "vasp.read_electronic_context", workspace_id=workspace_id,
            calculation_path=calculation_path, view="summary",
        )

    def _dos_summary(self, workspace_id: str, calculation_path: str) -> dict[str, Any]:
        return self._call("vasp.read_doscar", workspace_id=workspace_id, calculation_path=calculation_path, view="summary")

    def _eigen_summary(self, workspace_id: str, calculation_path: str) -> dict[str, Any]:
        return self._call("vasp.read_eigenval", workspace_id=workspace_id, calculation_path=calculation_path, view="summary")

    def _sites(self, workspace_id: str, calculation_path: str) -> list[dict[str, Any]]:
        rows, _page = self._all_pages(
            "vasp.read_electronic_context",
            {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "sites"},
        )
        return rows

    @staticmethod
    def _context_parameters(context: dict[str, Any]) -> dict[str, Any]:
        block = context.get("parameters")
        if type(block) is not dict:
            return {}
        requested = block.get("requested") if type(block.get("requested")) is dict else {}
        reported = block.get("reported") if type(block.get("reported")) is dict else {}
        return {**requested, **reported}

    @staticmethod
    def _analysis_gate_reason(context: dict[str, Any]) -> str | None:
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

        effective = ElectronicStructureService._context_parameters(context)
        ibrion = effective.get("IBRION")
        nsw = effective.get("NSW")
        if ibrion == 0 and nsw != 0:
            return "md_predicted_eigenvalues"
        if type(nsw) is int and nsw > 0 and ibrion is None:
            return "ionic_method_unknown"
        return None

    @staticmethod
    def _smearing_evidence(context: dict[str, Any]) -> dict[str, Any]:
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

    @staticmethod
    def _fermi_tolerance(context: dict[str, Any], dos: dict[str, Any] | None) -> float:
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

    @staticmethod
    def _mark_band_gap_untrusted(band_data: dict[str, Any], reason: str) -> None:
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

    @staticmethod
    def _fermi(context: dict[str, Any], dos: dict[str, Any] | None) -> tuple[float | None, dict[str, Any], str | None]:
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

    def _reference(
        self, workspace_id: str, calculation_path: str, mode: str, scf_path: str | None,
        context: dict[str, Any], dos: dict[str, Any] | None,
    ) -> tuple[float | None, float | None, dict[str, Any], dict[str, Any] | None, str | None]:
        own_fermi, own_metadata, own_reason = self._fermi(context, dos)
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
        scf_context = self._context(workspace_id, scf_path)
        scf_dos = self._optional_dos_summary(workspace_id, scf_path)
        gate, gate_reason = self._scf_gate(
            workspace_id, calculation_path, context, dos,
            scf_path, scf_context, scf_dos,
        )
        if gate is False:
            _invalid("The selected calculation is not compatible with the requested SCF Fermi reference.",
                     code=ErrorCode.CALCULATION_INVALID, reason=gate_reason or "incompatible_reference")
        scf_fermi, scf_metadata, scf_reason = self._fermi(scf_context, scf_dos)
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

    def _scf_gate(
        self, workspace_id: str, calculation_path: str, context: dict[str, Any], dos: dict[str, Any] | None,
        scf_path: str, scf_context: dict[str, Any], scf_dos: dict[str, Any] | None,
    ) -> tuple[bool | None, str | None]:
        scf_params = self._context_parameters(scf_context)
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

        current_context = context
        current_params = self._context_parameters(current_context)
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

        current_sites = self._sites(workspace_id, calculation_path)
        scf_sites = self._sites(workspace_id, scf_path)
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

    @staticmethod
    def _choose_spins(ispin: int, selector: str, *, allow_sum: bool = True) -> list[str]:
        if selector not in {"channels", "up", "down", "sum"}:
            _invalid("The spin selector is invalid.")
        available = ["sum"] if ispin == 1 else list(SPINS) if ispin == 2 else []
        if not available:
            _invalid("The source spin layout is unsupported.", code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
        if ispin == 1 and selector in {"up", "down"}:
            _invalid("Spin up/down is not available for ISPIN=1.")
        if selector == "sum":
            if not allow_sum:
                _invalid("Spin sum is not available for this analysis.")
            return available if ispin == 1 else ["sum"]
        if selector in {"up", "down"}:
            if ispin != 2:
                _invalid("Spin up/down requires ISPIN=2.")
            return [selector]
        return available

    @staticmethod
    def _shift_rows(rows: list[dict[str, Any]], zero: float | None) -> None:
        for row in rows:
            energy = row.get("energy_raw_eV")
            if not finite_number(energy):
                _invalid("A source energy is non-finite.", code=ErrorCode.CALCULATION_INVALID, reason="non_finite")
            row["energy_eV"] = None if zero is None else float(energy) - zero

    def _site_selection(
        self, sites: list[dict[str, Any]], elements: Any, atom_indices: Any,
    ) -> tuple[list[dict[str, Any]], list[str], list[int]]:
        present_elements = list(dict.fromkeys(str(item.get("element")) for item in sites))
        if elements is not None:
            if type(elements) is not list or not 1 <= len(elements) <= 16 or any(type(item) is not str for item in elements):
                _invalid("elements must contain 1 to 16 element symbols.")
            if len(set(elements)) != len(elements) or any(item not in present_elements for item in elements):
                _invalid("elements contains a duplicate or unavailable element.")
            selected_elements = list(elements)
        else:
            selected_elements = present_elements
        if atom_indices is not None:
            if type(atom_indices) is not list or not 1 <= len(atom_indices) <= 128:
                _invalid("atom_indices must contain 1 to 128 one-based indices.")
            if any(type(item) is not int or not 1 <= item <= len(sites) for item in atom_indices) or len(set(atom_indices)) != len(atom_indices):
                _invalid("atom_indices contains a duplicate or unavailable site.")
            selected_indices = list(atom_indices)
        else:
            selected_indices = [int(item["site_index"]) for item in sites]
        selected = [item for item in sites if item.get("element") in selected_elements and item.get("site_index") in selected_indices]
        if not selected:
            _invalid("The element and atom selectors have an empty intersection.")
        return selected, selected_elements, selected_indices

    @staticmethod
    def _energy_window(params: dict[str, Any]) -> tuple[float | None, float | None]:
        low, high = params.get("e_min"), params.get("e_max")
        if (low is None) != (high is None):
            _invalid("e_min and e_max must be supplied together.")
        if low is None:
            return None, None
        if not finite_number(low) or not finite_number(high) or low >= high:
            _invalid("The energy window must be finite and e_min < e_max.")
        return float(low), float(high)

    def _projected_spectra(
        self, workspace_id: str, calculation_path: str, sites: list[dict[str, Any]], selected_sites: list[dict[str, Any]],
        dos_summary: dict[str, Any], requested_orbitals: Any,
    ) -> tuple[dict[int, dict[str, dict[str, dict[int, float]]]], list[str], list[str], dict[str, Any]]:
        available = dos_summary.get("orbitals")
        if dos_summary.get("projection_available") is not True or type(available) is not list or not available:
            _invalid("DOSCAR has no usable site-projected spectra.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        if requested_orbitals is None:
            requested = list(available)
        else:
            if type(requested_orbitals) is not list or not 1 <= len(requested_orbitals) <= 16 or any(
                type(item) is not str or canonical_orbital(item) not in ORBITALS for item in requested_orbitals
            ):
                _invalid("orbitals must contain 1 to 16 supported selectors.")
            requested = [canonical_orbital(item) for item in requested_orbitals]
        try:
            expanded, missing = expand_orbitals(requested, available)
        except ValueError:
            _invalid("The orbital selectors are duplicated, overlap, or are unsupported.")
        if not expanded and not missing:
            _invalid("No requested orbital is available.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        spectra: dict[int, dict[str, dict[str, dict[int, float]]]] = {}
        n_energy = dos_summary.get("nedos")
        for site in selected_sites:
            site_index = site["site_index"]
            rows, page = self._all_pages(
                "vasp.read_doscar", {"workspace_id": workspace_id, "calculation_path": calculation_path,
                                      "view": "site", "site_index": site_index},
            )
            if page.get("total_rows") != n_energy * len(available) * len(dos_summary.get("spin_channels", [])):
                _invalid("DOSCAR projected dimensions are inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            site_spectra: dict[str, dict[str, dict[int, float]]] = {}
            for row in rows:
                orbital = canonical_orbital(row.get("orbital", ""))
                spin = row.get("spin")
                energy_index = row.get("energy_index")
                density = row.get("pdos_states_per_eV")
                if orbital not in available or spin not in {"sum", "up", "down"} or type(energy_index) is not int or not finite_number(density):
                    _invalid("DOSCAR projected records are malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                site_spectra.setdefault(orbital, {}).setdefault(spin, {})[energy_index] = float(density)
            spectra[site_index] = site_spectra
        return spectra, [canonical_orbital(item) for item in available], expanded, {
            "requested_orbitals": requested, "missing_orbitals": missing,
        }

    @staticmethod
    def _groups(
        group_by: str, selected_sites: list[dict[str, Any]], orbital_names: list[str],
    ) -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = []
        if group_by == "selection":
            groups = [{"group_by": "selection", "element": None,
                       "atom_indices": [item["site_index"] for item in selected_sites], "orbitals": list(orbital_names)}]
        elif group_by == "element":
            for element in dict.fromkeys(item["element"] for item in selected_sites):
                groups.append({"group_by": "element", "element": element,
                               "atom_indices": [item["site_index"] for item in selected_sites if item["element"] == element],
                               "orbitals": list(orbital_names)})
        elif group_by == "atom":
            groups = [{"group_by": "atom", "element": item["element"],
                       "atom_indices": [item["site_index"]], "orbitals": list(orbital_names)} for item in selected_sites]
        elif group_by == "orbital":
            groups = [{"group_by": "orbital", "element": None,
                       "atom_indices": [item["site_index"] for item in selected_sites], "orbitals": [orbital]}
                      for orbital in orbital_names]
        else:
            _invalid("group_by is invalid.")
        if len(groups) > 64:
            _invalid("The selected data expands to more than 64 groups.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        for index, group in enumerate(groups, start=1):
            group["group_id"] = f"g{index:04d}"
            group["weighting"] = "each_selected_site_once"
        return groups

    def _compute_dos(self, params: dict[str, Any]) -> dict[str, Any]:
        workspace_id = params["workspace_id"]
        calculation_path = params.get("calculation_path", ".")
        kind = params.get("kind", "dos")
        if kind not in {"dos", "pdos"}:
            _invalid("kind must be dos or pdos.")
        mode = params.get("energy_reference", "calculation_fermi")
        scf_path = params.get("scf_path")
        if (mode == "scf_fermi") != (scf_path is not None):
            _invalid("scf_path must be supplied if and only if energy_reference=scf_fermi.")
        context = self._context(workspace_id, calculation_path)
        dos_summary = self._dos_summary(workspace_id, calculation_path)
        zero, own_fermi, reference, _scf_context, ref_reason = self._reference(
            workspace_id, calculation_path, mode, scf_path, context, dos_summary,
        )
        low, high = self._energy_window(params)
        spin_selector = params.get("spin", "channels")
        ispin = dos_summary.get("ispin")
        output_spins = self._choose_spins(ispin, spin_selector)
        warnings: list[str] = []
        if ref_reason:
            warnings.append("The requested energy reference is unavailable or uncertain; shifted energies are null.")

        if kind == "dos":
            forbidden = any(params.get(name) is not None for name in ("elements", "atom_indices", "orbitals"))
            if forbidden or params.get("group_by", "selection") != "selection":
                _invalid("PDOS selectors are valid only when kind=pdos.")
            raw_rows, raw_page = self._all_pages(
                "vasp.read_doscar", {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "total"},
            )
            if len(raw_rows) != dos_summary.get("nedos") * ispin:
                _invalid("DOSCAR total-DOS dimensions are inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            energies: dict[int, float] = {}
            for row in raw_rows:
                index = row.get("energy_index")
                energy = row.get("energy_raw_eV")
                if type(index) is not int or not finite_number(energy):
                    _invalid("DOSCAR total-DOS rows are malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                if index in energies and energies[index] != energy:
                    _invalid("DOSCAR spin channels use different energy grids.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                energies[index] = float(energy)
            self._validate_energy_grid(energies)
            chosen = [row for row in raw_rows if row["spin"] in output_spins]
            if spin_selector == "sum" and ispin == 2:
                by_index: dict[int, list[dict[str, Any]]] = {}
                for row in raw_rows:
                    by_index.setdefault(row["energy_index"], []).append(row)
                chosen = []
                for index, pair in sorted(by_index.items()):
                    if {item["spin"] for item in pair} != set(SPINS):
                        _invalid("DOSCAR spin rows are incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    chosen.append({
                        "energy_index": index, "energy_raw_eV": energies[index], "spin": "sum",
                        "dos_states_per_eV": math.fsum(item["dos_states_per_eV"] for item in pair),
                        "integrated_states": math.fsum(item["integrated_states"] for item in pair),
                    })
            self._shift_rows(chosen, zero)
            if low is not None:
                if zero is None:
                    _invalid("An energy window requires a resolved energy reference.", code=ErrorCode.CALCULATION_INVALID, reason="missing_reference")
                chosen = [row for row in chosen if low <= row["energy_eV"] <= high]
            if not chosen:
                _invalid("The requested DOS selection contains no sampled rows.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
            groups: list[dict[str, Any]] = []
            units = {"energy_raw_eV": "eV", "energy_eV": "eV", "dos_states_per_eV": "states/eV", "integrated_states": "states"}
            analysis_selection = {"kind": "dos", "workspace_id": workspace_id,
                                 "calculation_path": calculation_path, "energy_reference": mode,
                                 "scf_path": scf_path, "spin": spin_selector, "e_min": low, "e_max": high}
            rows = [{key: row[key] for key in ("energy_index", "energy_raw_eV", "energy_eV", "spin", "dos_states_per_eV", "integrated_states")} for row in chosen]
            coverage = self._coverage_energy(rows)
            kind_name = "dos"
        else:
            if params.get("group_by", "selection") not in {"selection", "element", "atom", "orbital"}:
                _invalid("group_by is invalid for PDOS.")
            sites = self._sites(workspace_id, calculation_path)
            selected_sites, selected_elements, selected_indices = self._site_selection(
                sites, params.get("elements"), params.get("atom_indices"),
            )
            spectra, available, expanded, orbital_meta = self._projected_spectra(
                workspace_id, calculation_path, sites, selected_sites, dos_summary, params.get("orbitals"),
            )
            if params.get("orbitals") is None:
                expanded = available
            group_by = params.get("group_by", "selection")
            if group_by == "orbital" and not expanded:
                _invalid("No requested orbital is available for orbital grouping.",
                         code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
            groups = self._groups(group_by, selected_sites, expanded)
            for group in groups:
                group["missing_orbitals"] = orbital_meta["missing_orbitals"]
            if spin_selector == "sum" and ispin == 2:
                source_spins = list(SPINS)
                output_spins = ["sum"]
            else:
                source_spins = output_spins
            total_rows, _total_page = self._all_pages(
                "vasp.read_doscar", {"workspace_id": workspace_id, "calculation_path": calculation_path, "view": "total"},
            )
            if len(total_rows) != dos_summary.get("nedos") * ispin:
                _invalid("DOSCAR total-DOS dimensions are inconsistent.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            pdos_energy: dict[int, float] = {}
            for row in total_rows:
                index = row.get("energy_index")
                energy = row.get("energy_raw_eV")
                if type(index) is not int or not finite_number(energy):
                    _invalid("DOSCAR total-DOS rows are malformed.",
                             code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                previous = pdos_energy.setdefault(index, float(energy))
                if previous != energy:
                    _invalid("DOSCAR spin channels use different energy grids.",
                             code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            self._validate_energy_grid(pdos_energy)
            if low is not None:
                if zero is None:
                    _invalid("An energy window requires a resolved energy reference.", code=ErrorCode.CALCULATION_INVALID, reason="missing_reference")
                selected_energy_indices = [idx for idx, energy in pdos_energy.items() if low <= energy - zero <= high]
            else:
                selected_energy_indices = list(sorted(pdos_energy))
            rows = []
            for energy_index in selected_energy_indices:
                raw_energy = pdos_energy[energy_index]
                for group in groups:
                    for spin in output_spins:
                        required_spins = source_spins if spin == "sum" else [spin]
                        missing = bool(group["missing_orbitals"])
                        terms: list[float] = []
                        for site_index in group["atom_indices"]:
                            site_spectra = spectra.get(site_index, {})
                            for orbital in group["orbitals"]:
                                for required_spin in required_spins:
                                    sample = site_spectra.get(orbital, {}).get(required_spin, {}).get(energy_index)
                                    if sample is None:
                                        missing = True
                                    else:
                                        terms.append(sample)
                        density = None if missing else math.fsum(terms)
                        rows.append({"energy_index": energy_index, "energy_raw_eV": raw_energy,
                                     "energy_eV": None if zero is None else raw_energy - zero,
                                     "group_id": group["group_id"], "spin": spin,
                                     "pdos_states_per_eV": density})
            if not rows:
                _invalid("The requested PDOS selection contains no sampled rows.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
            if any(row["pdos_states_per_eV"] is None for row in rows):
                warnings.append("Some selected PDOS groups lack requested orbital components; their values are null.")
            if zero is None:
                warnings.append("The requested energy reference is unavailable or uncertain; shifted energies are null.")
            units = {"energy_raw_eV": "eV", "energy_eV": "eV", "pdos_states_per_eV": "states/eV per selected site set"}
            analysis_selection = {"kind": "pdos", "workspace_id": workspace_id,
                                  "calculation_path": calculation_path, "energy_reference": mode,
                                  "scf_path": scf_path, "spin": spin_selector, "group_by": group_by,
                                  "elements": selected_elements, "atom_indices": selected_indices,
                                  "orbitals": orbital_meta["requested_orbitals"], "e_min": low, "e_max": high}
            coverage = self._coverage_energy(rows, groups=[item["group_id"] for item in groups])
            kind_name = "pdos"

        status = "partial" if warnings else "ok"
        if zero is None:
            status = "unknown"
        analysis = self._analysis_metadata(
            kind_name, reference, analysis_selection, groups, [], rows, coverage,
            "doscar_sum_v1", status, warnings, units,
        )
        return {"status": status, "rows": rows, "units": units, "warnings": warnings,
                "source_files": list(self.sources), "analysis": analysis, "kind": kind_name,
                "fermi_energy_eV": own_fermi}

    @staticmethod
    def _validate_energy_grid(energies: dict[int, float]) -> None:
        if not energies or sorted(energies) != list(range(1, len(energies) + 1)):
            _invalid("The DOS energy grid is incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        ordered = [energies[index] for index in sorted(energies)]
        if any(not math.isfinite(item) for item in ordered) or any(
            right <= left for left, right in zip(ordered, ordered[1:], strict=False)
        ):
            _invalid("The DOS energy grid is not finite and strictly increasing.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")

    @staticmethod
    def _coverage_energy(rows: list[dict[str, Any]], groups: list[str] | None = None) -> dict[str, Any]:
        indices = sorted({row["energy_index"] for row in rows})
        return {"energy_index_first": indices[0] if indices else None,
                "energy_index_last": indices[-1] if indices else None,
                "energy_index_count": len(indices),
                "group_ids": groups or [],
                "spin_channels": list(dict.fromkeys(row["spin"] for row in rows)),
                "row_count": len(rows)}

    def _analysis_metadata(
        self, kind: str, reference: dict[str, Any], selection: dict[str, Any], groups: list[dict[str, Any]],
        segments: list[dict[str, Any]], rows: list[dict[str, Any]], coverage: dict[str, Any],
        method: str, status: str, warnings: list[str], units: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        identity = {"ids": sorted(self.dataset_ids), "kind": kind, "selection": selection,
                    "reference": reference.get("mode"), "reference_eV": reference.get("value_eV")}
        dataset_id = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False,
                                                separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
        default_units = {
            "dos": {"energy_index": "1", "energy_raw_eV": "eV", "energy_eV": "eV", "spin": "1",
                    "dos_states_per_eV": "states/eV", "integrated_states": "states"},
            "pdos": {"energy_index": "1", "energy_raw_eV": "eV", "energy_eV": "eV", "group_id": "1",
                     "spin": "1", "pdos_states_per_eV": "states/eV"},
            "bands": {"segment_index": "1", "k_index": "1", "kx": "fractional", "ky": "fractional",
                      "kz": "fractional", "distance_inv_A": "1/angstrom", "k_weight": "dimensionless",
                      "band_index": "1", "spin": "1", "energy_raw_eV": "eV", "energy_eV": "eV",
                      "occupation_raw": "raw VASP occupation", "projection_weight": "dimensionless"},
            "d_band_center_summary": {"group_id": "1", "spin": "1", "e_min_eV": "eV", "e_max_eV": "eV",
                                       "integral_states": "states", "moment_eV_states": "eV·states",
                                       "center_eV": "eV", "reason": "1"},
            "band_gap": {"energy_eV": "eV", "gap_eV": "eV"},
        }
        normalization = {
            "dos": "doscar_cells_v1", "pdos": "doscar_selected_sites_sum_v1",
            "bands": "eigenval_unweighted_states_v1", "d_band_center_summary": "doscar_selected_sites_sum_v1",
            "band_gap": "majority_v1",
        }[kind]
        return {
            "analysis_version": "electronic-structure-v1",
            "native_layout_version": "vasp-electronic-native-v1",
            "dataset_id": dataset_id,
            "dataset": kind,
            "workspace_id": selection.get("workspace_id"),
            "calculation_path": selection.get("calculation_path"),
            "energy_reference": reference,
            "selection": selection,
            "units": default_units[kind],
            "normalization": normalization,
            "orbital_layout": sorted({orbital for group in groups for orbital in group.get("orbitals", [])}),
            "spin_channels": coverage.get("spin_channels", []),
            "groups": groups,
            "segments": segments,
            "method": method,
            "tolerances": {"numeric_abs": 1e-12, "numeric_rel": 1e-12,
                           "energy_degeneracy_eV": 1e-5, "k_degeneracy_fractional": 1e-6},
            "row_coverage": coverage,
            "scientific_status": status,
            "reasons": list(warnings),
            "row_count": len(rows),
        }

    @staticmethod
    def _cache_key(command: str, params: dict[str, Any]) -> str:
        ignored = {"offset", "limit", "expected_id", "dataset_id"}
        body = {key: value for key, value in params.items() if key not in ignored}
        return command + ":" + hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    def _load_or_compute(self, command: str, params: dict[str, Any]) -> dict[str, Any]:
        key = self._cache_key(command, params)
        cached = self.cache.get(key)
        if type(cached) is dict:
            return cached
        self.sources = []
        self.dataset_ids = []
        if command == "dos":
            computed = self._compute_dos(params)
        elif command == "d_band_center":
            computed = self._compute_d_band_center(params)
        elif command in {"bands", "band_gap"}:
            computed = self._compute_bands(params, gap_only=command == "band_gap")
        else:
            _invalid("Unknown electronic analysis command.", code=ErrorCode.INTERNAL_ERROR)
        payload = {key: value for key, value in computed.items() if key != "fermi_energy_eV"}
        size = _json_size(payload)
        if size > MAX_ANALYSIS_CACHE_BYTES:
            _invalid("Electronic analysis output exceeds the call cache budget.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        self.cache[key] = payload
        return payload

    def paged(self, command: str, params: dict[str, Any]) -> ResultEnvelope:
        payload = self._load_or_compute(command, params)
        rows = payload.get("rows")
        if type(rows) is not list:
            _invalid("Electronic analysis produced no rows.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        if not rows:
            analysis = payload.get("analysis")
            dataset_id = analysis.get("dataset_id") if type(analysis) is dict else None
            expected = params.get("expected_id")
            requested = params.get("dataset_id")
            if (command != "d_band_center" or payload.get("status") != "unknown"
                    or params.get("offset", 0) != 0
                    or expected is not None and expected != dataset_id
                    or requested is not None and requested != dataset_id):
                _invalid("Electronic analysis produced no rows.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
            data = {
                "dataset_id": dataset_id, "total_rows": 0, "offset": 0, "returned_rows": 0,
                "next_offset": None, "rows": [], "source_files": payload.get("source_files", []),
                "units": payload.get("units", {}), "analysis": analysis,
            }
            return ResultEnvelope(
                command="electronic_structure.d_band_center", status=Status.UNKNOWN, data=data,
                warnings=payload.get("warnings", []),
            )
        if len(rows) > MAX_ANALYSIS_ROWS:
            _invalid("Electronic analysis row count exceeds its limit.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        analysis = payload.get("analysis")
        dataset_id = analysis.get("dataset_id") if type(analysis) is dict else None
        expected = params.get("expected_id")
        requested = params.get("dataset_id")
        if expected is not None and requested is not None and expected != requested:
            _invalid("expected_id and dataset_id disagree.")
        if expected is not None and expected != dataset_id or requested is not None and requested != dataset_id:
            _invalid("The electronic dataset changed between pages.", code=ErrorCode.CALCULATION_INVALID, reason="source_changed")
        offset, limit = params.get("offset", 0), params.get("limit", 64)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 256 or offset > len(rows):
            _invalid("Electronic page bounds are invalid.")
        page_rows = rows[offset : offset + limit]
        data = {
            "dataset_id": dataset_id, "total_rows": len(rows), "offset": offset,
            "returned_rows": len(page_rows), "next_offset": offset + len(page_rows) if offset + len(page_rows) < len(rows) else None,
            "rows": page_rows, "source_files": payload["source_files"], "units": payload["units"],
            "analysis": payload["analysis"],
        }
        while True:
            result = ResultEnvelope(command=f"electronic_structure.{command}",
                                    status=Status(payload["status"]), data=data, warnings=payload["warnings"])
            if _json_size(result.to_jsonable()) <= PAGE_BYTES:
                return result
            if not page_rows:
                _invalid("Electronic page metadata exceeds its response budget.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
            page_rows = page_rows[:-1]
            data["rows"] = page_rows
            data["returned_rows"] = len(page_rows)
            data["next_offset"] = offset + len(page_rows) if offset + len(page_rows) < len(rows) else None

    def summary(self, params: dict[str, Any]) -> ResultEnvelope:
        payload = self._load_or_compute("band_gap", params)
        analysis = payload["analysis"]
        data = {key: value for key, value in payload.items() if key not in {"rows", "units", "source_files", "warnings"}}
        data["dataset_id"] = analysis["dataset_id"]
        data["analysis"] = analysis
        result = ResultEnvelope(command="electronic_structure.band_gap", status=Status(payload["status"]),
                                data=data, warnings=payload.get("warnings", []))
        if _json_size(result.to_jsonable()) > PAGE_BYTES:
            _invalid("Band-gap summary exceeds its response budget.",
                     code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        return result

    def _compute_d_band_center(self, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("e_min") is None or params.get("e_max") is None:
            _invalid("e_min and e_max are required for d-band-center analysis.")
        e_min, e_max = params["e_min"], params["e_max"]
        if not finite_number(e_min) or not finite_number(e_max) or e_min >= e_max:
            _invalid("The d-band integration window must be finite and e_min < e_max.")
        workspace_id = params["workspace_id"]
        calculation_path = params.get("calculation_path", ".")
        context = self._context(workspace_id, calculation_path)
        dos_summary = self._dos_summary(workspace_id, calculation_path)
        mode = params.get("energy_reference", "calculation_fermi")
        scf_path = params.get("scf_path")
        if (mode == "scf_fermi") != (scf_path is not None):
            _invalid("scf_path must be supplied if and only if energy_reference=scf_fermi.")
        zero, _own_fermi, reference, _scf_context, ref_reason = self._reference(
            workspace_id, calculation_path, mode, scf_path, context, dos_summary,
        )
        analysis_gate_reason = self._analysis_gate_reason(context)
        if analysis_gate_reason:
            return self._empty_unknown(
                "d_band_center_summary", params, reference, analysis_gate_reason,
            )
        if zero is None:
            return self._empty_unknown("d_band_center_summary", params, reference, ref_reason or "missing_reference")
        grid_min = dos_summary.get("emin_eV") - zero
        grid_max = dos_summary.get("emax_eV") - zero
        if e_min < grid_min or e_max > grid_max:
            _invalid("The d-band integration window must lie inside the sampled DOS energy range.")
        if params.get("group_by", "selection") not in {"selection", "element", "atom"}:
            _invalid("d-band group_by must be selection, element, or atom.")
        sites = self._sites(workspace_id, calculation_path)
        selected_sites, selected_elements, selected_indices = self._site_selection(
            sites, params.get("elements"), params.get("atom_indices"),
        )
        available = dos_summary.get("orbitals") if type(dos_summary.get("orbitals")) is list else []
        d_orbitals, missing = expand_orbitals(["d"], available)
        if d_orbitals and dos_summary.get("projection_available") is True:
            spectra, available, _expanded, _orbital_meta = self._projected_spectra(
                workspace_id, calculation_path, sites, selected_sites, dos_summary, ["d"],
            )
        else:
            spectra = {}
            d_orbitals = []
            missing = ["d"]
        spin_selector = params.get("spin", "channels")
        output_spins = self._choose_spins(dos_summary.get("ispin"), spin_selector)
        source_spins = list(SPINS) if spin_selector == "sum" and dos_summary.get("ispin") == 2 else output_spins
        groups = self._groups(params.get("group_by", "selection"), selected_sites, d_orbitals)
        for group in groups:
            group["missing_orbitals"] = missing
        total_rows, _total_page = self._all_pages("vasp.read_doscar", {
            "workspace_id": workspace_id, "calculation_path": calculation_path, "view": "total",
        })
        if len(total_rows) != dos_summary.get("nedos") * dos_summary.get("ispin"):
            _invalid("DOSCAR total-DOS dimensions are inconsistent.",
                     code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        raw_energy: dict[int, float] = {}
        for row in total_rows:
            index, energy = row.get("energy_index"), row.get("energy_raw_eV")
            if type(index) is not int or not finite_number(energy):
                _invalid("DOSCAR total-DOS rows are malformed.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            previous = raw_energy.setdefault(index, float(energy))
            if previous != energy:
                _invalid("DOSCAR spin channels use different energy grids.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        self._validate_energy_grid(raw_energy)
        x_grid = {index: energy - zero for index, energy in raw_energy.items()}
        rows: list[dict[str, Any]] = []
        reasons: list[str] = []
        for group in groups:
            for spin in output_spins:
                if missing:
                    m0 = m1 = None
                    center = None
                    sample_count = interval_count = 0
                    reason = "missing_d_orbitals"
                else:
                    wanted_spins = source_spins if spin == "sum" else [spin]
                    grid_density: list[float] = []
                    missing_point = False
                    for index in sorted(raw_energy):
                        values: list[float] = []
                        for site_index in group["atom_indices"]:
                            site_data = spectra.get(site_index, {})
                            for orbital in d_orbitals:
                                for source_spin in wanted_spins:
                                    value = site_data.get(orbital, {}).get(source_spin, {}).get(index)
                                    if value is None:
                                        missing_point = True
                                    else:
                                        values.append(value)
                        grid_density.append(math.fsum(values))
                    if missing_point:
                        m0 = m1 = center = None
                        sample_count = interval_count = 0
                        reason = "missing_d_orbitals"
                    else:
                        try:
                            m0, m1, sample_count, interval_count, reason = piecewise_linear_moments(
                                [x_grid[index] for index in sorted(raw_energy)], grid_density, float(e_min), float(e_max),
                            )
                        except ValueError:
                            _invalid("The d-band spectrum cannot be integrated on the requested window.",
                                     code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                        if reason == "negative_density":
                            m0 = m1 = None
                        center = None if reason is not None else m1 / m0
                if reason is not None:
                    reasons.append(reason)
                rows.append({
                    "group_id": group["group_id"], "spin": spin,
                    "e_min_eV": float(e_min), "e_max_eV": float(e_max),
                    "integral_states": m0, "moment_eV_states": m1,
                    "center_eV": center, "reason": reason,
                    "sample_count": sample_count, "interval_count": interval_count,
                })
        if len(rows) > 128:
            _invalid("d-band groups exceed 64 groups × 2 spin channels.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        if rows and all(row["center_eV"] is None for row in rows):
            state = "unknown"
        elif any(row["center_eV"] is None for row in rows):
            state = "partial"
        else:
            state = "ok"
        analysis_selection = {"kind": "d_band_center_summary", "workspace_id": workspace_id,
                              "calculation_path": calculation_path, "e_min": float(e_min), "e_max": float(e_max),
                              "energy_reference": mode, "scf_path": scf_path, "spin": spin_selector,
                              "group_by": params.get("group_by", "selection"), "elements": selected_elements,
                              "atom_indices": selected_indices, "orbitals": ["d"]}
        coverage = {"row_count": len(rows), "group_ids": [item["group_id"] for item in groups],
                    "spin_channels": list(dict.fromkeys(row["spin"] for row in rows))}
        warnings = sorted(set(reasons))
        analysis = self._analysis_metadata("d_band_center_summary", reference, analysis_selection, groups, [], rows,
                                           coverage, "piecewise_linear_moments_v1", state, warnings)
        units = {"e_min_eV": "eV", "e_max_eV": "eV", "integral_states": "states",
                 "moment_eV_states": "eV·states", "center_eV": "eV"}
        return {"status": state, "rows": rows, "units": units, "warnings": warnings,
                "source_files": list(self.sources), "analysis": analysis, "kind": "d_band_center_summary"}

    def _empty_unknown(self, kind: str, params: dict[str, Any], reference: dict[str, Any], reason: str) -> dict[str, Any]:
        workspace_id = params["workspace_id"]
        calculation_path = params.get("calculation_path", ".")
        groups = []
        rows = []
        analysis = self._analysis_metadata(kind, reference, {"kind": kind, "workspace_id": workspace_id,
            "calculation_path": calculation_path, "e_min": params.get("e_min"), "e_max": params.get("e_max")},
            groups, [], rows, {"row_count": 0, "group_ids": [], "spin_channels": []},
            "piecewise_linear_moments_v1", "unknown", [reason])
        return {"status": "unknown", "rows": rows, "units": {}, "warnings": [reason],
                "source_files": list(self.sources), "analysis": analysis, "kind": kind}

    def _optional_dos_summary(self, workspace_id: str, calculation_path: str) -> dict[str, Any] | None:
        try:
            return self._dos_summary(workspace_id, calculation_path)
        except WorkbenchError as exc:
            if exc.code == ErrorCode.CALCULATION_INVALID and exc.details.get("reason") == "missing_source":
                return None
            raise

    def _compute_bands(self, params: dict[str, Any], *, gap_only: bool) -> dict[str, Any]:
        workspace_id = params["workspace_id"]
        calculation_path = params.get("calculation_path", ".")
        mode = params.get("energy_reference", "calculation_fermi")
        scf_path = params.get("scf_path")
        if (mode == "scf_fermi") != (scf_path is not None):
            _invalid("scf_path must be supplied if and only if energy_reference=scf_fermi.")
        context = self._context(workspace_id, calculation_path)
        dos_summary = self._optional_dos_summary(workspace_id, calculation_path)
        zero, own_fermi, reference, _scf_context, ref_reason = self._reference(
            workspace_id, calculation_path, mode, scf_path, context, dos_summary,
        )
        eigen_summary = self._eigen_summary(workspace_id, calculation_path)
        ispin = eigen_summary.get("ispin")
        if ispin not in {1, 2} or eigen_summary.get("header_ispin") != ispin:
            _invalid("EIGENVAL spin evidence is inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
        state_rows, state_page = self._all_pages(
            "vasp.read_eigenval", {"workspace_id": workspace_id, "calculation_path": calculation_path,
                                    "view": "states"},
        )
        nkpts, nbands = eigen_summary.get("nkpts"), eigen_summary.get("nbands")
        if type(nkpts) is not int or type(nbands) is not int or len(state_rows) != nkpts * nbands * ispin:
            _invalid("EIGENVAL state dimensions are inconsistent.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
        keys: set[tuple[int, int, str]] = set()
        for row in state_rows:
            key = (row.get("k_index"), row.get("band_index"), row.get("spin"))
            if key in keys:
                _invalid("EIGENVAL contains duplicate state keys.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            keys.add(key)
        expected_spins = {"sum"} if ispin == 1 else set(SPINS)
        expected_keys = {(k, band, spin) for k in range(1, nkpts + 1) for band in range(1, nbands + 1) for spin in expected_spins}
        if keys != expected_keys:
            _invalid("EIGENVAL state coverage is incomplete.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")

        kpath_rows, kpath_page = self._all_pages(
            "vasp.read_electronic_context", {"workspace_id": workspace_id,
                                               "calculation_path": calculation_path, "view": "kpath"},
        )
        if str(kpath_page.get("coordinate_system", "")).casefold() not in {"reciprocal", "reciprocal_lattice"}:
            _invalid("Only reciprocal line-mode KPOINTS is supported for band analysis.",
                     code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
        points_per_segment = kpath_page.get("points_per_segment")
        if type(points_per_segment) is not int or not kpath_rows:
            _invalid("KPOINTS does not provide a supported reciprocal line path.",
                     code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
        lattice = context.get("lattice")
        if type(lattice) is not list:
            _invalid("POSCAR lattice is required for reciprocal distance.",
                     code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        try:
            path_by_k, segments = line_path_rows(state_rows, kpath_rows, points_per_segment, lattice)
        except (KeyError, TypeError, ValueError, OverflowError):
            _invalid("KPOINTS line segments do not match EIGENVAL order or structure.",
                     code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")

        if gap_only:
            try:
                band_data = analyze_band_gap(
                    state_rows, path_by_k, fermi_raw_eV=own_fermi, zero_eV=zero,
                    fermi_tolerance_eV=self._fermi_tolerance(context, dos_summary),
                )
            except (KeyError, TypeError, ValueError, OverflowError):
                _invalid("The sampled band states do not satisfy majority_v1 requirements.",
                         code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
            band_data["smearing_evidence"] = self._smearing_evidence(context)
            analysis_gate_reason = self._analysis_gate_reason(context)
            if analysis_gate_reason:
                self._mark_band_gap_untrusted(band_data, analysis_gate_reason)
            warnings = [f"Band-gap classification is untrusted: {reason}." for reason in band_data.get("reasons", [])]
            if analysis_gate_reason:
                warnings.append(f"Band-gap analysis is untrusted: {analysis_gate_reason}.")
            elif band_data["status"] == "partial":
                warnings.append("Band-edge occupations include thermal tails under majority_v1.")
            elif band_data["status"] == "unknown" and not warnings:
                warnings.append("Band-edge classification is unknown under majority_v1.")
            if ref_reason:
                warnings.append("The requested energy reference is unavailable or uncertain.")
            selection = {"kind": "band_gap", "workspace_id": workspace_id,
                         "calculation_path": calculation_path, "energy_reference": mode,
                         "scf_path": scf_path, "occupation_policy": "majority_v1"}
            metadata = self._analysis_metadata(
                "band_gap", reference, selection, [], segments, [],
                {"row_count": 0, "group_ids": [], "spin_channels": list(expected_spins)},
                "majority_v1", band_data["status"], warnings,
            )
            return {"status": band_data["status"], "rows": [], "units": {"energy_eV": "eV", "gap_eV": "eV"},
                    "warnings": warnings, "source_files": list(self.sources), "analysis": metadata,
                    "kind": "band_gap", "band_gap": band_data, "energy_reference": reference}

        spin_selector = params.get("spin", "channels")
        if spin_selector == "sum":
            _invalid("bands accepts channels, up, or down; spin=sum is not supported.")
        output_spins = self._choose_spins(ispin, spin_selector, allow_sum=False)
        k_first, k_last = params.get("k_first"), params.get("k_last")
        band_first, band_last = params.get("band_first"), params.get("band_last")
        if (k_first is None) != (k_last is None) or (band_first is None) != (band_last is None):
            _invalid("k_first/k_last and band_first/band_last must be supplied in pairs.")
        k_first, k_last = (1, nkpts) if k_first is None else (k_first, k_last)
        band_first, band_last = (1, nbands) if band_first is None else (band_first, band_last)
        if (type(k_first) is not int or type(k_last) is not int or not 1 <= k_first <= k_last <= nkpts
                or type(band_first) is not int or type(band_last) is not int or not 1 <= band_first <= band_last <= nbands):
            _invalid("The selected k-point or band interval is outside the source dimensions.")
        with_projections = params.get("with_projections", False)
        if type(with_projections) is not bool:
            _invalid("with_projections must be a boolean.")
        projection_requested = any(params.get(name) is not None for name in ("elements", "atom_indices", "orbitals"))
        if projection_requested and not with_projections:
            _invalid("Projection selectors require with_projections=true.")
        projection: dict[tuple[int, int, str], float] | None = None
        projection_group: list[dict[str, Any]] = []
        if with_projections:
            sites = self._sites(workspace_id, calculation_path)
            selected_sites, selected_elements, selected_indices = self._site_selection(
                sites, params.get("elements"), params.get("atom_indices"),
            )
            procar_summary = self._call(
                "vasp.read_procar", workspace_id=workspace_id,
                calculation_path=calculation_path, view="summary",
            )
            if (procar_summary.get("nkpts") != nkpts or procar_summary.get("nbands") != nbands
                    or procar_summary.get("nions") != len(sites) or procar_summary.get("ispin") != ispin):
                _invalid("PROCAR and EIGENVAL dimensions or spin layouts differ.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            available_orbitals = procar_summary.get("orbitals")
            if type(available_orbitals) is not list or not available_orbitals:
                _invalid("PROCAR has no usable orbital layout.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
            if params.get("orbitals") is None:
                selected_orbitals = list(available_orbitals)
            else:
                chosen = params["orbitals"]
                if type(chosen) is not list or not 1 <= len(chosen) <= 16 or any(
                    type(item) is not str or canonical_orbital(item) not in ORBITALS for item in chosen
                ):
                    _invalid("Projection orbitals are invalid.")
                try:
                    selected_orbitals, missing_orbitals = expand_orbitals(
                        [canonical_orbital(item) for item in chosen], available_orbitals,
                    )
                except ValueError:
                    _invalid("Projection orbital selectors are duplicated or overlap.")
                if missing_orbitals or not selected_orbitals:
                    _invalid("The requested PROCAR orbital components are unavailable.",
                             code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
            procar_rows, procar_page = self._all_pages(
                "vasp.read_procar", {"workspace_id": workspace_id, "calculation_path": calculation_path,
                                     "view": "weights"},
            )
            nions = len(sites)
            expected_blocks = nkpts * nbands * ispin
            if len(procar_rows) != expected_blocks * (nions + 1):
                _invalid("PROCAR ion and block-total coverage is incomplete.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            eigen_by_key = {(row["k_index"], row["band_index"], row["spin"]): row for row in state_rows}
            ions_by_key: dict[tuple[int, int, str], dict[int, dict[str, Any]]] = {}
            totals_by_key: dict[tuple[int, int, str], dict[str, Any]] = {}
            for row in procar_rows:
                key = (row.get("k_index"), row.get("band_index"), row.get("spin"))
                if key not in eigen_by_key:
                    _invalid("PROCAR state keys do not map to EIGENVAL.",
                             code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                if row.get("row_kind") == "block_total":
                    if key in totals_by_key:
                        _invalid("PROCAR repeats a block total.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    totals_by_key[key] = row
                elif row.get("row_kind") == "ion":
                    ion_index = row.get("site_index")
                    if type(ion_index) is not int or not 1 <= ion_index <= nions:
                        _invalid("PROCAR ion index is invalid.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    bucket = ions_by_key.setdefault(key, {})
                    if ion_index in bucket:
                        _invalid("PROCAR repeats an ion projection.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    bucket[ion_index] = row
                else:
                    _invalid("PROCAR row kind is unsupported.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            if set(totals_by_key) != set(eigen_by_key) or set(ions_by_key) != set(eigen_by_key) or any(
                set(value) != set(range(1, nions + 1)) for value in ions_by_key.values()
            ):
                _invalid("PROCAR state and ion keys do not completely cover EIGENVAL.",
                         code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
            matches: dict[int, bool] = {1: True, 2: ispin == 1}
            for key, eigen in eigen_by_key.items():
                procar = totals_by_key[key]
                for row in [procar, *ions_by_key[key].values()]:
                    for coord_key in ("kx_fractional", "ky_fractional", "kz_fractional"):
                        if abs(float(row[coord_key]) - float(eigen[coord_key])) > 1e-5:
                            _invalid("PROCAR and EIGENVAL k coordinates differ.",
                                     code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    if abs(float(row["k_weight"]) - float(eigen["k_weight"])) > 1e-6:
                        _invalid("PROCAR and EIGENVAL k weights differ.",
                                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    if abs(float(row["energy_eV"]) - float(eigen["energy_eV"])) > 5.1e-7:
                        _invalid("PROCAR and EIGENVAL energies differ.",
                                 code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    procar_occ = float(row["occupation_raw"])
                    eigen_occ = float(eigen["occupation_raw"])
                    matches[1] &= abs(procar_occ - eigen_occ) <= 5.1e-7
                    if ispin == 1:
                        matches[2] &= abs(procar_occ / 2.0 - eigen_occ) <= 5.1e-7
            viable = [scale for scale, matched in matches.items() if matched]
            if len(viable) != 1:
                _invalid("PROCAR occupation normalization is ambiguous or inconsistent.",
                         code=ErrorCode.CALCULATION_INVALID, reason="unsupported_layout")
            projection = {}
            site_elements = {item["site_index"]: item["element"] for item in sites}
            selected_site_indices = {item["site_index"] for item in selected_sites}
            for key in eigen_by_key:
                values: list[float] = []
                for ion_index, row in ions_by_key[key].items():
                    if ion_index not in selected_site_indices:
                        continue
                    orbital_weights = row.get("orbital_weights")
                    if type(orbital_weights) is not dict:
                        _invalid("PROCAR orbital weights are malformed.", code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                    for orbital in selected_orbitals:
                        value = orbital_weights.get(orbital)
                        if not finite_number(value):
                            _invalid("A selected PROCAR orbital component is missing.",
                                     code=ErrorCode.CALCULATION_INVALID, reason="shape_mismatch")
                        values.append(float(value))
                projection[key] = math.fsum(values)
            projection_group = [{
                "group_by": "selection", "group_id": "g0001", "element": None,
                "atom_indices": sorted(selected_site_indices), "orbitals": selected_orbitals,
                "weighting": "ion_projection_sum",
            }]
            # Record a stable element map in selection metadata rather than exposing raw PROCAR rows.
            params["_selected_elements"] = selected_elements
            params["_site_elements"] = site_elements

        if gap_only:
            raise AssertionError("gap_only is handled before projection options")
        output_rows: list[dict[str, Any]] = []
        for row in state_rows:
            if row["k_index"] < k_first or row["k_index"] > k_last or row["band_index"] < band_first or row["band_index"] > band_last or row["spin"] not in output_spins:
                continue
            path = path_by_k[row["k_index"]]
            output_rows.append({
                "segment_index": path["segment_index"], "k_index": row["k_index"],
                "kx": row["kx_fractional"], "ky": row["ky_fractional"], "kz": row["kz_fractional"],
                "distance_inv_A": path["distance_inv_A"], "k_weight": row["k_weight"],
                "band_index": row["band_index"], "spin": row["spin"],
                "energy_raw_eV": row["energy_eV"],
                "energy_eV": None if zero is None else row["energy_eV"] - zero,
                "occupation_raw": row["occupation_raw"],
                "projection_weight": None if projection is None else projection[(row["k_index"], row["band_index"], row["spin"])],
            })
        if not output_rows:
            _invalid("The requested band ranges contain no states.", code=ErrorCode.CALCULATION_INVALID, reason="missing_source")
        if len(output_rows) > MAX_ANALYSIS_ROWS:
            _invalid("The selected band rows exceed the analysis limit.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        warnings = []
        status = "ok"
        if zero is None:
            status = "unknown"
            warnings.append("The requested energy reference is unavailable or uncertain; shifted energies are null.")
        selection = {"kind": "bands", "workspace_id": workspace_id, "calculation_path": calculation_path,
                     "energy_reference": mode, "scf_path": scf_path, "spin": spin_selector,
                     "with_projections": with_projections, "k_first": k_first, "k_last": k_last,
                     "band_first": band_first, "band_last": band_last,
                     "elements": params.get("_selected_elements", params.get("elements")),
                     "atom_indices": params.get("atom_indices"), "orbitals": params.get("orbitals")}
        coverage_segments = []
        for segment in segments:
            first = max(segment["k_first"], k_first)
            last = min(segment["k_last"], k_last)
            if first <= last:
                coverage_segments.append({"segment_index": segment["segment_index"],
                                          "k_first": first, "k_last": last,
                                          "band_first": band_first, "band_last": band_last})
        coverage = {"row_count": len(output_rows), "group_ids": [item["group_id"] for item in projection_group],
                    "spin_channels": output_spins, "band_first": band_first, "band_last": band_last,
                    "segment_ranges": coverage_segments}
        units = {"kx": "fractional", "ky": "fractional", "kz": "fractional",
                 "distance_inv_A": "1/angstrom", "energy_raw_eV": "eV", "energy_eV": "eV",
                 "k_weight": "dimensionless", "occupation_raw": "raw VASP occupation",
                 "projection_weight": "dimensionless"}
        metadata = self._analysis_metadata("bands", reference, selection, projection_group, segments,
                                           output_rows, coverage, "procar_projection_v1" if with_projections else "eigenval_line_path_v1",
                                           status, warnings)
        return {"status": status, "rows": output_rows, "units": units, "warnings": warnings,
                "source_files": list(self.sources), "analysis": metadata, "kind": "bands"}
