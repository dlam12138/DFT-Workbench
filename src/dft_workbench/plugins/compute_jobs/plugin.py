"""Model-facing compute job planning.

The plugin can create an offline plan and read local ledger state. It never
opens an SSH connection, never approves, and never submits. The trusted CLI in
``dft_workbench.interfaces.cli`` owns those operations.
"""

from __future__ import annotations

from typing import Any

from ...core.context import PluginContext
from ...core.models import ResultEnvelope
from ...core.registry import CommandRegistry
from .services import ComputeJobsService


def _result(command: str, data: dict[str, Any]) -> ResultEnvelope:
    return ResultEnvelope.success(command, data)


def list_profiles(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return _result("compute_jobs.profiles", ComputeJobsService(context).profiles())


def prepare(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return _result(
        "compute_jobs.prepare",
        ComputeJobsService(context).prepare(
            profile_id=params["profile_id"],
            input_set_id=params["input_set_id"],
            memory_mib_per_node=params["memory_mib_per_node"],
            walltime_min=params["walltime_min"],
            nodes=params.get("nodes", 1),
            mpi_ranks=params.get("mpi_ranks", 1),
            threads_per_rank=params.get("threads_per_rank", 1),
            result_set=params.get("result_set", "basic"),
        ),
    )


def status(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    return _result("compute_jobs.status", ComputeJobsService(context).status(params["run_id"]))


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command(
        "compute_jobs.profiles",
        list_profiles,
        description="List compute profile IDs, input-set aliases, and resource limits.",
        read_only=True,
    )
    registry.command(
        "compute_jobs.prepare",
        prepare,
        description="Generate a fixed local Slurm plan and script with a fixed result set, without network access.",
        read_only=False,
    )
    registry.command(
        "compute_jobs.status",
        status,
        description="Read the local plan and ledger state without contacting the cluster.",
        read_only=True,
    )
    context.log("compute_jobs plugin loaded; approval and submission remain local CLI operations")


__all__ = ["register"]
