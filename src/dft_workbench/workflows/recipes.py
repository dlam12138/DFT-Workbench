"""Deterministic versioned scientific workflow recipes and Policy Seam actions."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..core.config import Config, require_supported_platform
from ..core.errors import ErrorCode, WorkbenchError
from ..core.runtime import WORKBENCH_VERSION, Runtime
from ..core.security import canonical_path, safe_relative_path, sha256_file
from ..core.workspace import WorkspaceRegistry, validate_workspace_id
from .board import (
    MANIFEST_RELATIVE,
    SPEC_RELATIVE,
    STEPS_DIR_RELATIVE,
    SUMMARY_RELATIVE,
    append_event_and_save_state,
    canonical_json_bytes,
    publish_recipe_artifact,
    read_workflow_state,
    sha256_bytes,
    task_directory,
    utc_now,
    validate_task_name,
)
from .derived_inputs import (
    _verify_compute_source_summary,
    generate_derived_inputs_bundle,
    read_source_structure_from_compute_run,
    read_source_structure_via_runtime,
)
from .models import (
    RECIPE_DERIVED_INPUTS,
    RECIPE_ELECTRONIC_BUNDLE,
    RECIPE_RELAX_TO_STATIC,
    WORKFLOW_SCHEMA_VERSION,
    ActorKind,
    DerivedInputsSpec,
    ElectronicBundleSpec,
    JudgmentGate,
    LinkedComputeRun,
    RelaxToStaticSpec,
    ReviewDecision,
    WorkflowApprovalRecord,
    WorkflowReviewRecord,
    WorkflowSpec,
    WorkflowState,
    WorkflowStateRecord,
    WorkflowStepRecord,
)
from .policy import require_valid_approval

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_CONVERGENCE_NORMAL_IONIC = frozenset({"converged", "not_applicable"})
_OK_STEP_STATUSES = frozenset({"ok", "partial", "unknown"})


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", value.lower()).strip("-_")
    return cleaned[:48] or "task"


def _step_relative(index: int, step_id: str) -> str:
    return f"{STEPS_DIR_RELATIVE}/{index:02d}-{step_id}.json"


def _failed_step_relative(task_dir: Path, index: int, step_id: str) -> str:
    for attempt in range(1, 100):
        rel = f"{STEPS_DIR_RELATIVE}/{index:02d}-{step_id}.attempt-{attempt:02d}.failed.json"
        if not (task_dir / Path(*safe_relative_path(rel).parts)).exists():
            return rel
    raise WorkbenchError(
        ErrorCode.OUTPUT_EXISTS,
        f"Exceeded maximum recorded failed attempts for step {step_id}.",
    )


def _load_spec_from_disk(task_dir: Path, state: WorkflowStateRecord) -> WorkflowSpec:
    spec_path = task_dir / Path(*safe_relative_path(SPEC_RELATIVE).parts)
    if not spec_path.is_file():
        raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow specification file is missing.")
    actual_sha = sha256_file(spec_path)
    if actual_sha != state.spec_sha256:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Workflow specification on disk does not match the recorded digest.",
        )
    try:
        payload = json.loads(spec_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow specification is unreadable.") from None
    if not isinstance(payload, dict):
        raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow specification must be a JSON object.")
    recipe_name = payload.get("recipe_name")
    if recipe_name == RECIPE_RELAX_TO_STATIC:
        return RelaxToStaticSpec.model_validate(payload)
    if recipe_name == RECIPE_ELECTRONIC_BUNDLE:
        return ElectronicBundleSpec.model_validate(payload)
    if recipe_name == RECIPE_DERIVED_INPUTS:
        return DerivedInputsSpec.model_validate(payload)
    raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Unknown workflow recipe in specification.")


def _check_required_plugins(runtime: Runtime, required: list[str]) -> None:
    missing: list[str] = []
    enabled = set(runtime.config.enabled_plugins) if hasattr(runtime, "config") else None
    loaded_names = {item["name"] for item in runtime.plugin_statuses() if item.get("status") == "loaded"}
    for name in required:
        if name in loaded_names:
            continue
        if (enabled is None or name in enabled) and runtime.ensure_plugin_loaded(name):
            loaded_names = {item["name"] for item in runtime.plugin_statuses() if item.get("status") == "loaded"}
            if name in loaded_names:
                continue
        missing.append(name)
    if missing:
        raise WorkbenchError(
            ErrorCode.PLUGIN_DEPENDENCY_MISSING,
            f"Required plugins are not enabled or loaded: {', '.join(missing)}.",
            details={"missing_plugins": missing},
        )


def _required_plugins_for_spec(spec: WorkflowSpec) -> list[str]:
    if isinstance(spec, RelaxToStaticSpec):
        plugins = ["vasp"]
        if spec.include_structure_relaxation:
            plugins.append("structure_analysis")
        return plugins
    if isinstance(spec, DerivedInputsSpec):
        return ["vasp"]
    plugins = ["vasp", "electronic_structure", "data_export"]
    if spec.include_sumo_plot:
        plugins.append("sumo")
    return plugins


def _build_steps(spec: WorkflowSpec, layout_paths: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    source_ws = spec.effective_source_workspace_id()
    if isinstance(spec, DerivedInputsSpec):
        step1_params: dict[str, Any] = (
            {
                "source_run_id": spec.source_run_id,
                "source": spec.source_structure,
                "require_source_converged": spec.require_source_converged,
            }
            if spec.source_run_id is not None
            else {
                "workspace_id": source_ws,
                "calculation_path": spec.source_calculation_path,
                "source": spec.source_structure,
            }
        )
        return [
            (
                "read_source_structure",
                "vasp.read_structure",
                step1_params,
            ),
            (
                "generate_derived_inputs",
                "workflow.derived_inputs",
                {
                    "scan_mode": spec.scan_mode,
                    "calculation_type": spec.calculation_type,
                },
            ),
        ]
    if isinstance(spec, RelaxToStaticSpec):
        steps: list[tuple[str, str, dict[str, Any]]] = [
            (
                "relax_convergence",
                "vasp.check_convergence",
                {"workspace_id": source_ws, "calculation_path": spec.relax_path},
            ),
            (
                "stage_handoff",
                "vasp.check_stage_handoff",
                {
                    "source_workspace_id": source_ws,
                    "source_calculation_path": spec.relax_path,
                    "target_workspace_id": source_ws,
                    "target_calculation_path": spec.static_path,
                    "handoff_type": "relax_to_static",
                },
            ),
            (
                "static_convergence",
                "vasp.check_convergence",
                {"workspace_id": source_ws, "calculation_path": spec.static_path},
            ),
        ]
        if spec.include_structure_relaxation:
            steps.append(
                (
                    "structure_relaxation",
                    "structure_analysis.relaxation",
                    {
                        "workspace_id": source_ws,
                        "calculation_path": spec.relax_path,
                        "periodic_axes": spec.periodic_axes,
                        "constraint_tolerance": spec.constraint_tolerance,
                    },
                )
            )
        return steps

    steps = [
        (
            "electronic_context",
            "vasp.read_electronic_context",
            {"workspace_id": source_ws, "calculation_path": spec.calculation_path, "view": "summary"},
        )
    ]
    if spec.include_band_gap:
        params: dict[str, Any] = {
            "workspace_id": source_ws,
            "calculation_path": spec.calculation_path,
            "energy_reference": spec.energy_reference,
            "occupation_policy": "majority_v1",
        }
        if spec.scf_path is not None:
            params["scf_path"] = spec.scf_path
        steps.append(("band_gap", "electronic_structure.band_gap", params))

    if spec.include_d_band_center:
        params = {
            "workspace_id": source_ws,
            "calculation_path": spec.calculation_path,
            "energy_reference": spec.energy_reference,
            "e_min": spec.d_band_e_min,
            "e_max": spec.d_band_e_max,
        }
        if spec.scf_path is not None:
            params["scf_path"] = spec.scf_path
        if spec.elements is not None:
            params["elements"] = spec.elements
        if spec.atom_indices is not None:
            params["atom_indices"] = spec.atom_indices
        if spec.spin is not None:
            params["spin"] = spec.spin
        if spec.group_by is not None and spec.group_by != "orbital":
            params["group_by"] = spec.group_by
        steps.append(("d_band_center", "electronic_structure.d_band_center", params))

    deliverables_rel = layout_paths["deliverables_relative"].strip("/")
    ext = spec.export_format
    for dataset in spec.export_datasets:
        export_params: dict[str, Any] = {
            "workspace_id": source_ws,
            "calculation_path": spec.calculation_path,
            "dataset": dataset,
            "format": ext,
            "output_path": f"{deliverables_rel}/{spec.task_name}/{dataset}.{ext}",
            "energy_reference": spec.energy_reference,
        }
        if spec.scf_path is not None:
            export_params["scf_path"] = spec.scf_path
        if dataset in {"pdos", "d_band_center_summary"} and spec.elements is not None:
            export_params["elements"] = spec.elements
        if dataset in {"pdos", "bands", "d_band_center_summary"} and spec.atom_indices is not None:
            export_params["atom_indices"] = spec.atom_indices
        if dataset == "pdos" and spec.orbitals is not None:
            export_params["orbitals"] = spec.orbitals
        if dataset in {"dos", "pdos", "d_band_center_summary"} and spec.spin is not None:
            export_params["spin"] = spec.spin
        if dataset in {"pdos", "d_band_center_summary"} and spec.group_by is not None:
            if dataset == "pdos" or spec.group_by != "orbital":
                export_params["group_by"] = spec.group_by
        if dataset == "d_band_center_summary":
            export_params["e_min"] = spec.d_band_e_min
            export_params["e_max"] = spec.d_band_e_max
        steps.append((f"export_{dataset}", "data_export.export_electronic", export_params))

    if spec.include_sumo_plot and spec.sumo_operation is not None and spec.sumo_filenames:
        sumo_run_id = f"wf-{_slug(spec.task_name)}"[:64]
        if spec.sumo_operation == "dosplot":
            if len(spec.sumo_filenames) != 1:
                raise WorkbenchError(
                    ErrorCode.ARGUMENT_INVALID,
                    "sumo.dosplot accepts exactly one filename.",
                )
            steps.append(
                (
                    "sumo_dosplot",
                    "sumo.dosplot",
                    {
                        "workspace_id": source_ws,
                        "filename": spec.sumo_filenames[0],
                        "run_id": sumo_run_id,
                    },
                )
            )
        else:
            steps.append(
                (
                    "sumo_bandplot",
                    "sumo.bandplot",
                    {
                        "workspace_id": source_ws,
                        "filenames": list(spec.sumo_filenames),
                        "run_id": sumo_run_id,
                    },
                )
            )
    return steps


def _axis_status(raw: Any) -> str | None:
    if isinstance(raw, dict):
        status = raw.get("status")
        return status if isinstance(status, str) else None
    return raw if isinstance(raw, str) else None


def _determine_pending_gates(
    spec: WorkflowSpec,
    step_payloads: dict[str, dict[str, Any]],
    execution_status: str,
    sumo_manifests: list[dict[str, Any]],
) -> list[JudgmentGate]:
    gates: list[JudgmentGate] = []
    needs_diagnosis = execution_status != "ok"

    if isinstance(spec, RelaxToStaticSpec):
        relax_data = (step_payloads.get("relax_convergence") or {}).get("data") or {}
        relax_conv = relax_data.get("convergence") or {}
        if (
            _axis_status(relax_conv.get("electronic")) != "converged"
            or _axis_status(relax_conv.get("ionic")) != "converged"
            or _axis_status(relax_conv.get("completed")) != "converged"
        ):
            needs_diagnosis = True

        static_data = (step_payloads.get("static_convergence") or {}).get("data") or {}
        static_conv = static_data.get("convergence") or {}
        if (
            _axis_status(static_conv.get("electronic")) != "converged"
            or _axis_status(static_conv.get("ionic")) not in _CONVERGENCE_NORMAL_IONIC
            or _axis_status(static_conv.get("completed")) != "converged"
        ):
            needs_diagnosis = True

        handoff_data = (step_payloads.get("stage_handoff") or {}).get("data") or {}
        if handoff_data.get("verdict") != "match":
            needs_diagnosis = True
    else:
        for payload in step_payloads.values():
            if payload.get("warnings"):
                needs_diagnosis = True
                break
        if sumo_manifests or spec.include_sumo_plot:
            gates.append(JudgmentGate.visual_review)

    if needs_diagnosis:
        gates.append(JudgmentGate.diagnosis)
    return gates


def _state_summary(state: WorkflowStateRecord, *, ok: bool = True) -> dict[str, Any]:
    return {
        "ok": ok,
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
        "manifest_relative_path": state.manifest_relative_path,
        "manifest_sha256": state.manifest_sha256,
        "exported_manifests": state.exported_manifests,
        "sumo_manifests": state.sumo_manifests,
        "derived_bundle_manifest": state.derived_bundle_manifest,
        "linked_compute_runs": [item.model_dump(mode="json") for item in state.linked_compute_runs],
        "approval": state.approval.model_dump(mode="json") if state.approval is not None else None,
        "reviews": [item.model_dump(mode="json") for item in state.reviews],
        "steps": [item.model_dump(mode="json") for item in state.steps],
        "last_event_seq": state.last_event_seq,
        "last_event_sha256": state.last_event_sha256,
        "created_at": state.created_at,
        "updated_at": state.updated_at,
    }


def _collect_source_files(step_payloads: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str | None]] = set()
    sources: list[dict[str, Any]] = []
    for payload in step_payloads.values():
        data = payload.get("data")
        if not isinstance(data, dict):
            continue
        for candidate in (data.get("source_files"), data.get("files")):
            if not isinstance(candidate, list):
                continue
            for item in candidate:
                if not isinstance(item, dict):
                    continue
                rel = item.get("relative_path") or item.get("name")
                digest = item.get("sha256")
                if not isinstance(rel, str):
                    continue
                key = (rel, digest if isinstance(digest, str) else None)
                if key in seen:
                    continue
                seen.add(key)
                sources.append(
                    {
                        "name": rel,
                        "sha256": digest if isinstance(digest, str) else None,
                        "size_bytes": item.get("size_bytes") if type(item.get("size_bytes")) is int else None,
                    }
                )
    return sources


def _check_reusable_export(
    output_root: Path,
    command: str,
    exported_manifests: list[dict[str, Any]],
    sumo_manifests: list[dict[str, Any]],
    payload: dict[str, Any],
) -> bool:
    data = payload.get("data")
    if not isinstance(data, dict):
        return False
    manifest_rel = data.get("manifest_path")
    if command not in {"data_export.export_electronic", "sumo.dosplot", "sumo.bandplot"}:
        return True
    if not isinstance(manifest_rel, str):
        return False
    manifest_file = output_root.joinpath(*safe_relative_path(manifest_rel).parts)
    if not manifest_file.is_file():
        return False
    actual_sha = sha256_file(manifest_file)
    recorded = exported_manifests if command == "data_export.export_electronic" else sumo_manifests
    for item in recorded:
        if item.get("manifest_path") == manifest_rel:
            return item.get("manifest_sha256") == actual_sha
    return False


def prepare_workflow(config: Config, *, spec: WorkflowSpec) -> dict[str, Any]:
    """Create a frozen workflow specification and initialize its task board."""
    require_supported_platform()
    validate_workspace_id(spec.workspace_id)
    validate_task_name(spec.task_name)
    _output_root, task_dir, layout_paths = task_directory(config, spec.workspace_id, spec.task_name)
    if isinstance(spec, DerivedInputsSpec) and spec.source_run_id is not None:
        _verify_compute_source_summary(config, spec.source_run_id, spec.source_structure)
    else:
        WorkspaceRegistry(config).get(spec.effective_source_workspace_id())

    spec_dict = spec.model_dump(mode="json")
    spec_bytes = canonical_json_bytes(spec_dict)
    spec_sha256 = sha256_bytes(spec_bytes)

    state_path = task_dir / "workflow_state.json"
    if state_path.exists():
        existing = read_workflow_state(config, spec.workspace_id, spec.task_name)
        if existing.spec_sha256 == spec_sha256 and existing.state in {
            WorkflowState.draft,
            WorkflowState.pending_approval,
            WorkflowState.approved,
        }:
            return _state_summary(existing)
        raise WorkbenchError(
            ErrorCode.OUTPUT_EXISTS,
            "A workflow task with a different specification or non-initial state already exists.",
        )

    publish_recipe_artifact(
        config,
        workspace_id=spec.workspace_id,
        task_name=spec.task_name,
        relative_path=SPEC_RELATIVE,
        payload=spec_bytes,
    )
    planned_steps = [
        WorkflowStepRecord(step_id=step_id, command=command)
        for step_id, command, _params in _build_steps(spec, layout_paths)
    ]
    initial_state = WorkflowState.pending_approval if spec.require_approval else WorkflowState.draft
    now = utc_now()
    record = WorkflowStateRecord(
        schema_version=WORKFLOW_SCHEMA_VERSION,
        workbench_version=WORKBENCH_VERSION,
        workspace_id=spec.workspace_id,
        task_name=spec.task_name,
        recipe_name=spec.recipe_name,
        recipe_version=spec.recipe_version,
        spec_sha256=spec_sha256,
        require_approval=spec.require_approval,
        state=initial_state,
        steps=planned_steps,
        created_at=now,
        updated_at=now,
    )
    saved, _event = append_event_and_save_state(
        config,
        workspace_id=spec.workspace_id,
        task_name=spec.task_name,
        previous_state=None,
        next_state=record,
        event_type="workflow_prepared",
        actor_kind=ActorKind.trusted_local_cli,
        artifact_sha256=spec_sha256,
    )
    return _state_summary(saved)


def approve_workflow(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    expected_spec_sha256: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Grant a human-verified approval bound to the frozen specification digest."""
    if not isinstance(expected_spec_sha256, str) or _SHA256_RE.fullmatch(expected_spec_sha256) is None:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "expected_spec_sha256 must be a 64-character hex digest.")
    _output_root, task_dir, _paths = task_directory(config, workspace_id, task_name)
    state = read_workflow_state(config, workspace_id, task_name)
    _load_spec_from_disk(task_dir, state)
    if state.spec_sha256 != expected_spec_sha256:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "The provided specification digest does not match this workflow task.",
        )
    if state.state != WorkflowState.pending_approval:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Cannot approve a workflow in state {state.state.value}.",
        )
    clean_reason = reason.strip()[:500] if isinstance(reason, str) and reason.strip() else None
    approval = WorkflowApprovalRecord(
        spec_sha256=state.spec_sha256,
        approved_at=utc_now(),
        actor_kind=ActorKind.trusted_local_human,
        consumed=False,
        reason=clean_reason,
    )
    next_state = state.model_copy(update={"state": WorkflowState.approved, "approval": approval})
    saved, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=next_state,
        event_type="workflow_approved",
        actor_kind=ActorKind.trusted_local_human,
        artifact_sha256=state.spec_sha256,
        note=clean_reason,
    )
    return _state_summary(saved)


def reject_workflow(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    reason: str,
) -> dict[str, Any]:
    """Reject a workflow task and transition it to the terminal ``rejected`` state."""
    clean_reason = reason.strip() if isinstance(reason, str) else ""
    if not clean_reason or len(clean_reason) > 1000:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A rejection reason of 1..1000 characters is required.")
    state = read_workflow_state(config, workspace_id, task_name)
    next_state = state.model_copy(update={"state": WorkflowState.rejected, "pending_gates": []})
    saved, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=next_state,
        event_type="workflow_rejected",
        actor_kind=ActorKind.trusted_local_human,
        note=clean_reason,
    )
    return _state_summary(saved)


def _run_derived_inputs(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    task_dir: Path,
    frozen_spec: DerivedInputsSpec,
    state: WorkflowStateRecord,
    step_defs: list[tuple[str, str, dict[str, Any]]],
    active_runtime: Runtime,
    resume: bool,
) -> dict[str, Any]:
    existing_by_id = {record.step_id: record for record in state.steps}
    step_records: dict[str, WorkflowStepRecord] = {
        step_id: existing_by_id.get(step_id, WorkflowStepRecord(step_id=step_id, command=command))
        for step_id, command, _params in step_defs
    }

    # Step 1: read_source_structure via vasp.read_structure (reusable on --resume).
    s1_id, s1_cmd, _s1_params = step_defs[0]
    s1_rel = _step_relative(1, s1_id)
    s1_file = task_dir / Path(*safe_relative_path(s1_rel).parts)
    prior_s1 = step_records[s1_id]
    structure: dict[str, Any] | None = None
    if (
        resume
        and prior_s1.status in _OK_STEP_STATUSES
        and prior_s1.artifact_relative_path == s1_rel
        and prior_s1.artifact_sha256 is not None
        and s1_file.is_file()
        and sha256_file(s1_file) == prior_s1.artifact_sha256
    ):
        structure = json.loads(s1_file.read_text(encoding="utf-8"))
        step_records[s1_id] = prior_s1.model_copy(update={"reused": True})
        updated = state.model_copy(update={"steps": [step_records[s] for s, _c, _p in step_defs]})
        state, _event = append_event_and_save_state(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            previous_state=state,
            next_state=updated,
            event_type="step_reused",
            actor_kind=ActorKind.engine,
            step_id=s1_id,
            command=s1_cmd,
            status=prior_s1.status,
            artifact_sha256=prior_s1.artifact_sha256,
        )
    else:
        try:
            if frozen_spec.source_run_id is not None:
                structure = read_source_structure_from_compute_run(config, frozen_spec)
            else:
                structure = read_source_structure_via_runtime(active_runtime, frozen_spec)
        except WorkbenchError as exc:
            err_payload = {
                "status": "invalid" if exc.code != ErrorCode.INTERNAL_ERROR else "error",
                "error": exc.as_public_dict(),
                "command": s1_cmd,
            }
            fail_rel = _failed_step_relative(task_dir, 1, s1_id)
            pub_rel, pub_sha = publish_recipe_artifact(
                config,
                workspace_id=workspace_id,
                task_name=task_name,
                relative_path=fail_rel,
                payload=canonical_json_bytes(err_payload),
            )
            step_records[s1_id] = WorkflowStepRecord(
                step_id=s1_id,
                command=s1_cmd,
                status=err_payload["status"],
                artifact_relative_path=pub_rel,
                artifact_sha256=pub_sha,
                warnings_count=0,
                reused=False,
                updated_at=utc_now(),
            )
            failed_state = state.model_copy(
                update={
                    "state": WorkflowState.failed,
                    "execution_status": "failed",
                    "steps": [step_records[s] for s, _c, _p in step_defs],
                }
            )
            saved, _event = append_event_and_save_state(
                config,
                workspace_id=workspace_id,
                task_name=task_name,
                previous_state=state,
                next_state=failed_state,
                event_type="step_failed",
                actor_kind=ActorKind.engine,
                step_id=s1_id,
                command=s1_cmd,
                status=err_payload["status"],
                artifact_sha256=pub_sha,
            )
            return _state_summary(saved, ok=False)

        s1_bytes = canonical_json_bytes(structure)
        pub_rel, pub_sha = publish_recipe_artifact(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            relative_path=s1_rel,
            payload=s1_bytes,
        )
        s1_status = structure.get("source_status", "ok")
        s1_warnings = structure.get("warnings") or []
        step_records[s1_id] = WorkflowStepRecord(
            step_id=s1_id,
            command=s1_cmd,
            status=s1_status,
            artifact_relative_path=pub_rel,
            artifact_sha256=pub_sha,
            warnings_count=len(s1_warnings),
            reused=False,
            updated_at=utc_now(),
        )
        running_state = state.model_copy(update={"steps": [step_records[s] for s, _c, _p in step_defs]})
        state, _event = append_event_and_save_state(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            previous_state=state,
            next_state=running_state,
            event_type="step_completed",
            actor_kind=ActorKind.engine,
            step_id=s1_id,
            command=s1_cmd,
            status=s1_status,
            artifact_sha256=pub_sha,
        )

    assert structure is not None

    # Step 2: generate_derived_inputs bundle (never overwrites existing files).
    s2_id, s2_cmd, _s2_params = step_defs[1]
    s2_rel = _step_relative(2, s2_id)
    try:
        bundle_result = generate_derived_inputs_bundle(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            spec=frozen_spec,
            spec_sha256=state.spec_sha256,
            structure=structure,
            runtime=active_runtime,
        )
    except WorkbenchError as exc:
        err_status = "error" if exc.code in {ErrorCode.WORKFLOW_VERIFICATION_FAILED, ErrorCode.INTERNAL_ERROR} else "invalid"
        err_payload = {
            "status": err_status,
            "error": exc.as_public_dict(),
            "command": s2_cmd,
        }
        fail_rel = _failed_step_relative(task_dir, 2, s2_id)
        pub_rel, pub_sha = publish_recipe_artifact(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            relative_path=fail_rel,
            payload=canonical_json_bytes(err_payload),
        )
        step_records[s2_id] = WorkflowStepRecord(
            step_id=s2_id,
            command=s2_cmd,
            status=err_status,
            artifact_relative_path=pub_rel,
            artifact_sha256=pub_sha,
            warnings_count=0,
            reused=False,
            updated_at=utc_now(),
        )
        failed_state = state.model_copy(
            update={
                "state": WorkflowState.failed,
                "execution_status": "failed",
                "steps": [step_records[s] for s, _c, _p in step_defs],
            }
        )
        saved, _event = append_event_and_save_state(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            previous_state=state,
            next_state=failed_state,
            event_type="step_failed",
            actor_kind=ActorKind.engine,
            step_id=s2_id,
            command=s2_cmd,
            status=err_status,
            artifact_sha256=pub_sha,
        )
        return _state_summary(saved, ok=False)

    advisories: list[str] = bundle_result["advisories"]
    s2_status = "partial" if advisories or structure.get("source_status") == "partial" else "ok"
    s2_payload = {
        "status": s2_status,
        "command": s2_cmd,
        "data": bundle_result["step_summary"],
        "warnings": advisories,
    }
    s2_bytes = canonical_json_bytes(s2_payload)
    pub_rel, pub_sha = publish_recipe_artifact(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        relative_path=s2_rel,
        payload=s2_bytes,
    )
    step_records[s2_id] = WorkflowStepRecord(
        step_id=s2_id,
        command=s2_cmd,
        status=s2_status,
        artifact_relative_path=pub_rel,
        artifact_sha256=pub_sha,
        warnings_count=len(advisories),
        reused=False,
        updated_at=utc_now(),
    )
    ordered_steps = [step_records[s] for s, _c, _p in step_defs]
    running_state = state.model_copy(
        update={
            "steps": ordered_steps,
            "derived_bundle_manifest": bundle_result["bundle_manifest"],
        }
    )
    state, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=running_state,
        event_type="step_completed",
        actor_kind=ActorKind.engine,
        step_id=s2_id,
        command=s2_cmd,
        status=s2_status,
        artifact_sha256=pub_sha,
    )

    execution_status = "partial" if s2_status == "partial" or structure.get("source_status") == "partial" else "ok"
    pending_gates = [JudgmentGate.input_review]
    if advisories:
        pending_gates.append(JudgmentGate.diagnosis)

    summary_payload = {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "workbench_version": WORKBENCH_VERSION,
        "workspace_id": workspace_id,
        "task_name": task_name,
        "recipe_name": frozen_spec.recipe_name,
        "recipe_version": frozen_spec.recipe_version,
        "spec_sha256": state.spec_sha256,
        "execution_status": execution_status,
        "visual_reviewed": False,
        "pending_gates": [gate.value for gate in pending_gates],
        "steps": [step.model_dump(mode="json") for step in ordered_steps],
        "source_files": [structure["source_file"]],
        "exported_manifests": [],
        "sumo_manifests": [],
        "derived_bundle_manifest": bundle_result["bundle_manifest"],
        "created_at": utc_now(),
    }
    summary_bytes = canonical_json_bytes(summary_payload)
    summary_rel, summary_sha = publish_recipe_artifact(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        relative_path=SUMMARY_RELATIVE,
        payload=summary_bytes,
    )

    spec_file = task_dir / Path(*safe_relative_path(SPEC_RELATIVE).parts)
    manifest_files: list[dict[str, Any]] = [
        {"relative_path": SPEC_RELATIVE, "size_bytes": spec_file.stat().st_size, "sha256": state.spec_sha256}
    ]
    for step in ordered_steps:
        if step.artifact_relative_path is not None and step.artifact_sha256 is not None:
            file_path = task_dir / Path(*safe_relative_path(step.artifact_relative_path).parts)
            manifest_files.append(
                {
                    "relative_path": step.artifact_relative_path,
                    "size_bytes": file_path.stat().st_size,
                    "sha256": step.artifact_sha256,
                }
            )
    manifest_files.extend(bundle_result["published_files"])
    manifest_files.append(
        {"relative_path": summary_rel, "size_bytes": len(summary_bytes), "sha256": summary_sha}
    )
    manifest_payload = {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "workbench_version": WORKBENCH_VERSION,
        "workspace_id": workspace_id,
        "task_name": task_name,
        "recipe_name": frozen_spec.recipe_name,
        "recipe_version": frozen_spec.recipe_version,
        "spec_sha256": state.spec_sha256,
        "summary_sha256": summary_sha,
        "execution_status": execution_status,
        "pending_gates": [gate.value for gate in pending_gates],
        "files": manifest_files,
        "exported_manifests": [],
        "sumo_manifests": [],
        "derived_bundle_manifest": bundle_result["bundle_manifest"],
        "created_at": utc_now(),
    }
    manifest_bytes = canonical_json_bytes(manifest_payload)
    manifest_rel, manifest_sha = publish_recipe_artifact(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        relative_path=MANIFEST_RELATIVE,
        payload=manifest_bytes,
    )

    completed_state = state.model_copy(
        update={
            "state": WorkflowState.pending_review,
            "execution_status": execution_status,
            "visual_reviewed": False,
            "pending_gates": pending_gates,
            "steps": ordered_steps,
            "manifest_relative_path": manifest_rel,
            "manifest_sha256": manifest_sha,
            "derived_bundle_manifest": bundle_result["bundle_manifest"],
        }
    )
    saved, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=completed_state,
        event_type="workflow_paused_for_review",
        actor_kind=ActorKind.engine,
        status=execution_status,
        artifact_sha256=manifest_sha,
    )
    return _state_summary(saved, ok=True)


def run_workflow(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    spec: WorkflowSpec | None = None,
    resume: bool = False,
    runtime: Runtime | None = None,
) -> dict[str, Any]:
    """Execute or resume a deterministic scientific workflow recipe via ``Runtime.call``."""
    output_root, task_dir, layout_paths = task_directory(config, workspace_id, task_name)
    state_path = task_dir / "workflow_state.json"

    if not state_path.exists():
        if spec is None:
            raise WorkbenchError(ErrorCode.WORKFLOW_NOT_FOUND, "Workflow task was not found.")
        if spec.workspace_id != workspace_id or spec.task_name != task_name:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Workflow specification identity does not match arguments.")
        if spec.require_approval:
            raise WorkbenchError(
                ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
                "Workflow requires approval; run 'dftw workflow prepare' and 'dftw workflow approve' first.",
            )
        prepare_workflow(config, spec=spec)

    state = read_workflow_state(config, workspace_id, task_name)
    frozen_spec = _load_spec_from_disk(task_dir, state)
    if spec is not None and sha256_bytes(canonical_json_bytes(spec.model_dump(mode="json"))) != state.spec_sha256:
        raise WorkbenchError(
            ErrorCode.OUTPUT_EXISTS,
            "An existing workflow task has a different frozen specification.",
        )

    if state.state == WorkflowState.pending_approval:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_APPROVAL_REQUIRED,
            "Workflow is waiting for trusted local approval.",
        )
    if state.state in {WorkflowState.archived, WorkflowState.rejected}:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Workflow is already in terminal state {state.state.value}.",
        )
    if state.state == WorkflowState.pending_review:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Workflow is paused at pending_review judgment gates.",
        )
    if state.state == WorkflowState.failed and not resume:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "Workflow previously failed; inspect outputs and re-run with --resume.",
        )

    if state.require_approval:
        require_valid_approval(state, state.spec_sha256, allow_consumed_for_resume=resume)

    active_runtime = runtime if runtime is not None else Runtime(config)
    _check_required_plugins(active_runtime, _required_plugins_for_spec(frozen_spec))

    # Consume approval once upon entering execution.
    approval = state.approval
    if approval is not None and not approval.consumed:
        approval = approval.model_copy(update={"consumed": True, "consumed_at": utc_now()})

    started_state = state.model_copy(
        update={
            "state": WorkflowState.running,
            "approval": approval,
        }
    )
    state, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=started_state,
        event_type="workflow_resumed" if resume else "workflow_started",
        actor_kind=ActorKind.engine,
    )

    step_defs = _build_steps(frozen_spec, layout_paths)
    if isinstance(frozen_spec, DerivedInputsSpec):
        return _run_derived_inputs(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            task_dir=task_dir,
            frozen_spec=frozen_spec,
            state=state,
            step_defs=step_defs,
            active_runtime=active_runtime,
            resume=resume,
        )
    existing_by_id = {record.step_id: record for record in state.steps}
    step_records: dict[str, WorkflowStepRecord] = {
        step_id: existing_by_id.get(step_id, WorkflowStepRecord(step_id=step_id, command=command))
        for step_id, command, _params in step_defs
    }
    step_payloads: dict[str, dict[str, Any]] = {}
    exported_manifests = list(state.exported_manifests)
    sumo_manifests = list(state.sumo_manifests)
    exported_seen = {item.get("manifest_path") for item in exported_manifests}
    sumo_seen = {item.get("manifest_path") for item in sumo_manifests}

    for index, (step_id, command, params) in enumerate(step_defs, start=1):
        prior = step_records[step_id]
        artifact_rel = _step_relative(index, step_id)
        artifact_file = task_dir / Path(*safe_relative_path(artifact_rel).parts)

        reused = False
        if (
            resume
            and prior.status in _OK_STEP_STATUSES
            and prior.artifact_relative_path == artifact_rel
            and prior.artifact_sha256 is not None
            and artifact_file.is_file()
            and sha256_file(artifact_file) == prior.artifact_sha256
        ):
            payload = json.loads(artifact_file.read_text(encoding="utf-8"))
            if _check_reusable_export(output_root, command, exported_manifests, sumo_manifests, payload):
                reused = True
                step_payloads[step_id] = payload
                step_records[step_id] = prior.model_copy(update={"reused": True})
                updated = state.model_copy(
                    update={"steps": [step_records[s_id] for s_id, _cmd, _p in step_defs]}
                )
                state, _event = append_event_and_save_state(
                    config,
                    workspace_id=workspace_id,
                    task_name=task_name,
                    previous_state=state,
                    next_state=updated,
                    event_type="step_reused",
                    actor_kind=ActorKind.engine,
                    step_id=step_id,
                    command=command,
                    status=prior.status,
                    artifact_sha256=prior.artifact_sha256,
                )

        if reused:
            continue

        envelope = active_runtime.call(command, params)
        payload = envelope.to_jsonable()
        status = payload.get("status", "error")
        warnings = payload.get("warnings") if isinstance(payload.get("warnings"), list) else []
        step_bytes = canonical_json_bytes(payload)
        target_rel = (
            _failed_step_relative(task_dir, index, step_id)
            if status in {"invalid", "error"}
            else artifact_rel
        )
        published_rel, published_sha = publish_recipe_artifact(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            relative_path=target_rel,
            payload=step_bytes,
        )
        published_file = task_dir / Path(*safe_relative_path(published_rel).parts)
        if sha256_file(published_file) != published_sha:
            raise WorkbenchError(
                ErrorCode.OUTPUT_EXISTS,
                f"Existing step artifact for {step_id} disagrees with retry output.",
            )
        step_records[step_id] = WorkflowStepRecord(
            step_id=step_id,
            command=command,
            status=status,
            artifact_relative_path=published_rel,
            artifact_sha256=published_sha,
            warnings_count=len(warnings),
            reused=False,
            updated_at=utc_now(),
        )
        step_payloads[step_id] = payload

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        if status in _OK_STEP_STATUSES and command == "data_export.export_electronic":
            manifest_rel = data.get("manifest_path")
            if isinstance(manifest_rel, str) and manifest_rel not in exported_seen:
                manifest_file = output_root.joinpath(*safe_relative_path(manifest_rel).parts)
                manifest_sha = data.get("manifest_sha256")
                if not isinstance(manifest_sha, str) and manifest_file.is_file():
                    manifest_sha = sha256_file(manifest_file)
                exported_manifests.append(
                    {
                        "step_id": step_id,
                        "dataset": params.get("dataset"),
                        "format": params.get("format"),
                        "output_path": data.get("output_path"),
                        "manifest_path": manifest_rel,
                        "manifest_sha256": manifest_sha,
                    }
                )
                exported_seen.add(manifest_rel)
        elif status in _OK_STEP_STATUSES and command in {"sumo.dosplot", "sumo.bandplot"}:
            manifest_rel = data.get("manifest_path")
            if isinstance(manifest_rel, str) and manifest_rel not in sumo_seen:
                manifest_file = output_root.joinpath(*safe_relative_path(manifest_rel).parts)
                manifest_sha = sha256_file(manifest_file) if manifest_file.is_file() else None
                sumo_manifests.append(
                    {
                        "step_id": step_id,
                        "operation": command,
                        "manifest_path": manifest_rel,
                        "manifest_sha256": manifest_sha,
                        "verified": data.get("verified"),
                        "visual_reviewed": False,
                    }
                )
                sumo_seen.add(manifest_rel)

        ordered_steps = [step_records[s_id] for s_id, _cmd, _p in step_defs]
        if status in {"invalid", "error"}:
            failed_state = state.model_copy(
                update={
                    "state": WorkflowState.failed,
                    "execution_status": "failed",
                    "steps": ordered_steps,
                    "exported_manifests": exported_manifests,
                    "sumo_manifests": sumo_manifests,
                }
            )
            saved, _event = append_event_and_save_state(
                config,
                workspace_id=workspace_id,
                task_name=task_name,
                previous_state=state,
                next_state=failed_state,
                event_type="step_failed",
                actor_kind=ActorKind.engine,
                step_id=step_id,
                command=command,
                status=status,
                artifact_sha256=published_sha,
            )
            return _state_summary(saved, ok=False)

        running_state = state.model_copy(
            update={
                "steps": ordered_steps,
                "exported_manifests": exported_manifests,
                "sumo_manifests": sumo_manifests,
            }
        )
        state, _event = append_event_and_save_state(
            config,
            workspace_id=workspace_id,
            task_name=task_name,
            previous_state=state,
            next_state=running_state,
            event_type="step_completed",
            actor_kind=ActorKind.engine,
            step_id=step_id,
            command=command,
            status=status,
            artifact_sha256=published_sha,
        )

    ordered_steps = [step_records[s_id] for s_id, _cmd, _p in step_defs]
    statuses = {step.status for step in ordered_steps}
    if statuses <= {"ok"}:
        execution_status = "ok"
    elif "unknown" in statuses:
        execution_status = "unknown"
    else:
        execution_status = "partial"

    pending_gates = _determine_pending_gates(frozen_spec, step_payloads, execution_status, sumo_manifests)
    summary_payload = {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "workbench_version": WORKBENCH_VERSION,
        "workspace_id": workspace_id,
        "task_name": task_name,
        "recipe_name": frozen_spec.recipe_name,
        "recipe_version": frozen_spec.recipe_version,
        "spec_sha256": state.spec_sha256,
        "execution_status": execution_status,
        "visual_reviewed": False,
        "pending_gates": [gate.value for gate in pending_gates],
        "steps": [step.model_dump(mode="json") for step in ordered_steps],
        "source_files": _collect_source_files(step_payloads),
        "exported_manifests": exported_manifests,
        "sumo_manifests": sumo_manifests,
        "created_at": utc_now(),
    }
    summary_bytes = canonical_json_bytes(summary_payload)
    summary_rel, summary_sha = publish_recipe_artifact(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        relative_path=SUMMARY_RELATIVE,
        payload=summary_bytes,
    )

    spec_file = task_dir / Path(*safe_relative_path(SPEC_RELATIVE).parts)
    manifest_files: list[dict[str, Any]] = [
        {"relative_path": SPEC_RELATIVE, "size_bytes": spec_file.stat().st_size, "sha256": state.spec_sha256}
    ]
    for step in ordered_steps:
        if step.artifact_relative_path is not None and step.artifact_sha256 is not None:
            file_path = task_dir / Path(*safe_relative_path(step.artifact_relative_path).parts)
            manifest_files.append(
                {
                    "relative_path": step.artifact_relative_path,
                    "size_bytes": file_path.stat().st_size,
                    "sha256": step.artifact_sha256,
                }
            )
    manifest_files.append(
        {"relative_path": summary_rel, "size_bytes": len(summary_bytes), "sha256": summary_sha}
    )
    manifest_payload = {
        "schema_version": WORKFLOW_SCHEMA_VERSION,
        "workbench_version": WORKBENCH_VERSION,
        "workspace_id": workspace_id,
        "task_name": task_name,
        "recipe_name": frozen_spec.recipe_name,
        "recipe_version": frozen_spec.recipe_version,
        "spec_sha256": state.spec_sha256,
        "summary_sha256": summary_sha,
        "execution_status": execution_status,
        "pending_gates": [gate.value for gate in pending_gates],
        "files": manifest_files,
        "exported_manifests": exported_manifests,
        "sumo_manifests": sumo_manifests,
        "created_at": utc_now(),
    }
    manifest_bytes = canonical_json_bytes(manifest_payload)
    manifest_rel, manifest_sha = publish_recipe_artifact(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        relative_path=MANIFEST_RELATIVE,
        payload=manifest_bytes,
    )

    final_state = WorkflowState.pending_review if pending_gates else WorkflowState.archived
    completed_state = state.model_copy(
        update={
            "state": final_state,
            "execution_status": execution_status,
            "visual_reviewed": False,
            "pending_gates": pending_gates,
            "steps": ordered_steps,
            "manifest_relative_path": manifest_rel,
            "manifest_sha256": manifest_sha,
            "exported_manifests": exported_manifests,
            "sumo_manifests": sumo_manifests,
        }
    )
    saved, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=completed_state,
        event_type="workflow_paused_for_review" if pending_gates else "workflow_archived",
        actor_kind=ActorKind.engine,
        status=execution_status,
        artifact_sha256=manifest_sha,
    )
    return _state_summary(saved, ok=True)


def review_workflow(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    gate: JudgmentGate,
    decision: ReviewDecision,
    note: str,
    expected_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Record a human judgment decision bound to the frozen recipe manifest."""
    clean_note = note.strip() if isinstance(note, str) else ""
    if not clean_note or len(clean_note) > 1000:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "A review note of 1..1000 characters is required.")
    _output_root, task_dir, _paths = task_directory(config, workspace_id, task_name)
    state = read_workflow_state(config, workspace_id, task_name)
    if state.state != WorkflowState.pending_review:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Cannot review a workflow in state {state.state.value}.",
        )
    if state.manifest_sha256 is None:
        raise WorkbenchError(ErrorCode.WORKFLOW_STATE_INVALID, "Workflow has no frozen manifest to review.")
    manifest_file = task_dir / Path(*safe_relative_path(MANIFEST_RELATIVE).parts)
    if not manifest_file.is_file() or sha256_file(manifest_file) != state.manifest_sha256:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_VERIFICATION_FAILED,
            "Workflow manifest on disk does not match the recorded digest.",
        )
    if expected_manifest_sha256 is not None and expected_manifest_sha256 != state.manifest_sha256:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            "The provided manifest digest does not match this workflow task.",
        )
    if gate not in state.pending_gates:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Gate {gate.value} is not currently pending for this workflow.",
        )

    review = WorkflowReviewRecord(
        gate=gate,
        decision=decision,
        manifest_sha256=state.manifest_sha256,
        reviewed_at=utc_now(),
        actor_kind=ActorKind.trusted_local_human,
        note=clean_note,
    )
    reviews = [*state.reviews, review]

    if decision == ReviewDecision.rejected:
        next_record = state.model_copy(
            update={
                "state": WorkflowState.rejected,
                "pending_gates": [],
                "reviews": reviews,
            }
        )
    else:
        remaining = [item for item in state.pending_gates if item != gate]
        visual_reviewed = state.visual_reviewed or gate == JudgmentGate.visual_review
        next_record = state.model_copy(
            update={
                "state": WorkflowState.archived if not remaining else WorkflowState.pending_review,
                "pending_gates": remaining,
                "visual_reviewed": visual_reviewed,
                "reviews": reviews,
            }
        )

    saved, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=next_record,
        event_type="gate_reviewed",
        actor_kind=ActorKind.trusted_local_human,
        artifact_sha256=state.manifest_sha256,
        gate=gate,
        decision=decision,
        note=clean_note,
    )
    return _state_summary(saved, ok=True)


def link_compute_run(
    config: Config,
    *,
    workspace_id: str,
    task_name: str,
    run_id: str,
    compute_service: Any | None = None,
) -> dict[str, Any]:
    """Attach an offline-verified Slurm run archive reference to a workflow task."""
    task_directory(config, workspace_id, task_name)
    state = read_workflow_state(config, workspace_id, task_name)
    if state.state in {WorkflowState.archived, WorkflowState.rejected}:
        raise WorkbenchError(
            ErrorCode.WORKFLOW_STATE_INVALID,
            f"Cannot link a compute run to a workflow in terminal state {state.state.value}.",
        )
    service = compute_service
    if service is None:
        from ..compute_admin.service import ComputeService

        service = ComputeService(config)
    summary = service.verify_published_result(run_id)
    if not isinstance(summary, dict) or summary.get("run_id") != run_id:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Published compute run verification failed.")

    manifest_path_str = summary.get("manifest_path")
    manifest_file = canonical_path(Path(str(manifest_path_str))) if manifest_path_str else None
    if manifest_file is None or not manifest_file.is_file():
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Published compute result manifest is unavailable.")
    manifest_sha = sha256_file(manifest_file)
    plan_sha = str(summary.get("plan_sha256", ""))
    schema_version = str(summary.get("schema_version", ""))
    if _SHA256_RE.fullmatch(plan_sha) is None:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Verified compute plan digest is invalid.")

    if any(item.run_id == run_id and item.manifest_sha256 == manifest_sha for item in state.linked_compute_runs):
        return _state_summary(state, ok=True)

    linked = LinkedComputeRun(
        run_id=run_id,
        plan_sha256=plan_sha,
        manifest_sha256=manifest_sha,
        schema_version=schema_version,
        linked_at=utc_now(),
    )
    next_state_value = (
        WorkflowState.fetched
        if state.state in {WorkflowState.draft, WorkflowState.approved}
        else state.state
    )
    next_record = state.model_copy(
        update={
            "state": next_state_value,
            "linked_compute_runs": [*state.linked_compute_runs, linked],
        }
    )
    saved, _event = append_event_and_save_state(
        config,
        workspace_id=workspace_id,
        task_name=task_name,
        previous_state=state,
        next_state=next_record,
        event_type="compute_run_linked",
        actor_kind=ActorKind.trusted_local_cli,
        artifact_sha256=manifest_sha,
        note=run_id,
    )
    return _state_summary(saved, ok=True)
