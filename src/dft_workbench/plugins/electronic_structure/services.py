"""Orchestration for the public VASP electronic-data commands."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import collect_pages, pack_bounded_count
from .band_analysis import compute_bands
from .dos_analysis import (
    choose_spins,
    compute_d_band_center,
    compute_dos,
    coverage_energy,
    energy_window,
    groups_for_selection,
    load_projected_spectra,
    shift_rows,
    site_selection,
    validate_energy_grid,
)
from .reference import (
    _PARAMETER_KEYS,
    ORBITALS,
    SPINS,
    _invalid,
    analysis_gate_reason,
    context_parameters,
    evaluate_scf_gate,
    fermi_tolerance,
    mark_band_gap_untrusted,
    resolve_energy_reference,
    resolve_fermi,
    smearing_evidence,
)

PAGE_BYTES = 192 * 1024
MAX_ANALYSIS_ROWS = 200_000
MAX_ANALYSIS_CACHE_BYTES = 32 * 1024 * 1024
MAX_EXPORT_ROWS = 50_000

__all__ = [
    "ElectronicStructureService",
    "MAX_ANALYSIS_CACHE_BYTES",
    "MAX_ANALYSIS_ROWS",
    "MAX_EXPORT_ROWS",
    "ORBITALS",
    "PAGE_BYTES",
    "SPINS",
    "_PARAMETER_KEYS",
    "_invalid",
]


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
        limit = 1024 if command == "vasp.read_doscar" else 256
        owner = self

        class _Caller:
            @staticmethod
            def call(cmd: str, **kw: Any) -> dict[str, Any]:
                return owner._call(cmd, **kw)

        def page_error(reason: str) -> WorkbenchError:
            msg = (
                "Electronic source rows exceed the analysis limit."
                if reason == "record_limit"
                else "VASP electronic pages are incomplete or inconsistent."
            )
            return WorkbenchError(ErrorCode.CALCULATION_INVALID, msg, details={"reason": reason})

        collected, first = collect_pages(
            _Caller(),
            command,
            params,
            limit=limit,
            max_rows=MAX_ANALYSIS_ROWS,
            header_keys=("source_files", "units"),
            page_error=page_error,
        )
        return collected, first.data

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

    _context_parameters = staticmethod(context_parameters)
    _analysis_gate_reason = staticmethod(analysis_gate_reason)
    _smearing_evidence = staticmethod(smearing_evidence)
    _fermi_tolerance = staticmethod(fermi_tolerance)
    _mark_band_gap_untrusted = staticmethod(mark_band_gap_untrusted)
    _fermi = staticmethod(resolve_fermi)
    _choose_spins = staticmethod(choose_spins)
    _shift_rows = staticmethod(shift_rows)
    _energy_window = staticmethod(energy_window)
    _groups = staticmethod(groups_for_selection)
    _validate_energy_grid = staticmethod(validate_energy_grid)
    _coverage_energy = staticmethod(coverage_energy)

    def _reference(
        self, workspace_id: str, calculation_path: str, mode: str, scf_path: str | None,
        context: dict[str, Any], dos: dict[str, Any] | None,
    ) -> tuple[float | None, float | None, dict[str, Any], dict[str, Any] | None, str | None]:
        return resolve_energy_reference(self, workspace_id, calculation_path, mode, scf_path, context, dos)

    def _scf_gate(
        self, workspace_id: str, calculation_path: str, context: dict[str, Any], dos: dict[str, Any] | None,
        scf_path: str, scf_context: dict[str, Any], scf_dos: dict[str, Any] | None,
    ) -> tuple[bool | None, str | None]:
        return evaluate_scf_gate(self, workspace_id, calculation_path, context, dos, scf_path, scf_context, scf_dos)

    def _site_selection(
        self, sites: list[dict[str, Any]], elements: Any, atom_indices: Any,
    ) -> tuple[list[dict[str, Any]], list[str], list[int]]:
        return site_selection(sites, elements, atom_indices)

    def _projected_spectra(
        self, workspace_id: str, calculation_path: str, sites: list[dict[str, Any]], selected_sites: list[dict[str, Any]],
        dos_summary: dict[str, Any], requested_orbitals: Any,
    ) -> tuple[dict[int, dict[str, dict[str, dict[int, float]]]], list[str], list[str], dict[str, Any]]:
        return load_projected_spectra(self, workspace_id, calculation_path, sites, selected_sites, dos_summary, requested_orbitals)

    def _compute_dos(self, params: dict[str, Any]) -> dict[str, Any]:
        return compute_dos(self, params)

    def _compute_d_band_center(self, params: dict[str, Any]) -> dict[str, Any]:
        return compute_d_band_center(self, params)

    def _compute_bands(self, params: dict[str, Any], *, gap_only: bool) -> dict[str, Any]:
        return compute_bands(self, params, gap_only=gap_only)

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

    def _empty_unknown(self, kind: str, params: dict[str, Any], reference: dict[str, Any], reason: str) -> dict[str, Any]:
        workspace_id = params["workspace_id"]
        calculation_path = params.get("calculation_path", ".")
        groups: list[dict[str, Any]] = []
        rows: list[dict[str, Any]] = []
        analysis = self._analysis_metadata(
            kind,
            reference,
            {"kind": kind, "workspace_id": workspace_id, "calculation_path": calculation_path,
             "e_min": params.get("e_min"), "e_max": params.get("e_max")},
            groups, [], rows, {"row_count": 0, "group_ids": [], "spin_channels": []},
            "piecewise_linear_moments_v1", "unknown", [reason],
        )
        return {"status": "unknown", "rows": rows, "units": {}, "warnings": [reason],
                "source_files": list(self.sources), "analysis": analysis, "kind": kind}

    def _optional_dos_summary(self, workspace_id: str, calculation_path: str) -> dict[str, Any] | None:
        try:
            return self._dos_summary(workspace_id, calculation_path)
        except WorkbenchError as exc:
            if exc.code == ErrorCode.CALCULATION_INVALID and exc.details.get("reason") == "missing_source":
                return None
            raise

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
        max_limit = 1024 if command == "dos" else 256
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= max_limit or offset > len(rows):
            _invalid("Electronic page bounds are invalid.")
        page_rows = rows[offset : offset + limit]
        base_data = {
            "dataset_id": dataset_id,
            "total_rows": len(rows),
            "offset": offset,
            "source_files": payload["source_files"],
            "units": payload["units"],
            "analysis": payload["analysis"],
        }
        status = Status(payload["status"])
        warnings = payload["warnings"]
        envelopes: dict[int, ResultEnvelope] = {}

        def build(count: int) -> ResultEnvelope:
            cached = envelopes.get(count)
            if cached is not None:
                return cached
            selected = page_rows[:count]
            envelope = ResultEnvelope(
                command=f"electronic_structure.{command}",
                status=status,
                data={
                    **base_data,
                    "returned_rows": len(selected),
                    "next_offset": offset + len(selected) if offset + len(selected) < len(rows) else None,
                    "rows": selected,
                },
                warnings=warnings,
            )
            envelopes[count] = envelope
            return envelope

        def measure(count: int) -> int:
            return _json_size(build(count).to_jsonable())

        if not page_rows:
            envelope = build(0)
            if measure(0) > PAGE_BYTES:
                _invalid("Electronic page metadata exceeds its response budget.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
            return envelope
        fitted = pack_bounded_count(measure, len(page_rows), PAGE_BYTES)
        if fitted == 0:
            _invalid("Electronic page metadata exceeds its response budget.", code=ErrorCode.CALCULATION_INVALID, reason="record_limit")
        return build(fitted)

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
