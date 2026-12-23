"""Dataset export service with manifest-last publication."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.runtime import WORKBENCH_VERSION
from ...core.security import canonical_path, is_within
from .dataset_format import SERIES_COLUMNS, normalize_series
from .electronic import ANALYSIS_COMMANDS, DATASET_INPUTS, ELECTRONIC_COLUMNS
from .extxyz import EXTXYZ_COLUMNS, EXTXYZ_DATASET_KIND, EXTXYZ_FORMAT, collect_extxyz
from .manifest import bounded_file_identity, validate_manifest_file, validate_source_records
from .publication import PublicationOutcome, publish_dataset, publish_extxyz
from .table_columns import PW_NAMES, TABLE_COLUMNS
from .table_pages import collect_table


@dataclass
class ServiceResult:
    status: Status
    data: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-._")
    return cleaned or "root"


def _default_output_path(workspace_id: str, calculation_path: str, series_name: str, fmt: str) -> str:
    return f"exports/{_slug(workspace_id)}/{_slug(calculation_path or 'root')}/{series_name}.{fmt}"


class DataExportService:
    def __init__(self, context: PluginContext) -> None:
        self.context = context

    def _vasp_series(
        self, workspace_id: str, calculation_path: str, series_name: str
    ) -> tuple[dict[str, Any], list[str], Status]:
        result = self.context.call(
            "vasp.extract_series",
            workspace_id=workspace_id,
            calculation_path=calculation_path,
            series_name=series_name,
        )
        if isinstance(result, ResultEnvelope):
            if result.status in {Status.INVALID, Status.ERROR}:
                first = result.errors[0] if result.errors else None
                raise WorkbenchError(
                    first.code if first else ErrorCode.INTERNAL_ERROR,
                    first.message if first else "The VASP series could not be extracted.",
                )
            if result.status == Status.UNKNOWN or type(result.data) is not dict:
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The requested series has no data.")
            return result.data, list(result.warnings), result.status
        if type(result) is not dict:
            raise WorkbenchError(ErrorCode.INTERNAL_ERROR, "Unexpected VASP series response.")
        return result, [], Status.OK

    def _recheck_sources(self, workspace_id: str, records) -> None:
        for record in records:
            path = self.context.workspaces.resolve(
                workspace_id,
                record.relative_path,
                must_exist=True,
                must_be_file=True,
            )
            try:
                limit = min(record.size_bytes, self.context.config.security.max_file_size_bytes)
                size, digest = bounded_file_identity(path, limit)
                resolved = self.context.workspaces.resolve(workspace_id, record.relative_path, must_be_file=True)
            except (OSError, WorkbenchError):
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "A declared source file changed or is unavailable.") from None
            if resolved != path or size != record.size_bytes or digest != record.sha256:
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "A declared source file changed or is unavailable.")

    def export(
        self,
        *,
        workspace_id: str,
        calculation_path: str,
        series_name: str,
        fmt: str,
        output_path: str | None,
    ) -> ServiceResult:
        if type(series_name) is not str or series_name not in SERIES_COLUMNS:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown series name.")
        if type(fmt) is not str or fmt not in {"csv", "json"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown export format.")
        payload, warnings, upstream_status = self._vasp_series(workspace_id, calculation_path, series_name)
        series = payload.get("series")
        rows, assumptions = normalize_series(series_name, series)
        if type(warnings) is not list or any(type(item) is not str or len(item) > 4000 for item in warnings):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "The VASP series warnings are invalid.")
        records = validate_source_records(payload.get("source_files"))
        self._recheck_sources(workspace_id, records)

        relative_output = output_path if output_path is not None else _default_output_path(
            workspace_id, calculation_path, series_name, fmt
        )
        self._reject_raw_calculation_target(workspace_id, calculation_path, None, relative_output)
        status = Status.PARTIAL if warnings or upstream_status == Status.PARTIAL else Status.OK

        def recheck_sources() -> None:
            self._recheck_sources(workspace_id, records)
            self._reject_raw_calculation_target(workspace_id, calculation_path, None, relative_output)

        outcome: PublicationOutcome = publish_dataset(
            output_root=self.context.config.security.output_root,
            data_relative_path=relative_output,
            fmt=fmt,
            series_name=series_name,
            rows=rows,
            columns=SERIES_COLUMNS[series_name],
            status=status,
            sources=records,
            assumptions=assumptions,
            warnings=warnings,
            workbench_version=WORKBENCH_VERSION,
            recheck_sources=recheck_sources,
            max_file_size_bytes=self.context.config.security.max_file_size_bytes,
        )
        returned_warnings = list(warnings)
        if outcome.cleanup_outcome != "cleaned":
            returned_warnings.append("The export was verified; safe staging remnants were retained.")
        return ServiceResult(
            status=status,
            data={
                "workspace_id": workspace_id,
                "calculation_path": calculation_path,
                "series_name": series_name,
                "format": fmt,
                "row_count": outcome.row_count,
                "columns": [column.model_dump(mode="json") for column in SERIES_COLUMNS[series_name]],
                "output_path": outcome.data_relative_path,
                "output_sha256": outcome.data_sha256,
                "manifest_path": outcome.manifest_relative_path,
                "manifest_sha256": outcome.manifest_sha256,
                "verification": {
                    "status": "ok",
                    "rows_read_back": outcome.row_count,
                    "values_match": True,
                    "publication_state": "committed",
                },
                "publication": {
                    "operation_id": outcome.operation_id,
                    "protocol": "manifest-last-no-replace-v1",
                    "state": "committed",
                    "cleanup_outcome": outcome.cleanup_outcome,
                    "residuals": outcome.residuals,
                },
                "manifest": outcome.manifest,
            },
            warnings=returned_warnings,
        )

    def validate_manifest(self, manifest_path: str) -> ServiceResult:
        output_root = self.context.config.security.output_root
        outcome = validate_manifest_file(
            output_root,
            manifest_path,
            max_file_size_bytes=self.context.config.security.max_file_size_bytes,
        )
        return ServiceResult(status=outcome.status, data=outcome.data, warnings=outcome.warnings)

    def export_electronic(
        self,
        *,
        workspace_id: str,
        calculation_path: str,
        dataset: str,
        fmt: str,
        output_path: str | None,
        analysis_params: dict[str, Any],
    ) -> ServiceResult:
        if dataset not in DATASET_INPUTS or fmt not in {"csv", "json"}:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown electronic dataset or format.")
        command_name = ANALYSIS_COMMANDS[dataset]
        allowed_fields = {
            "dos": {"energy_reference", "scf_path", "spin", "e_min", "e_max"},
            "pdos": {"energy_reference", "scf_path", "spin", "e_min", "e_max", "elements", "atom_indices", "orbitals", "group_by"},
            "bands": {"energy_reference", "scf_path", "spin", "with_projections", "k_first", "k_last", "band_first", "band_last", "elements", "atom_indices", "orbitals"},
            "d_band_center_summary": {"energy_reference", "scf_path", "e_min", "e_max", "elements", "atom_indices", "spin", "group_by"},
        }[dataset]
        if set(analysis_params) - allowed_fields:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Parameters unrelated to the selected electronic dataset were supplied.")
        if dataset in {"dos", "pdos"}:
            command_params = {"kind": dataset}
        else:
            command_params = {}
        command_params.update(analysis_params)
        analysis_limit = 128 if dataset == "d_band_center_summary" else 1024 if dataset in {"dos", "pdos"} else 256
        command_params.update({"workspace_id": workspace_id, "calculation_path": calculation_path,
                               "offset": 0, "limit": analysis_limit})
        try:
            first = self.context.call(command_name, **command_params)
        except WorkbenchError as exc:
            if exc.code in {ErrorCode.COMMAND_UNKNOWN, ErrorCode.PLUGIN_DISABLED, ErrorCode.PLUGIN_NOT_FOUND}:
                raise WorkbenchError(ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                                     "Enable the electronic_structure plugin before exporting electronic data.") from None
            raise
        if not isinstance(first, ResultEnvelope):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic analysis returned an unexpected response.")
        if first.status in {Status.INVALID, Status.ERROR}:
            error = first.errors[0] if first.errors else None
            if error and error.code in {ErrorCode.COMMAND_UNKNOWN, ErrorCode.PLUGIN_DISABLED, ErrorCode.PLUGIN_NOT_FOUND}:
                raise WorkbenchError(ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                                     "Enable the electronic_structure plugin before exporting electronic data.") from None
            raise WorkbenchError(error.code if error else ErrorCode.CALCULATION_INVALID,
                                 error.message if error else "Electronic analysis failed.",
                                 details=error.details if error else {})
        if first.status == Status.UNKNOWN:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID,
                                 "The requested electronic dataset has no complete reference or usable values.",
                                 details={"reason": "missing_source"})
        if type(first.data) is not dict:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic analysis returned malformed data.")

        first_data = first.data
        dataset_id = first_data.get("dataset_id")
        total_rows = first_data.get("total_rows")
        page_rows = first_data.get("rows")
        analysis = first_data.get("analysis")
        if (type(dataset_id) is not str or re.fullmatch(r"[0-9a-f]{64}", dataset_id) is None
                or type(total_rows) is not int or total_rows <= 0 or total_rows > 50_000
                or type(page_rows) is not list or type(analysis) is not dict):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID,
                                 "Electronic output exceeds its row budget or has malformed metadata.",
                                 details={"reason": "record_limit" if type(total_rows) is int and total_rows > 50_000 else "shape_mismatch"})
        if analysis.get("dataset_id") != dataset_id or analysis.get("row_count") != total_rows:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic analysis identity or row count differs.",
                                 details={"reason": "shape_mismatch"})
        rows = list(page_rows)
        if len(rows) > total_rows:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic page exceeds declared coverage.",
                                 details={"reason": "shape_mismatch"})
        sources_value = first_data.get("source_files")
        records = validate_source_records(sources_value)
        warnings = list(first.warnings)
        offset = len(page_rows)
        total_buffer = sum(len(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")) for row in rows)
        max_data_bytes = min(16 * 1024 * 1024, self.context.config.security.max_file_size_bytes)
        while offset < total_rows:
            page_params = {**command_params, "offset": offset, "expected_id": dataset_id}
            try:
                page = self.context.call(command_name, **page_params)
            except WorkbenchError as exc:
                raise exc
            if not isinstance(page, ResultEnvelope) or page.status in {Status.INVALID, Status.ERROR} or type(page.data) is not dict:
                error = page.errors[0] if isinstance(page, ResultEnvelope) and page.errors else None
                raise WorkbenchError(error.code if error else ErrorCode.CALCULATION_INVALID,
                                     error.message if error else "Electronic page retrieval failed.",
                                     details=error.details if error else {})
            data = page.data
            current_rows = data.get("rows")
            if (data.get("dataset_id") != dataset_id or data.get("total_rows") != total_rows
                    or data.get("analysis") != analysis or data.get("source_files") != sources_value
                    or data.get("offset") != offset or type(current_rows) is not list or not current_rows
                    or data.get("returned_rows") != len(current_rows)):
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic pages changed or are incomplete.",
                                     details={"reason": "source_changed"})
            if len(rows) + len(current_rows) > 50_000:
                raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic export exceeds its row budget.",
                                     details={"reason": "record_limit"})
            page_bytes = sum(len(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")) for row in current_rows)
            total_buffer += page_bytes
            if total_buffer > max_data_bytes:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Electronic rows exceed the data-file budget.")
            rows.extend(current_rows)
            offset += len(current_rows)
            warnings.extend(page.warnings)
        if len(rows) != total_rows:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic pages do not cover the declared dataset.",
                                 details={"reason": "shape_mismatch"})
        if dataset == "d_band_center_summary":
            export_rows = [{key: row[key] for key in (
                "group_id", "spin", "e_min_eV", "e_max_eV", "integral_states", "moment_eV_states", "center_eV", "reason",
            )} for row in rows]
        else:
            export_rows = rows
        if not any(row.get("energy_eV") is not None for row in rows if "energy_eV" in row) and dataset != "d_band_center_summary":
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "No resolved energy coordinate is available for export.",
                                 details={"reason": "missing_source"})
        if dataset == "d_band_center_summary" and all(row["center_eV"] is None for row in export_rows):
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "No valid d-band center is available for export.",
                                 details={"reason": "missing_source"})
        self._recheck_sources(workspace_id, records)
        relative_output = output_path if output_path is not None else _default_output_path(
            workspace_id, calculation_path, dataset, fmt,
        )
        scf_path = analysis_params.get("scf_path")
        self._reject_raw_calculation_target(workspace_id, calculation_path, scf_path, relative_output)
        upstream_status = Status.PARTIAL if first.status == Status.PARTIAL or warnings else Status.OK
        if analysis.get("scientific_status") == "partial":
            upstream_status = Status.PARTIAL
        if analysis.get("scientific_status") != upstream_status.value and analysis.get("scientific_status") not in {"ok", "partial"}:
            raise WorkbenchError(ErrorCode.CALCULATION_INVALID, "Electronic status cannot be published.")

        def recheck_sources() -> None:
            self._recheck_sources(workspace_id, records)
            self._reject_raw_calculation_target(workspace_id, calculation_path, scf_path, relative_output)

        outcome: PublicationOutcome = publish_dataset(
            output_root=self.context.config.security.output_root,
            data_relative_path=relative_output,
            fmt=fmt,
            series_name=DATASET_INPUTS[dataset],
            rows=export_rows,
            columns=ELECTRONIC_COLUMNS[DATASET_INPUTS[dataset]],
            status=upstream_status,
            sources=records,
            assumptions=[analysis.get("method", "")],
            warnings=list(dict.fromkeys(warnings)),
            workbench_version=WORKBENCH_VERSION,
            recheck_sources=recheck_sources,
            analysis=analysis,
            max_file_size_bytes=self.context.config.security.max_file_size_bytes,
        )
        result_warnings = list(dict.fromkeys(warnings))
        if outcome.cleanup_outcome != "cleaned":
            result_warnings.append("The export was verified; safe staging remnants were retained.")
        return ServiceResult(
            status=upstream_status,
            data={
                "workspace_id": workspace_id,
                "calculation_path": calculation_path,
                "dataset": dataset,
                "format": fmt,
                "row_count": outcome.row_count,
                "columns": [column.model_dump(mode="json") for column in ELECTRONIC_COLUMNS[DATASET_INPUTS[dataset]]],
                "output_path": outcome.data_relative_path,
                "output_sha256": outcome.data_sha256,
                "manifest_path": outcome.manifest_relative_path,
                "manifest_sha256": outcome.manifest_sha256,
                "verification": {"status": "ok", "rows_read_back": outcome.row_count,
                                 "values_match": True, "publication_state": "committed"},
                "publication": {"operation_id": outcome.operation_id, "protocol": "manifest-last-no-replace-v1",
                                "state": "committed", "cleanup_outcome": outcome.cleanup_outcome,
                                "residuals": outcome.residuals},
                "manifest": outcome.manifest,
            },
            warnings=result_warnings,
        )

    def export_table(self, params: dict[str, Any]) -> ServiceResult:
        workspace, directory = params["workspace_id"], params["calculation_path"]
        dataset, fmt = params["dataset"], params["format"]
        common = {"workspace_id", "calculation_path", "dataset", "format", "output_path"}
        options = {k: v for k, v in params.items() if k not in common}
        table = collect_table(self.context, dataset, workspace, directory, options)
        output = params.get("output_path") or _default_output_path(workspace, directory, dataset, fmt)
        columns = TABLE_COLUMNS[table.name]

        def recheck() -> None:
            self._recheck_sources(workspace, table.sources)
            self._reject_raw_calculation_target(workspace, directory, None, output)

        recheck()
        result = publish_dataset(
            output_root=self.context.output_root, data_relative_path=output, fmt=fmt, series_name=table.name,
            rows=table.rows, columns=columns, status=table.status, sources=table.sources,
            assumptions=["Selected public records only. File verification does not establish scientific validity."],
            warnings=table.warnings, workbench_version=WORKBENCH_VERSION, recheck_sources=recheck,
            analysis=table.evidence, max_file_size_bytes=self.context.config.security.max_file_size_bytes,
        )
        warnings = list(table.warnings)
        if result.cleanup_outcome != "cleaned":
            warnings.append("The export was verified. Safe staging remnants were retained.")
        return ServiceResult(
            status=table.status,
            data={
                "workspace_id": workspace, "calculation_path": directory, "dataset": dataset, "format": fmt,
                "row_count": result.row_count, "columns": [c.model_dump(mode="json") for c in columns],
                "output_path": result.data_relative_path, "output_sha256": result.data_sha256,
                "manifest_path": result.manifest_relative_path, "manifest_sha256": result.manifest_sha256,
                "verification": {"status": "ok", "rows_read_back": result.row_count, "values_match": True,
                                 "publication_state": "committed"},
                "publication": {"operation_id": result.operation_id, "protocol": "manifest-last-no-replace-v1",
                                "state": "committed", "cleanup_outcome": result.cleanup_outcome,
                                "residuals": result.residuals},
                "manifest": result.manifest,
            },
            warnings=warnings,
        )

    def export_extxyz(self, params: dict[str, Any]) -> ServiceResult:
        workspace = params["workspace_id"]
        directory = params.get("calculation_path", ".")
        collection = collect_extxyz(self.context, params)
        output = params.get("output_path") or _default_output_path(workspace, directory, "ionic_frames", EXTXYZ_FORMAT)

        def recheck() -> None:
            self._recheck_sources(workspace, collection.sources)
            self._reject_raw_calculation_target(workspace, directory, None, output)

        recheck()
        result = publish_extxyz(
            output_root=self.context.output_root,
            data_relative_path=output,
            frames=collection.frames,
            evidence=collection.evidence,
            status=collection.status,
            sources=collection.sources,
            assumptions=[
                "Frames read exclusively via vasp.read_ionic_frames (OUTCAR only); no implicit energy fallback.",
                "Stress converted from VASP in kB to ASE/MACE eV/A^3 via (-0.1 / 160.2176634).",
                "File verification and curation gates do not establish MLIP training suitability or scientific accuracy.",
            ],
            warnings=collection.warnings,
            workbench_version=WORKBENCH_VERSION,
            recheck_sources=recheck,
            max_file_size_bytes=self.context.config.security.max_file_size_bytes,
        )
        warnings = list(collection.warnings)
        if result.cleanup_outcome != "cleaned":
            warnings.append("The export was verified. Safe staging remnants were retained.")
        ev = collection.evidence
        return ServiceResult(
            status=collection.status,
            data={
                "workspace_id": workspace,
                "calculation_path": directory,
                "dataset_kind": EXTXYZ_DATASET_KIND,
                "format": EXTXYZ_FORMAT,
                "frame_count": ev.kept_frame_count,
                "selected_frame_count": ev.selected_frame_count,
                "rejected_frame_count": ev.rejected_frame_count,
                "rejection_counts": dict(ev.rejection_counts),
                "frames_with_stress": ev.frames_with_stress,
                "atom_count": ev.atom_count,
                "columns": [column.model_dump(mode="json") for column in EXTXYZ_COLUMNS],
                "output_path": result.data_relative_path,
                "output_sha256": result.data_sha256,
                "manifest_path": result.manifest_relative_path,
                "manifest_sha256": result.manifest_sha256,
                "verification": {
                    "status": "ok",
                    "rows_read_back": result.row_count,
                    "values_match": True,
                    "publication_state": "committed",
                },
                "publication": {
                    "operation_id": result.operation_id,
                    "protocol": "manifest-last-no-replace-v1",
                    "state": "committed",
                    "cleanup_outcome": result.cleanup_outcome,
                    "residuals": result.residuals,
                },
                "manifest": result.manifest,
            },
            warnings=warnings,
        )

    def _reject_raw_calculation_target(
        self, workspace_id: str, calculation_path: str, scf_path: Any, output_path: str,
    ) -> None:
        protected_directories: list[Path] = []
        for relative in (calculation_path, scf_path):
            if relative is None:
                continue
            if type(relative) is not str:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Calculation paths must be relative strings.")
            protected_directories.append(self.context.workspaces.resolve(
                workspace_id, relative, must_exist=True, must_be_dir=True, allow_root=True,
            ))
        root = canonical_path(self.context.config.security.output_root)
        relative = Path(output_path.replace("\\", "/"))
        target = canonical_path(root / relative)
        if any(is_within(raw, target) for raw in protected_directories):
            raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE,
                                 "Export targets cannot be inside a raw calculation directory.")

        containing_roots = [
            root for workspace in self.context.workspaces.list(include_roots=True)
            if workspace.root is not None and is_within(root := canonical_path(Path(workspace.root)), target)
        ]
        if not containing_roots:
            return
        workspace_root = min(containing_roots, key=lambda root: len(root.parts))

        markers = (
            "INCAR", "POSCAR", "CONTCAR", "KPOINTS", "POTCAR", "OUTCAR", "OSZICAR",
            "vasprun.xml", "DOSCAR", "EIGENVAL", "PROCAR", "WAVECAR", "CHGCAR", "CHG",
            "LOCPOT", "XDATCAR", "IBZKPT", "ACF.dat",
            *PW_NAMES,
        )
        current = target if target.is_dir() else target.parent
        while is_within(workspace_root, current):
            for marker in markers:
                try:
                    (current / marker).lstat()
                except FileNotFoundError:
                    continue
                except OSError:
                    raise WorkbenchError(
                        ErrorCode.PATH_OUTSIDE_WORKSPACE,
                        "Could not verify that an export target is outside raw calculation data.",
                    ) from None
                raise WorkbenchError(
                    ErrorCode.PATH_OUTSIDE_WORKSPACE,
                    "Export targets cannot be inside a raw calculation archive.",
                )
            if current == workspace_root:
                break
            current = current.parent
