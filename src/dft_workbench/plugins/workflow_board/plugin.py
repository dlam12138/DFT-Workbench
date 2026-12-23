"""Read-only workflow task-board observation plugin.

This plugin exposes only sanitized projections of ``runs/<task>/`` state and
optional hash-verified event tails. All mutating workflow transitions remain in
the trusted local ``dftw workflow`` CLI.
"""

from __future__ import annotations

from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope
from ...core.registry import CommandRegistry
from .services import WorkflowBoardService


def list_tasks(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return WorkflowBoardService(context).list_tasks(
        workspace_id=params["workspace_id"],
        state=params.get("state"),
        recipe_name=params.get("recipe_name"),
        limit=params.get("limit", 50),
        offset=params.get("offset", 0),
    )


def task_status(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return WorkflowBoardService(context).task_status(
        workspace_id=params["workspace_id"],
        task_name=params["task_name"],
        include_events=params.get("include_events", False),
        events_limit=params.get("events_limit", 20),
    )


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command(
        "workflow_board.list",
        list_tasks,
        description="List sanitized workflow task boards under a registered workspace runs partition.",
        read_only=True,
    )
    registry.command(
        "workflow_board.status",
        task_status,
        description="Read a sanitized workflow task board status, pause reasons, and optional verified event tail.",
        read_only=True,
    )
    context.log("workflow_board_plugin_loaded")


__all__ = ["register"]
