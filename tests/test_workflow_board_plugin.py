"""Tests for ADR 0030 optional read-only workflow_board MCP projection plugin."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from test_vasp_stage_handoff import _make_calc

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode
from dft_workbench.core.models import ResultEnvelope, Status
from dft_workbench.core.runtime import Runtime
from dft_workbench.core.security import sha256_file
from dft_workbench.workflows import (
    DerivedInputsSpec,
    JudgmentGate,
    RelaxToStaticSpec,
    ReviewDecision,
    approve_workflow,
    prepare_workflow,
    reject_workflow,
    review_workflow,
    run_workflow,
)
from dft_workbench.workspace_layout import init_user_workspace

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_A = "proj-a"
WORKSPACE_B = "proj-b"
APPROVAL_SECRET = "SECRET_APPROVAL_REASON_CANARY_9f1a"
REVIEW_SECRET = "SECRET_REVIEW_NOTE_CANARY_7b2c"
EVENT_SECRET = "SECRET_REJECT_NOTE_CANARY_4d8e"


def _hash_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _init_project(config: Config, tmp_path: Path, workspace_id: str) -> tuple[dict[str, Any], Path]:
    paths = init_user_workspace(
        config,
        workspace_id=workspace_id,
        name=f"Workspace {workspace_id}",
        inbox_root=tmp_path / "inboxes",
    )
    inbox = Path(paths["inbox_path"])
    _make_calc(inbox, "relax", static=False, report=True, electronic_converged=True, ionic_converged=True)
    _make_calc(inbox, "static", static=True, report=True, electronic_converged=True, ionic_converged=True)
    return paths, inbox


def _mcp_session(home: Path, config_path: Path):
    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(home)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-m",
            "dft_workbench",
            "--home",
            str(home),
            "--config",
            str(config_path),
            "mcp",
            "serve",
        ],
        cwd=REPO_ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
    )
    messages: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            messages.put(json.loads(line))
        messages.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    seq = {"value": 0}

    def send(payload: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", **payload}) + "\n")
        proc.stdin.flush()

    def request(method: str, params: dict[str, Any]) -> dict[str, Any]:
        seq["value"] += 1
        current = seq["value"]
        send({"id": current, "method": method, "params": params})
        while True:
            response = messages.get(timeout=60)
            assert response is not None, proc.stderr.read() if proc.stderr else ""
            if response.get("id") == current:
                assert "error" not in response, response
                return response["result"]

    def close() -> None:
        if proc.stdin is not None:
            proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
            raise
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    request(
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "workflow-board-test", "version": "1"},
        },
    )
    send({"method": "notifications/initialized", "params": {}})
    return request, close, proc


def test_workflow_board_default_disabled_and_starter_unchanged(config: Config) -> None:
    default_tools = {tool["name"] for tool in Runtime(config).list_tools()}
    assert len(default_tools) == 23
    assert "workflow_board_list" not in default_tools
    assert "workflow_board_status" not in default_tools

    config.set_enabled_plugins(["knowledge"])
    starter_tools = {tool["name"] for tool in Runtime(config).list_tools()}
    assert starter_tools == {"core_echo", "knowledge_search", "knowledge_read"}


def test_workflow_board_projection_filters_pause_reasons_and_redaction(config: Config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "data_export", "workflow_board"])
    paths, inbox = _init_project(config, tmp_path, WORKSPACE_A)
    runs_dir = Path(paths["runs_path"])

    # 1. pending_approval
    pending_spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_A,
        task_name="task-pending-approval",
        relax_path="relax",
        static_path="static",
        require_approval=True,
    )
    prepare_workflow(config, spec=pending_spec)

    # 2. rejected with secret event note
    rejected_spec = pending_spec.model_copy(update={"task_name": "task-rejected"})
    prepare_workflow(config, spec=rejected_spec)
    reject_workflow(config, workspace_id=WORKSPACE_A, task_name="task-rejected", reason=EVENT_SECRET)

    # 3. approved -> executed -> reviewed -> archived with secret approval/review notes
    archived_spec = pending_spec.model_copy(update={"task_name": "task-archived"})
    prep_arch = prepare_workflow(config, spec=archived_spec)
    approve_workflow(
        config,
        workspace_id=WORKSPACE_A,
        task_name="task-archived",
        expected_spec_sha256=prep_arch["spec_sha256"],
        reason=APPROVAL_SECRET,
    )
    ran_arch = run_workflow(config, workspace_id=WORKSPACE_A, task_name="task-archived")
    for gate_name in list(ran_arch["pending_gates"]):
        review_workflow(
            config,
            workspace_id=WORKSPACE_A,
            task_name="task-archived",
            gate=JudgmentGate(gate_name),
            decision=ReviewDecision.approved_with_caveats,
            note=REVIEW_SECRET,
        )

    # 4. derived_inputs pending_review with input_review gate
    derived_spec = DerivedInputsSpec(
        workspace_id=WORKSPACE_A,
        task_name="task-derived",
        source_calculation_path="static",
        calculation_type="static",
        scan_mode="single",
        potcar_aliases={"Si": "Si"},
        encut_ev=400.0,
        kmesh=[4, 4, 4],
    )
    prep_derived = prepare_workflow(config, spec=derived_spec)
    approve_workflow(
        config,
        workspace_id=WORKSPACE_A,
        task_name="task-derived",
        expected_spec_sha256=prep_derived["spec_sha256"],
        reason=APPROVAL_SECRET,
    )
    run_workflow(config, workspace_id=WORKSPACE_A, task_name="task-derived")

    # 5. failed execution
    real_runtime = Runtime(config)
    original_call = real_runtime.call

    class _FailHandoffRuntime:
        def plugin_statuses(self) -> list[dict[str, Any]]:
            return real_runtime.plugin_statuses()

        def ensure_plugin_loaded(self, name: str) -> bool:
            return real_runtime.ensure_plugin_loaded(name)

        def call(self, command: str, params: dict[str, Any] | None = None) -> ResultEnvelope:
            if command == "vasp.check_stage_handoff":
                return ResultEnvelope(
                    command=command,
                    status=Status.ERROR,
                    errors=[{"code": "INTERNAL_ERROR", "message": "Injected failure."}],
                )
            return original_call(command, params)

    failed_spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_A,
        task_name="task-failed",
        relax_path="relax",
        static_path="static",
    )
    run_workflow(
        config,
        workspace_id=WORKSPACE_A,
        task_name="task-failed",
        spec=failed_spec,
        runtime=_FailHandoffRuntime(),  # type: ignore[arg-type]
    )

    runs_before = _hash_tree(runs_dir)
    inbox_before = _hash_tree(inbox)

    workbench = Workbench(config)

    # Full list + pagination
    page1 = workbench.call("workflow_board.list", workspace_id=WORKSPACE_A, limit=2, offset=0)
    assert page1.status == Status.OK
    assert page1.data["total_tasks"] == 5
    assert page1.data["returned"] == 2
    assert page1.data["truncated"] is True
    assert page1.data["next_offset"] == 2
    assert page1.data["read_only_projection"] is True

    page2 = workbench.call("workflow_board.list", workspace_id=WORKSPACE_A, limit=2, offset=2)
    assert page2.data["returned"] == 2
    assert page2.data["next_offset"] == 4

    page3 = workbench.call("workflow_board.list", workspace_id=WORKSPACE_A, limit=2, offset=4)
    assert page3.data["returned"] == 1
    assert page3.data["truncated"] is False
    assert page3.data["next_offset"] is None

    # Filtering by state and recipe_name
    filtered = workbench.call(
        "workflow_board.list",
        workspace_id=WORKSPACE_A,
        state="pending_review",
        recipe_name="derived_inputs",
    )
    assert [item["task_name"] for item in filtered.data["tasks"]] == ["task-derived"]

    # Pause reasons and strict non-disclosure checks
    forbidden = (
        APPROVAL_SECRET,
        REVIEW_SECRET,
        EVENT_SECRET,
        str(tmp_path),
        paths["inbox_path"],
        paths["runs_path"],
        paths["deliverables_path"],
    )

    pending_res = workbench.call("workflow_board.status", workspace_id=WORKSPACE_A, task_name="task-pending-approval")
    assert pending_res.status == Status.OK
    assert pending_res.data["pause_reasons"][0]["kind"] == "approval_gate"
    assert pending_res.data["pause_reasons"][0]["gate"] == "spec_approval"
    assert pending_res.data["events_verified"] is False
    assert pending_res.data["events"] == []

    derived_res = workbench.call(
        "workflow_board.status",
        workspace_id=WORKSPACE_A,
        task_name="task-derived",
        include_events=True,
        events_limit=2,
    )
    assert derived_res.status == Status.OK
    assert any(item["kind"] == "judgment_gate" and item["gate"] == "input_review" for item in derived_res.data["pause_reasons"])
    assert derived_res.data["events_verified"] is True
    assert derived_res.data["events_returned"] == 2
    assert derived_res.data["events_truncated"] is True
    assert "note" not in derived_res.data["events"][0]
    assert "reason" not in derived_res.data["approval"]

    failed_res = workbench.call("workflow_board.status", workspace_id=WORKSPACE_A, task_name="task-failed")
    assert failed_res.data["pause_reasons"][0]["kind"] == "execution_failed"
    assert "stage_handoff" in failed_res.data["pause_reasons"][0]["failed_steps"]

    rejected_res = workbench.call(
        "workflow_board.status",
        workspace_id=WORKSPACE_A,
        task_name="task-rejected",
        include_events=True,
    )
    assert rejected_res.data["pause_reasons"][0]["kind"] == "terminal_rejected"

    archived_res = workbench.call(
        "workflow_board.status",
        workspace_id=WORKSPACE_A,
        task_name="task-archived",
        include_events=True,
    )
    assert archived_res.data["pause_reasons"] == []
    assert all("note" not in review for review in archived_res.data["reviews"])

    for payload in (page1, page2, page3, filtered, pending_res, derived_res, failed_res, rejected_res, archived_res):
        serialized = json.dumps(payload.to_jsonable(), ensure_ascii=False)
        for canary in forbidden:
            assert canary not in serialized

    audit_log = config.home / "logs" / "workbench.jsonl"
    if audit_log.is_file():
        audit_text = audit_log.read_text(encoding="utf-8")
        for canary in forbidden:
            assert canary not in audit_text
        assert "workflow_board_plugin_loaded" in audit_text
        assert "workflow_board.list" in audit_text
        assert "workflow_board.status" in audit_text

    # Read-only immutability check
    assert _hash_tree(runs_dir) == runs_before
    assert _hash_tree(inbox) == inbox_before


def test_workflow_board_handles_corrupt_state_tampered_events_and_bad_names(config: Config, tmp_path: Path) -> None:
    config.set_enabled_plugins(["vasp", "data_export", "workflow_board"])
    paths, _inbox = _init_project(config, tmp_path, WORKSPACE_A)
    runs_dir = Path(paths["runs_path"])

    spec = RelaxToStaticSpec(
        workspace_id=WORKSPACE_A,
        task_name="valid-task",
        relax_path="relax",
        static_path="static",
        require_approval=True,
    )
    prepare_workflow(config, spec=spec)

    # Create a malformed task board directory
    bad_dir = runs_dir / "corrupt-task"
    bad_dir.mkdir(parents=True)
    (bad_dir / "workflow_state.json").write_text("{not-json", encoding="utf-8")

    workbench = Workbench(config)
    listed = workbench.call("workflow_board.list", workspace_id=WORKSPACE_A)
    assert listed.status == Status.PARTIAL
    assert listed.warnings
    assert any(item["task_name"] == "corrupt-task" and item["code"] == ErrorCode.WORKFLOW_STATE_INVALID for item in listed.data["issues"])

    corrupt_status = workbench.call("workflow_board.status", workspace_id=WORKSPACE_A, task_name="corrupt-task")
    assert corrupt_status.status == Status.INVALID
    assert corrupt_status.errors[0].code == ErrorCode.WORKFLOW_STATE_INVALID

    missing = workbench.call("workflow_board.status", workspace_id=WORKSPACE_A, task_name="missing-task")
    assert missing.status == Status.INVALID
    assert missing.errors[0].code == ErrorCode.WORKFLOW_NOT_FOUND

    for bad_name in ("../escape", "CON", "aux.txt", "trailing.", "has space"):
        invalid = workbench.call("workflow_board.status", workspace_id=WORKSPACE_A, task_name=bad_name)
        assert invalid.status == Status.INVALID
        assert invalid.errors[0].code == ErrorCode.ARGUMENT_INVALID

    # Tamper events.jsonl and confirm include_events=True rejects it
    events_path = runs_dir / "valid-task" / "events.jsonl"
    first_event = json.loads(events_path.read_text(encoding="utf-8").splitlines()[0])
    first_event["note"] = "tampered"
    events_path.write_text(json.dumps(first_event) + "\n", encoding="utf-8")
    tampered = workbench.call(
        "workflow_board.status",
        workspace_id=WORKSPACE_A,
        task_name="valid-task",
        include_events=True,
    )
    assert tampered.status == Status.INVALID
    assert tampered.errors[0].code == ErrorCode.WORKFLOW_STATE_INVALID


@pytest.mark.subprocess
def test_workflow_board_cli_and_mcp_parity_and_frozen_snapshot_isolation(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cfg_path = home / "config.toml"
    home.mkdir()
    config = Config.load(home=home, config_path=cfg_path)
    config.set_enabled_plugins(["vasp", "data_export", "workflow_board"])
    config.save()

    paths_a, _inbox_a = _init_project(config, tmp_path, WORKSPACE_A)
    spec_a = RelaxToStaticSpec(
        workspace_id=WORKSPACE_A,
        task_name="mcp-task",
        relax_path="relax",
        static_path="static",
        require_approval=True,
    )
    prepare_workflow(config, spec=spec_a)

    # Python vs CLI parity
    py_list = Workbench.from_config(config_path=cfg_path, home=home).call("workflow_board.list", workspace_id=WORKSPACE_A).to_jsonable()
    py_status = Workbench.from_config(config_path=cfg_path, home=home).call(
        "workflow_board.status",
        workspace_id=WORKSPACE_A,
        task_name="mcp-task",
        include_events=True,
    ).to_jsonable()

    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(home)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    cli_status = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "dft_workbench",
            "--home",
            str(home),
            "--config",
            str(cfg_path),
            "--json",
            "call",
            "workflow_board.status",
            "--params",
            json.dumps({"workspace_id": WORKSPACE_A, "task_name": "mcp-task", "include_events": True}),
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert cli_status.returncode == 0, cli_status.stderr
    assert json.loads(cli_status.stdout) == py_status

    # MCP stdio parity + frozen snapshot privilege-escalation check
    request, close, proc = _mcp_session(home, cfg_path)
    try:
        listed_tools = request("tools/list", {})["tools"]
        by_name = {tool["name"]: tool for tool in listed_tools}
        assert "workflow_board_list" in by_name
        assert "workflow_board_status" in by_name
        assert by_name["workflow_board_list"]["annotations"]["readOnlyHint"] is True
        assert by_name["workflow_board_status"]["annotations"]["readOnlyHint"] is True

        # Register workspace B on disk AFTER the MCP server started.
        _paths_b, _inbox_b = _init_project(config, tmp_path, WORKSPACE_B)
        prepare_workflow(
            config,
            spec=RelaxToStaticSpec(
                workspace_id=WORKSPACE_B,
                task_name="late-task",
                relax_path="relax",
                static_path="static",
                require_approval=True,
            ),
        )

        # Workspace A (in startup snapshot) succeeds with exact parity.
        mcp_list_a = request("tools/call", {"name": "workflow_board_list", "arguments": {"workspace_id": WORKSPACE_A}})
        assert not mcp_list_a.get("isError")
        assert json.loads(mcp_list_a["content"][0]["text"]) == py_list

        mcp_status_a = request(
            "tools/call",
            {
                "name": "workflow_board_status",
                "arguments": {"workspace_id": WORKSPACE_A, "task_name": "mcp-task", "include_events": True},
            },
        )
        assert not mcp_status_a.get("isError")
        mcp_status_payload = json.loads(mcp_status_a["content"][0]["text"])
        assert mcp_status_payload == py_status
        assert paths_a["runs_path"] not in mcp_status_a["content"][0]["text"]

        # Workspace B (registered after startup) MUST be denied with WORKSPACE_NOT_FOUND.
        denied_list = request("tools/call", {"name": "workflow_board_list", "arguments": {"workspace_id": WORKSPACE_B}})
        assert denied_list.get("isError") is True
        assert json.loads(denied_list["content"][0]["text"])["errors"][0]["code"] == ErrorCode.WORKSPACE_NOT_FOUND

        denied_status = request(
            "tools/call",
            {"name": "workflow_board_status", "arguments": {"workspace_id": WORKSPACE_B, "task_name": "late-task"}},
        )
        assert denied_status.get("isError") is True
        assert json.loads(denied_status["content"][0]["text"])["errors"][0]["code"] == ErrorCode.WORKSPACE_NOT_FOUND
    finally:
        close()
    assert proc.returncode == 0
