"""Command registration for VASP electronic-structure analysis."""

from __future__ import annotations

from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope
from ...core.registry import CommandRegistry
from .services import ElectronicStructureService


def dos(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicStructureService(context).paged("dos", params)


def bands(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicStructureService(context).paged("bands", params)


def band_gap(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicStructureService(context).summary(params)


def d_band_center(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return ElectronicStructureService(context).paged("d_band_center", params)


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command("electronic_structure.dos", dos, description="Analyze total DOS or selected site-projected DOS.")
    registry.command("electronic_structure.bands", bands, description="Analyze a validated reciprocal line-mode band path.")
    registry.command("electronic_structure.band_gap", band_gap, description="Classify band edges along the sampled k path.")
    registry.command("electronic_structure.d_band_center", d_band_center, description="Integrate selected d-projected spectra over a closed energy window.")
    context.log("electronic_structure_plugin_loaded")


__all__ = ["register"]
