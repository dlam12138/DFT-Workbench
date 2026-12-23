"""Read-only projection service for local deterministic workflow task boards."""

from __future__ import annotations

import json
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...workflows.board import list_workflow_tasks, read_workflow_events, read_workflow_state
from ...workflows.models import WorkflowEventRecord, WorkflowState, WorkflowStateRecord

_MAX_RESPONSE_BYTES = 192 * 1024
_MAX_ISSUES = 200
_ISSUE_WARNING = "One or more workflow task directories could not be projected; inspect the issues list."


def _json_byte_size(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8"))


def _envelope_fits(command: str, status: Status, data: dict[str, Any], warnings: list[str] | None = None) -> bool:
    envelope = ResultEnvelope(command=command, status=status, data=data, warnings=warnings or [])
    return _json_byte_size(envelope.to_jsonable()) <= _MAX_RESPONSE_BYTES


def _project_exported_manifest(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "step_id": entry.get("step_id"),
        "dataset": entry.get("dataset"),
        "format": entry.get("format"),
        "output_path": entry.get("output_path"),
        "manifest_path": entry.get("manifest_path"),
        "manifest_sha256": entry.get("manifest_sha256"),
    }


def _project_sumo_manifest(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "step_id": entry.get("step_id"),
        "operation": entry.get("operation"),
        "manifest_path": entry.get("manifest_path"),
        "manifest_sha256": entry.get("manifest_sha256"),
        "verified": entry.get("verified"),
        "visual_reviewed": entry.get("visual_reviewed"),
    }


def _project_derived_bundle_manifest(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {
        "schema_version": entry.get("schema_version"),
        "relative_path": entry.get("relative_path"),
        "sha256": entry.get("sha256"),
        "size_bytes": entry.get("size_bytes"),
        "case_count": entry.get("case_count"),
        "scan_mode": entry.get("scan_mode"),
        "calculation_type": entry.get("calculation_type"),
        "potcar_file_present": entry.get("potcar_file_present"),
    }


def _project_event(event: WorkflowEventRecord) -> dict[str, Any]:
    return {
        "schema_version": event.schema_version,
        "seq": event.seq,
        "ts": event.ts,
        "event_type": event.event_type,
        "actor_kind": event.actor_kind.value,
        "from_state": event.from_state.value if event.from_state is not None else None,
        "to_state": event.to_state.value,
        "spec_sha256": event.spec_sha256,
        "step_id": event.step_id,
        "command": event.command,
        "status": event.status,
        "artifact_sha256": event.artifact_sha256,
        "gate": event.gate.value if event.gate is not None else None,
        "decision": event.decision.value if event.decision is not None else None,
        "prev_event_sha256": event.prev_event_sha256,
        "event_sha256": event.event_sha256,
    }


def _pause_reasons(state: WorkflowStateRecord) -> list[dict[str, Any]]:
    reasons: list[dict[str, Any]] = []
    if state.state == WorkflowState.pending_approval:
        reasons.append(
            {
                "kind": "approval_gate",
                "gate": "spec_approval",
                "spec_sha256": state.spec_sha256,
                "required_action": "trusted_local_workflow_approve",
            }
        )
    for gate in state.pending_gates:
        reasons.append(
            {
                "kind": "judgment_gate",
                "gate": gate.value,
                "manifest_sha256": state.manifest_sha256,
                "required_action": "trusted_local_workflow_review",
            }
        )
    if state.state == WorkflowState.failed:
        reasons.append(
            {
                "kind": "execution_failed",
                "failed_steps": [step.step_id for step in state.steps if step.status in {"invalid", "error"}],
                "required_action": "trusted_local_workflow_resume_or_inspect",
            }
        )
    elif state.state == WorkflowState.rejected:
        reasons.append(
            {
                "kind": "terminal_rejected",
                "required_action": "none",
            }
        )
    return reasons


class WorkflowBoardService:
    def __init__(self, context: PluginContext) -> None:
        self.context = context

    def list_tasks(
        self,
        *,
        workspace_id: str,
        state: str | None = None,
        recipe_name: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ResultEnvelope:
        raw = list_workflow_tasks(
            self.context.config,
            workspace_id,
            workspace_registry=self.context.workspaces,
        )
        filtered = [
            {
                "task_name": item["task_name"],
                "recipe_name": item["recipe_name"],
                "recipe_version": item["recipe_version"],
                "state": item["state"],
                "execution_status": item["execution_status"],
                "require_approval": item["require_approval"],
                "spec_sha256": item["spec_sha256"],
                "manifest_sha256": item["manifest_sha256"],
                "visual_reviewed": item["visual_reviewed"],
                "pending_gates": list(item["pending_gates"]),
                "updated_at": item["updated_at"],
                "last_event_seq": item["last_event_seq"],
            }
            for item in raw["tasks"]
            if (state is None or item["state"] == state)
            and (recipe_name is None or item["recipe_name"] == recipe_name)
        ]
        all_issues = [
            {"task_name": item.get("task_name"), "code": item.get("code")}
            for item in raw["issues"]
        ]
        issues_truncated = len(all_issues) > _MAX_ISSUES
        issues = all_issues[:_MAX_ISSUES]
        status = Status.PARTIAL if issues else Status.OK
        warnings = [_ISSUE_WARNING] if issues else []

        total_tasks = len(filtered)
        page = filtered[offset : offset + limit]

        def _build_payload(current_page: list[dict[str, Any]]) -> dict[str, Any]:
            returned = len(current_page)
            truncated = (offset + returned) < total_tasks
            next_offset = (offset + returned) if truncated else None
            return {
                "workspace_id": workspace_id,
                "total_tasks": total_tasks,
                "returned": returned,
                "offset": offset,
                "limit": limit,
                "next_offset": next_offset,
                "truncated": truncated,
                "tasks": current_page,
                "issues": issues,
                "issues_truncated": issues_truncated,
                "local_only": True,
                "read_only_projection": True,
            }

        payload = _build_payload(page)
        while page and not _envelope_fits("workflow_board.list", status, payload, warnings):
            page = page[:-1]
            payload = _build_payload(page)
        if not _envelope_fits("workflow_board.list", status, payload, warnings):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Workflow task listing exceeds response budget.")
        return ResultEnvelope(command="workflow_board.list", status=status, data=payload, warnings=warnings)

    def task_status(
        self,
        *,
        workspace_id: str,
        task_name: str,
        include_events: bool = False,
        events_limit: int = 20,
    ) -> ResultEnvelope:
        state = read_workflow_state(
            self.context.config,
            workspace_id,
            task_name,
            workspace_registry=self.context.workspaces,
        )
        events_total = state.last_event_seq
        events_verified = False
        projected_events: list[dict[str, Any]] = []
        if include_events:
            all_events = read_workflow_events(
                self.context.config,
                workspace_id,
                task_name,
                workspace_registry=self.context.workspaces,
            )
            if state.last_event_seq != all_events[-1].seq or state.last_event_sha256 != all_events[-1].event_sha256:
                raise WorkbenchError(
                    ErrorCode.WORKFLOW_STATE_INVALID,
                    "Workflow state does not match the tail of the event log.",
                )
            events_total = len(all_events)
            events_verified = True
            projected_events = [_project_event(event) for event in all_events[-events_limit:]]

        approval_payload = None
        if state.approval is not None:
            approval_payload = {
                "spec_sha256": state.approval.spec_sha256,
                "approved_at": state.approval.approved_at,
                "actor_kind": state.approval.actor_kind.value,
                "consumed": state.approval.consumed,
                "consumed_at": state.approval.consumed_at,
            }

        def _build_payload(current_events: list[dict[str, Any]]) -> dict[str, Any]:
            returned = len(current_events)
            return {
                "schema_version": state.schema_version,
                "workbench_version": state.workbench_version,
                "workspace_id": state.workspace_id,
                "task_name": state.task_name,
                "recipe_name": state.recipe_name,
                "recipe_version": state.recipe_version,
                "spec_sha256": state.spec_sha256,
                "require_approval": state.require_approval,
                "state": state.state.value,
                "execution_status": state.execution_status,
                "visual_reviewed": state.visual_reviewed,
                "pending_gates": [gate.value for gate in state.pending_gates],
                "pause_reasons": _pause_reasons(state),
                "steps": [
                    {
                        "step_id": step.step_id,
                        "command": step.command,
                        "status": step.status,
                        "artifact_relative_path": step.artifact_relative_path,
                        "artifact_sha256": step.artifact_sha256,
                        "warnings_count": step.warnings_count,
                        "reused": step.reused,
                        "updated_at": step.updated_at,
                    }
                    for step in state.steps
                ],
                "manifest_relative_path": state.manifest_relative_path,
                "manifest_sha256": state.manifest_sha256,
                "exported_manifests": [_project_exported_manifest(entry) for entry in state.exported_manifests],
                "sumo_manifests": [_project_sumo_manifest(entry) for entry in state.sumo_manifests],
                "derived_bundle_manifest": _project_derived_bundle_manifest(state.derived_bundle_manifest),
                "linked_compute_runs": [
                    {
                        "run_id": entry.run_id,
                        "plan_sha256": entry.plan_sha256,
                        "manifest_sha256": entry.manifest_sha256,
                        "schema_version": entry.schema_version,
                        "linked_at": entry.linked_at,
                    }
                    for entry in state.linked_compute_runs
                ],
                "approval": approval_payload,
                "reviews": [
                    {
                        "gate": review.gate.value,
                        "decision": review.decision.value,
                        "manifest_sha256": review.manifest_sha256,
                        "reviewed_at": review.reviewed_at,
                        "actor_kind": review.actor_kind.value,
                    }
                    for review in state.reviews
                ],
                "created_at": state.created_at,
                "updated_at": state.updated_at,
                "last_event_seq": state.last_event_seq,
                "last_event_sha256": state.last_event_sha256,
                "events_verified": events_verified,
                "events_total": events_total,
                "events_returned": returned,
                "events_truncated": include_events and returned < events_total,
                "events": current_events,
                "local_only": True,
                "read_only_projection": True,
            }

        payload = _build_payload(projected_events)
        while projected_events and not _envelope_fits("workflow_board.status", Status.OK, payload):
            projected_events = projected_events[1:]
            payload = _build_payload(projected_events)
        if not _envelope_fits("workflow_board.status", Status.OK, payload):
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Workflow task status exceeds response budget.")
        return ResultEnvelope.success("workflow_board.status", payload)


__all__ = ["WorkflowBoardService"]
