"""Catalysis plugin registration over static DFT thermochemical term audits."""

from __future__ import annotations

from ...core.context import PluginContext
from ...core.registry import CommandRegistry
from .services import adsorption_energy, barrier, free_energy, reaction_energy


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command("catalysis.adsorption_energy", adsorption_energy, description="Compute conditional adsorption energy.")
    registry.command("catalysis.reaction_energy", reaction_energy, description="Balance a surface reaction and sum static energies.")
    registry.command("catalysis.barrier", barrier, description="Compare static energies at three named candidate states.")
    registry.command("catalysis.free_energy", free_energy, description="Combine audited static reaction energies with explicit harmonic or ideal-gas thermal corrections.")
    context.log("catalysis_plugin_loaded")
