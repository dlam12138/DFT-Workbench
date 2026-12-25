"""Offline planning and local status for the compute_jobs plugin."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import ValidationError

from ...compute_admin.config import (
    config_digest,
    derived_config_digest,
    input_set_or_error,
    load_compute_config,
    profile_or_error,
    public_profile,
)
from ...compute_admin.ledger import LEDGER_FILENAME, ComputeLedger
from ...compute_admin.paths import plan_relative_path
from ...compute_admin.plans import PlanResources, load_plan, prepare_plan, result_set_for_schema
from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError


class ComputeJobsService:
    def __init__(self, context: PluginContext) -> None:
        self.context = context

    def profiles(self) -> dict[str, Any]:
        config = load_compute_config(self.context.config.home)
        profiles = [
            public_profile(profile_id, profile)
            for profile_id, profile in sorted(config.profiles.items())
        ]
        return {"profiles": profiles, "count": len(profiles)}

    def prepare(
        self,
        *,
        profile_id: str,
        input_set_id: str,
        memory_mib_per_node: int,
        walltime_min: int,
        nodes: int,
        mpi_ranks: int,
        threads_per_rank: int,
        result_set: Literal["basic", "dos", "band"] = "basic",
    ) -> dict[str, Any]:
        config = load_compute_config(self.context.config.home)
        profile = profile_or_error(config, profile_id)
        input_path = input_set_or_error(profile, input_set_id)
        try:
            resources = PlanResources(
                nodes=nodes,
                mpi_ranks=mpi_ranks,
                threads_per_rank=threads_per_rank,
                memory_mib_per_node=memory_mib_per_node,
                walltime_min=walltime_min,
            )
        except ValidationError:
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID,
                "The requested compute resources are invalid or exceed the configured limits.",
            ) from None
        artifact = prepare_plan(
            output_root=self.context.output_root,
            profile_id=profile_id,
            profile=profile,
            input_set_id=input_set_id,
            input_set_path=input_path,
            resources=resources,
            result_set=result_set,
        )
        return {
            "run_id": artifact.run_id,
            "profile_id": artifact.plan.profile_id,
            "input_set_id": artifact.plan.input_set_id,
            "schema_version": artifact.plan.schema_version,
            "result_set": result_set_for_schema(artifact.plan.schema_version),
            "result_files": list(artifact.plan.result_files),
            "resources": artifact.plan.resources.model_dump(mode="json"),
            "job_name": artifact.plan.job_name,
            "created_at": artifact.plan.created_at,
            "plan_path": plan_relative_path(artifact.run_id, "plan.json"),
            "script_path": plan_relative_path(artifact.run_id, "run.sh"),
            "plan_sha256": artifact.plan_sha256,
            "script_sha256": artifact.script_sha256,
            "config_digest": artifact.plan.config_digest,
            "approval_required": True,
        }

    def status(self, run_id: str) -> dict[str, Any]:
        artifact = load_plan(self.context.output_root, run_id)
        plan = artifact.plan

        job = None
        approval_state = "required"
        approved_at: str | None = None
        reassigned_to: list[dict[str, Any]] = []
        ledger_path = self.context.config.home / LEDGER_FILENAME
        if ledger_path.is_file():
            ledger = ComputeLedger(self.context.config.home, read_only=True)
            job = ledger.get_job(run_id)
            stored = ledger.get_approval(run_id)
            if stored is not None:
                approval, consumed = stored
                approval_state = "consumed" if consumed else "approved"
                approved_at = approval.approved_at
            if job is not None and job.profile_id != plan.profile_id:
                raise WorkbenchError(
                    ErrorCode.COMPUTE_PLAN_CHANGED,
                    "The local job record does not match the compute plan.",
                )
            reassignment = ledger.get_reassignment(run_id)
            if reassignment is not None and (
                plan.reassigned_from is None
                or reassignment.source_run_id != plan.reassigned_from.source_run_id
                or reassignment.target_profile_id != plan.profile_id
            ):
                raise WorkbenchError(
                    ErrorCode.COMPUTE_PLAN_CHANGED,
                    "The local reassignment record does not match the compute plan.",
                )
            reassigned_to = [
                {
                    "run_id": rec.new_run_id,
                    "profile_id": rec.target_profile_id,
                    "source_state": rec.source_state,
                    "allow_active_source": rec.allow_active_source,
                    "reassigned_at": rec.created_at,
                }
                for rec in ledger.list_reassignments_from(run_id)
            ]

        config = load_compute_config(self.context.config.home)
        profile = config.profiles.get(plan.profile_id)
        config_matches = False
        if profile is not None:
            try:
                if plan.schema_version == "4.0":
                    assert plan.derived_input is not None
                    config_matches = (
                        derived_config_digest(profile, plan.derived_input.potcar_library_id) == plan.config_digest
                    )
                else:
                    config_matches = config_digest(profile, plan.input_set_id) == plan.config_digest
            except WorkbenchError:
                config_matches = False

        return {
            "run_id": plan.run_id,
            "profile_id": plan.profile_id,
            "input_set_id": plan.input_set_id,
            "schema_version": plan.schema_version,
            "result_set": result_set_for_schema(plan.schema_version, plan.result_set),
            "result_files": list(plan.result_files),
            "resources": plan.resources.model_dump(mode="json"),
            "job_name": plan.job_name,
            "created_at": plan.created_at,
            "plan_sha256": artifact.plan_sha256,
            "script_sha256": artifact.script_sha256,
            "config_matches_plan": config_matches,
            "state": job.state if job is not None else "planned",
            "approval_state": approval_state,
            "approved_at": approved_at,
            "slurm_state": job.slurm_state if job is not None else None,
            "exit_code": job.exit_code if job is not None else None,
            "observed_at": job.observed_at if job is not None else None,
            "last_error_code": job.last_error_code if job is not None else None,
            "result": job.result if job is not None else None,
            "reassigned_from": (
                plan.reassigned_from.model_dump(mode="json") if plan.reassigned_from is not None else None
            ),
            "reassigned_to": reassigned_to,
            "local_only": True,
        }


__all__ = ["ComputeJobsService"]
