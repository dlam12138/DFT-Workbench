"""Conservative convergence-scan analysis over the public VASP comparator."""

from __future__ import annotations

from ...core.context import PluginContext
from ...core.registry import CommandRegistry
from .services import COMMAND, analyze


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command(
        COMMAND,
        analyze,
        description="Assess sampled convergence trends from one purpose-scoped VASP comparison.",
    )
    context.log("convergence_plugin_loaded")


__all__ = ["analyze", "register"]
