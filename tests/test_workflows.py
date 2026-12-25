"""Unit and CLI tests for ADR 0028 deterministic workflows, task boards, and Policy Seam."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from test_compute_jobs import RESULT_FILES, RUN_ID, FakeAdapter, _complete_files, _make_environment, _terminal_run
from test_electronic_structure import _write_calculation
from test_vasp_stage_handoff import _make_calc

from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.models import ResultEnvelope, Status
from dft_workbench.core.runtime import Runtime
from dft_workbench.core.security import sha256_file
from dft_workbench.workflows import (
    ActorKind,
    ElectronicBundleSpec,
    JudgmentGate,
    RelaxToStaticSpec,
    ReviewDecision,
    WorkflowState,
    approve_workflow,
    link_compute_run,
    list_workflow_tasks,
    prepare_workflow,
    read_workflow_events,
    read_workflow_state,
    reject_workflow,
    review_workflow,
    run_workflow,
    verify_workflow_task,
)
from dft_workbench.workflows.policy import validate_transition
from dft_workbench.workspace_layout import init_user_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ID = "research"


def _hash_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _init_layout(config: Config, tmp_path: Path, workspace_id: str = WORKSPACE_ID) -> dict[str, Any]:
    return init_user_workspace(
        config,
        workspace_id=workspace_id,
        name="Workflow test workspace",
        inbox_root=tmp_path / "inboxes",
    )


def _setup_relax_static_inbox(config: Config, tmp_path: Path, *, relax_converged: bool = True) -> tuple[dict[str, Any], Path]:
    paths = _init_layout(config, tmp_path)
    inbox = Path(paths["inbox_path"])
    _make_calc(inbox, "relax", static=False, report=True, electronic_converged=relax_converged, ionic_converged=relax_converged)
    _make_calc(inbox, "static", static=True, report=True, electronic_converged=True, ionic_converged=True)
    return paths, inbox


def test_relax_to_static_end_to_end_and_review_gate(config: Config, tmp_path: Path) -> None:
    paths, inbox = _setup_relax_static_inbox(config, tmp_path)
    inbox_before = _hash_tree(inbox)

    spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-relax-static",
        relax_path="relax",
        static_path="static",
    )
    result = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gaas-relax-static", spec=spec)

    assert result["ok"] is True
    assert result["recipe_name"] == "relax_to_static"
    assert result["recipe_version"] == "1.0"
    assert result["state"] in {WorkflowState.pending_review.value, WorkflowState.archived.value}
    assert _hash_tree(inbox) == inbox_before

    task_dir = Path(paths["runs_path"]) / "gaas-relax-static"
    assert (task_dir / "workflow_state.json").is_file()
    assert (task_dir / "events.jsonl").is_file()
    assert (task_dir / "recipe" / "spec.json").is_file()
    assert (task_dir / "recipe" / "summary.json").is_file()
    assert (task_dir / "recipe" / "manifest.json").is_file()

    verified = verify_workflow_task(config, WORKSPACE_ID, "gaas-relax-static")
    assert verified["verified"] is True
    assert verified["steps_verified"] == 3
    assert verified["manifest_files_verified"] == 5

    events = read_workflow_events(config, WORKSPACE_ID, "gaas-relax-static")
    assert [event.seq for event in events] == list(range(1, len(events) + 1))

    if result["state"] == WorkflowState.pending_review.value:
        assert JudgmentGate.diagnosis.value in result["pending_gates"]
        reviewed = review_workflow(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="gaas-relax-static",
            gate=JudgmentGate.diagnosis,
            decision=ReviewDecision.approved_with_caveats,
            note="Reviewed convergence and byte-match handoff caveats.",
        )
        assert reviewed["state"] == WorkflowState.archived.value
        assert reviewed["pending_gates"] == []
        assert verify_workflow_task(config, WORKSPACE_ID, "gaas-relax-static")["verified"] is True


def test_relax_to_static_unconverged_opens_diagnosis_gate_and_missing_plugin_fails_before_start(
    config: Config, tmp_path: Path
) -> None:
    _setup_relax_static_inbox(config, tmp_path, relax_converged=False)

    # Missing optional plugin structure_analysis must fail before creating running state.
    opt_spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="needs-struct",
        relax_path="relax",
        static_path="static",
        include_structure_relaxation=True,
    )
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="needs-struct", spec=opt_spec)
    assert caught.value.code == ErrorCode.PLUGIN_DEPENDENCY_MISSING
    assert read_workflow_state(config, WORKSPACE_ID, "needs-struct").state == WorkflowState.draft

    # Running unconverged relax->static must pause at pending_review with diagnosis gate.
    basic_spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="unconverged-audit",
        relax_path="relax",
        static_path="static",
    )
    result = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="unconverged-audit", spec=basic_spec)
    assert result["state"] == WorkflowState.pending_review.value
    assert JudgmentGate.diagnosis.value in result["pending_gates"]
    assert result["visual_reviewed"] is False

    # Audit log must never leak review notes or paths.
    reviewed = review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="unconverged-audit",
        gate=JudgmentGate.diagnosis,
        decision=ReviewDecision.approved_with_caveats,
        note="SECRET_REVIEW_NOTE_DO_NOT_LOG",
    )
    assert reviewed["state"] == WorkflowState.archived.value
    audit_path = config.home / "logs" / "workbench.jsonl"
    if audit_path.is_file():
        audit_text = audit_path.read_text(encoding="utf-8")
        assert "SECRET_REVIEW_NOTE_DO_NOT_LOG" not in audit_text
        assert str(tmp_path) not in audit_text


def test_electronic_bundle_exports_validates_and_requires_visual_review_for_sumo(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config.set_enabled_plugins(["vasp", "electronic_structure", "data_export"])
    paths = _init_layout(config, tmp_path)
    inbox = Path(paths["inbox_path"])
    calc_dir = _write_calculation(inbox, fermi=1.25)
    calc_rel = calc_dir.relative_to(inbox).as_posix()
    inbox_before = _hash_tree(inbox)

    spec = ElectronicBundleSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-dos",
        calculation_path=calc_rel,
        energy_reference="file",
        export_datasets=["dos"],
        export_format="csv",
    )
    result = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gaas-dos", spec=spec)
    assert result["ok"] is True
    assert _hash_tree(inbox) == inbox_before
    assert len(result["exported_manifests"]) == 1
    export_manifest_rel = result["exported_manifests"][0]["manifest_path"]
    assert export_manifest_rel.startswith(f"{paths['deliverables_relative']}/gaas-dos/")

    verified = verify_workflow_task(config, WORKSPACE_ID, "gaas-dos", verify_exports=True)
    assert verified["verified"] is True
    assert verified["exports_verified"] == 1

    # Tampering exported CSV must be caught by --verify-exports.
    csv_file = config.security.output_root / result["exported_manifests"][0]["output_path"]
    csv_file.write_bytes(csv_file.read_bytes() + b"\n999,999\n")
    with pytest.raises(WorkbenchError) as caught:
        verify_workflow_task(config, WORKSPACE_ID, "gaas-dos", verify_exports=True)
    assert caught.value.code == ErrorCode.WORKFLOW_VERIFICATION_FAILED

    # Now exercise include_sumo_plot=True with a stubbed Runtime.call for sumo.dosplot/validate.
    sumo_rel_dir = "sumo/wf-gaas-dos-plot"
    sumo_dir = config.security.output_root / sumo_rel_dir
    sumo_dir.mkdir(parents=True)
    sumo_manifest_file = sumo_dir / "manifest.json"
    sumo_manifest_file.write_text(json.dumps({"verified": True, "visual_reviewed": False}), encoding="utf-8")
    sumo_manifest_rel = f"{sumo_rel_dir}/manifest.json"

    real_runtime = Runtime(config)
    original_call = real_runtime.call

    class _FakeSumoRuntime:
        def __init__(self, wrapped: Runtime) -> None:
            self._wrapped = wrapped

        def plugin_statuses(self) -> list[dict[str, Any]]:
            return [*self._wrapped.plugin_statuses(), {"name": "sumo", "status": "loaded"}]

        def ensure_plugin_loaded(self, name: str) -> bool:
            return name == "sumo" or self._wrapped.ensure_plugin_loaded(name)

        def call(self, command: str, params: dict[str, Any] | None = None) -> ResultEnvelope:
            if command == "sumo.dosplot":
                return ResultEnvelope(
                    command=command,
                    status=Status.OK,
                    data={
                        "manifest_path": sumo_manifest_rel,
                        "verified": True,
                        "numeric_readback": True,
                        "visual_reviewed": False,
                    },
                )
            if command == "sumo.validate":
                return ResultEnvelope(
                    command=command,
                    status=Status.OK,
                    data={"verified": True, "visual_reviewed": False},
                )
            return original_call(command, params)

    plot_spec = ElectronicBundleSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gaas-dos-plot",
        calculation_path=calc_rel,
        energy_reference="file",
        export_datasets=["dos"],
        export_format="csv",
        include_sumo_plot=True,
        sumo_operation="dosplot",
        sumo_filenames=[f"{calc_rel}/vasprun.xml"],
    )
    fake_runtime = _FakeSumoRuntime(real_runtime)
    plot_result = run_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="gaas-dos-plot",
        spec=plot_spec,
        runtime=fake_runtime,  # type: ignore[arg-type]
    )
    assert plot_result["state"] == WorkflowState.pending_review.value
    assert plot_result["visual_reviewed"] is False
    assert JudgmentGate.visual_review.value in plot_result["pending_gates"]

    # Clearing diagnosis (if present) must still leave visual_review pending and visual_reviewed False.
    for pending_gate in list(plot_result["pending_gates"]):
        if pending_gate == JudgmentGate.diagnosis.value:
            plot_result = review_workflow(
                config,
                workspace_id=WORKSPACE_ID,
                task_name="gaas-dos-plot",
                gate=JudgmentGate.diagnosis,
                decision=ReviewDecision.approved_with_caveats,
                note="Diagnosis reviewed.",
            )
            assert plot_result["visual_reviewed"] is False
            assert plot_result["state"] == WorkflowState.pending_review.value

    reviewed = review_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="gaas-dos-plot",
        gate=JudgmentGate.visual_review,
        decision=ReviewDecision.approved,
        note="Inspected rendered DOS figure.",
    )
    assert reviewed["visual_reviewed"] is True
    assert reviewed["state"] == WorkflowState.archived.value
    verified_plot = verify_workflow_task(
        config,
        WORKSPACE_ID,
        "gaas-dos-plot",
        verify_exports=True,
        runtime=fake_runtime,  # type: ignore[arg-type]
    )
    assert verified_plot["sumo_manifests_verified"] == 1
    assert verified_plot["visual_reviewed"] is True


def test_policy_seam_approval_gate_rejection_and_actor_restrictions(config: Config, tmp_path: Path) -> None:
    _setup_relax_static_inbox(config, tmp_path)

    spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="gated-task",
        relax_path="relax",
        static_path="static",
        require_approval=True,
    )
    # Direct run without prepare/approve fails closed.
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gated-task", spec=spec)
    assert caught.value.code == ErrorCode.WORKFLOW_APPROVAL_REQUIRED

    prepared = prepare_workflow(config, spec=spec)
    assert prepared["state"] == WorkflowState.pending_approval.value
    spec_sha = prepared["spec_sha256"]

    # Idempotent re-prepare returns same state; different spec fails with OUTPUT_EXISTS.
    assert prepare_workflow(config, spec=spec)["spec_sha256"] == spec_sha
    diff_spec = spec.model_copy(update={"periodic_axes": "ab"})
    with pytest.raises(WorkbenchError) as caught:
        prepare_workflow(config, spec=diff_spec)
    assert caught.value.code == ErrorCode.OUTPUT_EXISTS

    # Running before approval fails closed.
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gated-task")
    assert caught.value.code == ErrorCode.WORKFLOW_APPROVAL_REQUIRED

    # Wrong spec digest fails closed.
    with pytest.raises(WorkbenchError) as caught:
        approve_workflow(
            config,
            workspace_id=WORKSPACE_ID,
            task_name="gated-task",
            expected_spec_sha256="0" * 64,
        )
    assert caught.value.code == ErrorCode.WORKFLOW_STATE_INVALID

    # Engine cannot impersonate human approval or review exit.
    with pytest.raises(WorkbenchError) as caught:
        validate_transition(WorkflowState.pending_approval, WorkflowState.approved, actor_kind=ActorKind.engine)
    assert caught.value.code == ErrorCode.WORKFLOW_STATE_INVALID
    with pytest.raises(WorkbenchError) as caught:
        validate_transition(WorkflowState.pending_review, WorkflowState.archived, actor_kind=ActorKind.trusted_local_cli)
    assert caught.value.code == ErrorCode.WORKFLOW_STATE_INVALID

    approved = approve_workflow(
        config,
        workspace_id=WORKSPACE_ID,
        task_name="gated-task",
        expected_spec_sha256=spec_sha,
        reason="Looks valid.",
    )
    assert approved["state"] == WorkflowState.approved.value

    # Tampering recipe/spec.json after approval blocks execution.
    spec_file = (
        config.security.output_root
        / "user-workspace"
        / WORKSPACE_ID
        / "runs"
        / "gated-task"
        / "recipe"
        / "spec.json"
    )
    original_bytes = spec_file.read_bytes()
    spec_file.write_bytes(original_bytes + b" ")
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gated-task")
    assert caught.value.code == ErrorCode.WORKFLOW_STATE_INVALID
    spec_file.write_bytes(original_bytes)

    executed = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="gated-task")
    assert executed["approval"]["consumed"] is True

    # Rejection flow reaches terminal rejected state.
    reject_spec = spec.model_copy(update={"task_name": "rejected-task"})
    prepare_workflow(config, spec=reject_spec)
    rejected = reject_workflow(config, workspace_id=WORKSPACE_ID, task_name="rejected-task", reason="Wrong k-mesh.")
    assert rejected["state"] == WorkflowState.rejected.value
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="rejected-task")
    assert caught.value.code == ErrorCode.WORKFLOW_STATE_INVALID


def test_resume_reuses_verified_steps_and_verify_detects_tampering(config: Config, tmp_path: Path) -> None:
    paths, _inbox = _setup_relax_static_inbox(config, tmp_path)
    real_runtime = Runtime(config)
    original_call = real_runtime.call
    calls: list[str] = []
    fail_once = {"flag": True}

    class _FlakyRuntime:
        def plugin_statuses(self) -> list[dict[str, Any]]:
            return real_runtime.plugin_statuses()

        def ensure_plugin_loaded(self, name: str) -> bool:
            return real_runtime.ensure_plugin_loaded(name)

        def call(self, command: str, params: dict[str, Any] | None = None) -> ResultEnvelope:
            calls.append(command)
            if command == "vasp.check_stage_handoff" and fail_once["flag"]:
                fail_once["flag"] = False
                return ResultEnvelope(
                    command=command,
                    status=Status.ERROR,
                    errors=[{"code": "INTERNAL_ERROR", "message": "Transient test failure."}],
                )
            return original_call(command, params)

    spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="resume-task",
        relax_path="relax",
        static_path="static",
    )
    flaky = _FlakyRuntime()
    first = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="resume-task", spec=spec, runtime=flaky)  # type: ignore[arg-type]
    assert first["ok"] is False
    assert first["state"] == WorkflowState.failed.value
    assert calls == ["vasp.check_convergence", "vasp.check_stage_handoff"]
    assert verify_workflow_task(config, WORKSPACE_ID, "resume-task")["verified"] is True

    # Calling run without --resume fails closed.
    with pytest.raises(WorkbenchError) as caught:
        run_workflow(config, workspace_id=WORKSPACE_ID, task_name="resume-task", runtime=flaky)  # type: ignore[arg-type]
    assert caught.value.code == ErrorCode.WORKFLOW_STATE_INVALID

    # Resuming reuses step 1 (relax_convergence) and retries step 2 cleanly.
    calls.clear()
    resumed = run_workflow(config, workspace_id=WORKSPACE_ID, task_name="resume-task", resume=True, runtime=flaky)  # type: ignore[arg-type]
    assert resumed["ok"] is True
    assert resumed["steps"][0]["reused"] is True
    assert calls == ["vasp.check_stage_handoff", "vasp.check_convergence"]
    assert verify_workflow_task(config, WORKSPACE_ID, "resume-task")["verified"] is True

    # Tamper 1: mutate one step JSON artifact.
    task_dir = Path(paths["runs_path"]) / "resume-task"
    step_file = task_dir / "recipe" / "steps" / "01-relax_convergence.json"
    saved_step = step_file.read_bytes()
    step_file.write_bytes(saved_step + b" ")
    with pytest.raises(WorkbenchError) as caught:
        verify_workflow_task(config, WORKSPACE_ID, "resume-task")
    assert caught.value.code == ErrorCode.WORKFLOW_VERIFICATION_FAILED
    step_file.write_bytes(saved_step)

    # Tamper 2: break events.jsonl hash chain.
    events_file = task_dir / "events.jsonl"
    saved_events = events_file.read_text(encoding="utf-8")
    lines = saved_events.splitlines()
    first_event = json.loads(lines[0])
    first_event["note"] = "tampered"
    lines[0] = json.dumps(first_event)
    events_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(WorkbenchError) as caught:
        verify_workflow_task(config, WORKSPACE_ID, "resume-task")
    assert caught.value.code == ErrorCode.WORKFLOW_VERIFICATION_FAILED
    events_file.write_text(saved_events, encoding="utf-8")

    # Tamper 3: forge visual_reviewed=True in workflow_state.json without a bound review record.
    state_file = task_dir / "workflow_state.json"
    saved_state = state_file.read_text(encoding="utf-8")
    tampered_state = json.loads(saved_state)
    tampered_state["visual_reviewed"] = True
    state_file.write_text(json.dumps(tampered_state), encoding="utf-8")
    with pytest.raises(WorkbenchError) as caught:
        verify_workflow_task(config, WORKSPACE_ID, "resume-task")
    assert caught.value.code == ErrorCode.WORKFLOW_VERIFICATION_FAILED
    state_file.write_text(saved_state, encoding="utf-8")


def test_task_name_guards_and_link_compute_run(config: Config, tmp_path: Path) -> None:
    _init_layout(config, tmp_path)
    for bad_name in ("../escape", "CON", "aux.txt", "has space", "trailing.", ""):
        with pytest.raises(WorkbenchError):
            list_workflow_tasks(config, WORKSPACE_ID)  # workspace exists
            prepare_workflow(
                config,
                spec=RelaxToStaticSpec(
                    workspace_id=WORKSPACE_ID,
                    task_name=bad_name,
                    relax_path="relax",
                    static_path="static",
                ),
            )

    # Link an offline-verified Slurm compute run archive.
    compute_env = tmp_path / "compute-env"
    compute_env.mkdir()
    compute_config, _home, _output = _make_environment(compute_env)
    fake = FakeAdapter(files=_complete_files(RESULT_FILES))
    _artifact, compute_service = _terminal_run(compute_config, fake)
    compute_service.fetch(RUN_ID)
    _init_layout(compute_config, compute_env)

    spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="linked-run-task",
        relax_path="relax",
        static_path="static",
    )
    prepare_workflow(compute_config, spec=spec)
    linked = link_compute_run(
        compute_config,
        workspace_id=WORKSPACE_ID,
        task_name="linked-run-task",
        run_id=RUN_ID,
        compute_service=compute_service,
    )
    assert linked["state"] == WorkflowState.fetched.value
    assert len(linked["linked_compute_runs"]) == 1
    assert linked["linked_compute_runs"][0]["run_id"] == RUN_ID

    listed = list_workflow_tasks(compute_config, WORKSPACE_ID)
    assert any(item["task_name"] == "linked-run-task" for item in listed["tasks"])


def test_link_compute_run_allows_multiple_runs_in_fetched_state(config: Config, tmp_path: Path) -> None:
    compute_env = tmp_path / "compute-multi"
    compute_env.mkdir()
    compute_config, _home, _output = _make_environment(compute_env)
    fake = FakeAdapter(files=_complete_files(RESULT_FILES), submit_receipt={"job_id": "12345", "cluster": None})
    _artifact1, compute_service = _terminal_run(compute_config, fake, run_id=RUN_ID)
    compute_service.fetch(RUN_ID)

    run_id_2 = "fedcba9876543210fedcba9876543210"
    fake.submit_receipt = {"job_id": "12346", "cluster": None}
    _terminal_run(compute_config, fake, run_id=run_id_2)
    compute_service.fetch(run_id_2)

    paths = _init_layout(compute_config, compute_env)
    spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="multi-link-task",
        relax_path="relax",
        static_path="static",
    )
    prepare_workflow(compute_config, spec=spec)

    # 1. draft -> fetched (run 1)
    linked1 = link_compute_run(
        compute_config,
        workspace_id=WORKSPACE_ID,
        task_name="multi-link-task",
        run_id=RUN_ID,
        compute_service=compute_service,
    )
    assert linked1["state"] == WorkflowState.fetched.value
    assert [item["run_id"] for item in linked1["linked_compute_runs"]] == [RUN_ID]
    v1 = verify_workflow_task(compute_config, WORKSPACE_ID, "multi-link-task")
    assert v1["verified"] is True
    assert v1["events_verified"] == 2

    # 2. fetched -> fetched (run 2)
    linked2 = link_compute_run(
        compute_config,
        workspace_id=WORKSPACE_ID,
        task_name="multi-link-task",
        run_id=run_id_2,
        compute_service=compute_service,
    )
    assert linked2["state"] == WorkflowState.fetched.value
    assert [item["run_id"] for item in linked2["linked_compute_runs"]] == [RUN_ID, run_id_2]
    v2 = verify_workflow_task(compute_config, WORKSPACE_ID, "multi-link-task")
    assert v2["verified"] is True
    assert v2["events_verified"] == 3

    # 3. re-linking run 1 is idempotent
    linked_dup = link_compute_run(
        compute_config,
        workspace_id=WORKSPACE_ID,
        task_name="multi-link-task",
        run_id=RUN_ID,
        compute_service=compute_service,
    )
    assert [item["run_id"] for item in linked_dup["linked_compute_runs"]] == [RUN_ID, run_id_2]
    v_dup = verify_workflow_task(compute_config, WORKSPACE_ID, "multi-link-task")
    assert v_dup["events_verified"] == 3

    # 4. pending_approval stays blocked
    prepare_workflow(
        compute_config,
        spec=RelaxToStaticSpec(
            workspace_id=WORKSPACE_ID,
            task_name="gated-task",
            relax_path="relax",
            static_path="static",
            require_approval=True,
        ),
    )
    with pytest.raises(WorkbenchError) as exc_gated:
        link_compute_run(
            compute_config,
            workspace_id=WORKSPACE_ID,
            task_name="gated-task",
            run_id=RUN_ID,
            compute_service=compute_service,
        )
    assert exc_gated.value.code == ErrorCode.WORKFLOW_STATE_INVALID

    # 5. rejected and archived terminal states stay blocked
    reject_workflow(compute_config, workspace_id=WORKSPACE_ID, task_name="gated-task", reason="Test rejection.")
    with pytest.raises(WorkbenchError) as exc_rej:
        link_compute_run(
            compute_config,
            workspace_id=WORKSPACE_ID,
            task_name="gated-task",
            run_id=RUN_ID,
            compute_service=compute_service,
        )
    assert exc_rej.value.code == ErrorCode.WORKFLOW_STATE_INVALID

    compute_config.set_enabled_plugins(["vasp"])
    inbox = Path(paths["inbox_path"])
    _make_calc(inbox, "relax", static=False, report=True, electronic_converged=True, ionic_converged=True)
    _make_calc(inbox, "static", static=True, report=True, electronic_converged=True, ionic_converged=True)
    archived_spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_ID,
        task_name="archived-task",
        relax_path="relax",
        static_path="static",
    )
    prepare_workflow(compute_config, spec=archived_spec)
    ran = run_workflow(compute_config, workspace_id=WORKSPACE_ID, task_name="archived-task")
    if ran["state"] == WorkflowState.pending_review.value:
        for gate in ran["pending_gates"]:
            review_workflow(
                compute_config,
                workspace_id=WORKSPACE_ID,
                task_name="archived-task",
                gate=JudgmentGate(gate),
                decision=ReviewDecision.approved,
                note="Cleared for test archive.",
            )
    assert read_workflow_state(compute_config, WORKSPACE_ID, "archived-task").state == WorkflowState.archived
    with pytest.raises(WorkbenchError) as exc_arch:
        link_compute_run(
            compute_config,
            workspace_id=WORKSPACE_ID,
            task_name="archived-task",
            run_id=RUN_ID,
            compute_service=compute_service,
        )
    assert exc_arch.value.code == ErrorCode.WORKFLOW_STATE_INVALID


@pytest.mark.subprocess
def test_workflow_cli_end_to_end_subprocess(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cfg_path = home / "config.toml"
    home.mkdir()
    config = Config.load(home=home, config_path=cfg_path)
    config.ensure_home()
    paths = _init_layout(config, tmp_path)
    inbox = Path(paths["inbox_path"])
    _make_calc(inbox, "relax", static=False, report=True, electronic_converged=True, ionic_converged=True)
    _make_calc(inbox, "static", static=True, report=True, electronic_converged=True, ionic_converged=True)

    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(home)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")

    def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "dft_workbench", "--home", str(home), "--config", str(cfg_path), "--json", *args],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    prep = _run_cli(
        "workflow",
        "prepare",
        WORKSPACE_ID,
        "--task",
        "cli-task",
        "--recipe",
        "relax_to_static",
        "--relax-path",
        "relax",
        "--static-path",
        "static",
        "--require-approval",
    )
    assert prep.returncode == 0, prep.stderr
    prep_json = json.loads(prep.stdout)
    assert prep_json["state"] == "pending_approval"

    # Non-interactive approve without --spec-sha256 must fail closed.
    bad_approve = _run_cli("workflow", "approve", WORKSPACE_ID, "--task", "cli-task")
    assert bad_approve.returncode == 2

    approved = _run_cli(
        "workflow",
        "approve",
        WORKSPACE_ID,
        "--task",
        "cli-task",
        "--spec-sha256",
        prep_json["spec_sha256"],
        "--reason",
        "CLI test approval",
    )
    assert approved.returncode == 0, approved.stderr

    ran = _run_cli("workflow", "run", WORKSPACE_ID, "--task", "cli-task")
    assert ran.returncode == 0, ran.stderr
    ran_json = json.loads(ran.stdout)

    status = _run_cli("workflow", "status", WORKSPACE_ID, "--task", "cli-task")
    assert status.returncode == 0, status.stderr
    assert json.loads(status.stdout)["state"] == ran_json["state"]

    listing = _run_cli("workflow", "list", WORKSPACE_ID)
    assert listing.returncode == 0, listing.stderr
    assert any(item["task_name"] == "cli-task" for item in json.loads(listing.stdout)["tasks"])

    verified = _run_cli("workflow", "verify", WORKSPACE_ID, "--task", "cli-task")
    assert verified.returncode == 0, verified.stderr
    assert json.loads(verified.stdout)["verified"] is True
