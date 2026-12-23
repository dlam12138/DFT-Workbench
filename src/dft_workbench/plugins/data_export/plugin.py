"""Dataset export plugin: CSV/JSON plus a verifiable manifest."""

from __future__ import annotations

from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope
from ...core.registry import CommandRegistry
from .services import DataExportService, ServiceResult


def _result(command: str, result: ServiceResult) -> ResultEnvelope:
    return ResultEnvelope(
        command=command,
        status=result.status,
        data=result.data,
        warnings=result.warnings,
    )


def export_dataset(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = DataExportService(context)
    return _result(
        "data_export.export",
        service.export(
            workspace_id=params["workspace_id"],
            calculation_path=params.get("calculation_path", "."),
            series_name=params["series_name"],
            fmt=params["format"],
            output_path=params.get("output_path"),
        ),
    )


def export_electronic(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = DataExportService(context)
    common = {"workspace_id", "calculation_path", "dataset", "format", "output_path"}
    return _result(
        "data_export.export_electronic",
        service.export_electronic(
            workspace_id=params["workspace_id"],
            calculation_path=params.get("calculation_path", "."),
            dataset=params["dataset"],
            fmt=params["format"],
            output_path=params.get("output_path"),
            analysis_params={key: value for key, value in params.items() if key not in common},
        ),
    )


def export_table(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = DataExportService(context)
    return _result("data_export.export_table", service.export_table(params))


def export_extxyz(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = DataExportService(context)
    return _result("data_export.export_extxyz", service.export_extxyz(params))


def validate_dataset(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    service = DataExportService(context)
    return _result("data_export.validate", service.validate_manifest(params["manifest_path"]))


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command(
        "data_export.export",
        export_dataset,
        description="Export one VASP series to CSV or JSON with a manifest and read-back verification.",
    )
    registry.command(
        "data_export.export_electronic",
        export_electronic,
        description="Publish an electronic-analysis dataset with a strict manifest and read-back verification.",
    )
    registry.command(
        "data_export.export_table",
        export_table,
        description="Publish a bounded scientific table with source selection, units and verified read-back.",
    )
    registry.command(
        "data_export.export_extxyz",
        export_extxyz,
        description="Export gated OUTCAR ionic frames to Extended XYZ with a strict V2 manifest and semantic read-back.",
    )
    registry.command(
        "data_export.validate",
        validate_dataset,
        description="Validate a dataset manifest and re-hash its declared output files.",
    )
    context.log("data_export_plugin_loaded")


__all__ = ["register"]
