"""Structure analysis plugin registration for geometry, trajectories and Bader sites."""

from __future__ import annotations

from ...core.context import PluginContext
from ...core.registry import CommandRegistry
from .bader import bader_sites
from .services import _DISTANCE, _NEIGHBORS, _RELAXATION, distance, neighbors, relaxation
from .trajectory import trajectory


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command("structure_analysis.bader_sites", bader_sites, description="Check and label ACF.dat sites.")
    registry.command(_DISTANCE, distance, description="Measure an explicit pair separation.")
    registry.command(_NEIGHBORS, neighbors, description="Count and page neighbors within a geometric radius.")
    registry.command("structure_analysis.trajectory", trajectory, description="Measure XDATCAR displacements.")
    registry.command(_RELAXATION, relaxation, description="Compare POSCAR to CONTCAR in file order.")
    context.log("structure_analysis_plugin_loaded")
