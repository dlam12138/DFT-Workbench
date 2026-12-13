from __future__ import annotations

import importlib
import json
import subprocess
import sys
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest
import tomli_w

from dft_workbench.core.audit import AuditLogger
from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.runtime import Runtime
from dft_workbench.plugins.knowledge.parsers import parse_pdf


def _records(home: Path) -> tuple[bytes, list[dict]]:
    raw = (home / "logs" / "workbench.jsonl").read_bytes()
    return raw, [json.loads(line) for line in raw.splitlines()]


def _assert_correlated(result, records: list[dict]) -> dict:
    event_id = result.errors[0].details["event_id"]
    assert len(event_id) == 32
    assert any(character not in "0123456789abcdef" for character in event_id) is False
    match = next(record for record in records if record["event_id"] == event_id)
    assert match["event"] == "command"
    assert match["phase"] == "result"
    assert match["status"] == result.status.value
    assert match["duration_ms"] >= 0
    assert match["error_code"] == result.errors[0].code
    return match


def test_runtime_audit_writes_only_allowlisted_metadata(tmp_path: Path) -> None:
    home = tmp_path / "home"
    config = Config.load(home=home)
    config.set_enabled_plugins(["vasp", "data_export", "electronic_structure", "sumo"])
    runtime = Runtime(config)
    body = "BODY-BEGIN-研究正文\nBODY-END"
    success = runtime.call("core.echo", {"message": body})
    assert success.data["message"] == body

    markers = [
        "F04_SHORT_TOKEN_CANARY",
        r"C:\Users\Synthetic\private\canary.vasp",
        r"\\server\share\private\canary.vasp",
        "/home/synthetic/private/canary.vasp",
        "研究正文-不会写入审计日志",
    ]
    short_exception = " | ".join(markers)
    long_exception = "PREFIX_SENTINEL-" + ("x" * 650) + "-SUFFIX_SENTINEL"

    def raise_short(_context, _params):
        raise RuntimeError(short_exception)

    def raise_long(_context, _params):
        raise RuntimeError(long_exception)

    def raise_nested(_context, _params):
        try:
            raise OSError(short_exception)
        except OSError as inner:
            raise RuntimeError(long_exception) from inner

    for handler in (raise_short, raise_long, raise_nested):
        runtime.registry._commands["core.echo"].handler = handler
        result = runtime.call("core.echo", {"message": "synthetic"})
        assert result.status.value == "error"
        assert result.errors[0].code == ErrorCode.INTERNAL_ERROR
        assert result.errors[0].message == "Command execution failed."

    runtime.registry._commands["core.echo"].handler = lambda _context, _params: {"ok": True}
    runtime._context("vasp").log(" | ".join(markers + [long_exception]))
    unknown_command = runtime.call("unregistered-" + markers[0], {})
    unknown_tool = runtime.call_mcp_tool("unregistered-" + markers[0], {})
    unknown_argument = runtime.call("core.echo", {"unknown-" + markers[0]: "synthetic"})
    known_error = runtime.call("core.echo", {"message": 17})
    finite_error = runtime.call(
        "sumo.bandstats",
        {
            "workspace_id": "unused",
            "filenames": ["unused.xml"],
            "degeneracy_tol": float("inf"),
        },
    )

    assert unknown_command.command == unknown_tool.command == "unregistered"
    assert unknown_command.errors[0].message == "Unknown command."
    assert unknown_tool.errors[0].message == "Tool is not exposed by the current configuration."
    assert unknown_argument.errors[0].message == "Unknown argument(s)."
    assert markers[0] not in unknown_argument.errors[0].message
    assert known_error.errors[0].code == ErrorCode.ARGUMENT_INVALID
    assert finite_error.errors[0].code == ErrorCode.ARGUMENT_INVALID

    raw, records = _records(home)
    assert records
    assert all(json.loads(line) == record for line, record in zip(raw.splitlines(), records, strict=True))
    for marker in markers + [long_exception, "PREFIX_SENTINEL", "SUFFIX_SENTINEL"]:
        assert marker.encode("utf-8") not in raw
    allowed_fields = {
        "ts",
        "event",
        "phase",
        "command",
        "plugin",
        "status",
        "duration_ms",
        "error_code",
        "event_id",
        "exception_category",
    }
    for record in records:
        assert set(record) <= allowed_fields
        assert record["event_id"]
        if record["event"] == "command":
            assert record["phase"] == "result"
            assert record["status"] in {"ok", "partial", "unknown", "invalid", "error"}
            assert type(record["duration_ms"]) is int and record["duration_ms"] >= 0
        elif record["event"] in {
            "vasp_plugin_loaded", "data_export_plugin_loaded", "electronic_structure_plugin_loaded"
        }:
            assert record["phase"] == "registration"
        elif record["event"] == "plugin_diagnostic_omitted":
            assert record["phase"] == "registration"
        else:
            pytest.fail(f"Unexpected audit event code: {record['event']}")

    for result in (unknown_command, unknown_tool, unknown_argument, known_error, finite_error):
        _assert_correlated(result, records)
    failures = [record for record in records if record.get("exception_category") == "unexpected"]
    assert len(failures) == 3
    assert all(record["error_code"] == ErrorCode.INTERNAL_ERROR for record in failures)
    assert {
        "vasp_plugin_loaded", "data_export_plugin_loaded", "electronic_structure_plugin_loaded"
    } <= {record["event"] for record in records}


def test_audit_sink_rejects_unapproved_fields_and_values(tmp_path: Path) -> None:
    logger = AuditLogger(tmp_path / "home")
    logger.set_registered_commands({"core.echo": "core"})
    base = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "event": "command",
        "phase": "result",
        "command": "core.echo",
        "plugin": "core",
        "status": "ok",
        "duration_ms": 0,
        "event_id": logger.new_event_id(),
    }
    assert logger._write(base)
    before = logger.path.read_bytes()
    canary = "SINK_FIELD_CANARY"
    for key, value in (
        ("message", canary),
        ("event", canary),
        ("phase", canary),
        ("command", canary),
        ("plugin", canary),
        ("status", canary),
        ("error_code", canary),
        ("exception_category", canary),
        ("event_id", canary),
        ("ts", canary),
        ("duration_ms", True),
    ):
        record = dict(base)
        record[key] = value
        assert not logger._write(record), key
        assert logger.path.read_bytes() == before
    record = dict(base)
    record["duration_ms"] = -1
    assert not logger._write(record)
    record = dict(base)
    record["arbitrary"] = "ignored"
    assert not logger._write(record)
    record = dict(base, plugin="vasp")
    assert not logger._write(record)
    assert logger.path.read_bytes() == before


def test_audit_sink_enforces_each_events_exact_field_schema(tmp_path: Path) -> None:
    logger = AuditLogger(tmp_path / "home")
    logger.set_registered_commands({"core.echo": "core"})
    common = {
        "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "phase": "result",
    }
    records = [
        {
            **common,
            "event": "command",
            "command": "core.echo",
            "plugin": "core",
            "status": "ok",
            "duration_ms": 7,
            "event_id": logger.new_event_id(),
        },
        {
            **common,
            "event": "command",
            "command": "core.echo",
            "plugin": "core",
            "status": "error",
            "duration_ms": 9,
            "error_code": "INTERNAL_ERROR",
            "exception_category": "unexpected",
            "event_id": logger.new_event_id(),
        },
        {
            **common,
            "event": "plugin_diagnostic_omitted",
            "phase": "registration",
            "plugin": "core",
            "status": "ok",
            "event_id": logger.new_event_id(),
        },
        {
            **common,
            "event": "vasp_plugin_loaded",
            "phase": "registration",
            "plugin": "vasp",
            "status": "ok",
            "event_id": logger.new_event_id(),
        },
        {
            **common,
            "event": "data_export_plugin_loaded",
            "phase": "registration",
            "plugin": "data_export",
            "status": "ok",
            "event_id": logger.new_event_id(),
        },
        {
            **common,
            "event": "electronic_structure_plugin_loaded",
            "phase": "registration",
            "plugin": "electronic_structure",
            "status": "ok",
            "event_id": logger.new_event_id(),
        },
        {
            **common,
            "event": "plugin_initialization_failed",
            "phase": "registration",
            "plugin": "unregistered",
            "status": "error",
            "error_code": "PLUGIN_INIT_FAILED",
            "exception_category": "unexpected",
            "event_id": logger.new_event_id(),
        },
    ]
    for record in records:
        assert logger._write(record)

    before = logger.path.read_bytes()
    stored = [json.loads(line) for line in before.splitlines()]
    assert stored and {record["event"] for record in stored} == {
        "command",
        "plugin_diagnostic_omitted",
        "vasp_plugin_loaded",
        "data_export_plugin_loaded",
        "electronic_structure_plugin_loaded",
        "plugin_initialization_failed",
    }
    assert {record["event_id"] for record in stored} == {record["event_id"] for record in records}
    assert any(record.get("error_code") == "INTERNAL_ERROR" for record in stored)
    assert any(record.get("error_code") == "PLUGIN_INIT_FAILED" for record in stored)

    allowed_fields = {
        "command": {
            "ts", "event", "phase", "event_id", "command", "plugin", "status", "duration_ms",
            "error_code", "exception_category",
        },
        "plugin_diagnostic_omitted": {"ts", "event", "phase", "event_id", "plugin", "status"},
        "vasp_plugin_loaded": {"ts", "event", "phase", "event_id", "plugin", "status"},
        "data_export_plugin_loaded": {"ts", "event", "phase", "event_id", "plugin", "status"},
        "electronic_structure_plugin_loaded": {"ts", "event", "phase", "event_id", "plugin", "status"},
        "plugin_initialization_failed": {
            "ts", "event", "phase", "event_id", "plugin", "status", "error_code", "exception_category",
        },
    }
    cross_event_values = {
        "command": "core.echo",
        "duration_ms": 17,
        "error_code": "INTERNAL_ERROR",
        "exception_category": "unexpected",
    }
    bad_values = {
        "ts": "F04_TIMESTAMP_VALUE_CANARY",
        "event": "F04_EVENT_VALUE_CANARY",
        "phase": "F04_PHASE_VALUE_CANARY",
        "event_id": "F04_EVENT_ID_VALUE_CANARY",
        "command": "F04_COMMAND_VALUE_CANARY",
        "plugin": "F04_PLUGIN_VALUE_CANARY",
        "status": "F04_STATUS_VALUE_CANARY",
        "duration_ms": True,
        "error_code": "F04_ERROR_CODE_VALUE_CANARY",
        "exception_category": "F04_EXCEPTION_CATEGORY_VALUE_CANARY",
    }
    for record in records:
        schema = allowed_fields[record["event"]]
        candidate = dict(record, unapproved_metadata="SYNTHETIC_F04_UNKNOWN_FIELD_CANARY")
        assert not logger._write(candidate), record["event"]
        assert logger.path.read_bytes() == before
        for field, value in cross_event_values.items():
            if field not in schema:
                candidate = dict(record, **{field: value})
                assert not logger._write(candidate), (record["event"], field)
                assert logger.path.read_bytes() == before
        for field, value in bad_values.items():
            if field not in schema:
                continue
            candidate = dict(record, **{field: value})
            assert not logger._write(candidate), (record["event"], field)
            assert logger.path.read_bytes() == before

    diagnostic = next(record for record in records if record["event"] == "plugin_diagnostic_omitted")
    for field, canary in (
        ("command", "SYNTHETIC_F04_SINK_METADATA_CANARY"),
        ("duration_ms", "SYNTHETIC_F04_SINK_METADATA_CANARY"),
        ("message", "SYNTHETIC_F04_SINK_METADATA_CANARY"),
    ):
        candidate = dict(diagnostic, **{field: canary})
        assert not logger._write(candidate), field
        assert logger.path.read_bytes() == before
    for line in before.splitlines():
        assert json.loads(line)
    assert b"SYNTHETIC_F04_SINK_METADATA_CANARY" not in before


def test_plugin_partial_registration_failure_is_safe_and_correlated(tmp_path: Path, monkeypatch) -> None:
    plugin_root = tmp_path / "plugins"
    plugin_dir = plugin_root / "partial_plugin"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        '\n'.join(
            [
                'schema_version = "1.0"',
                'name = "partial_plugin"',
                'version = "0.1.0"',
                'api_version = "1"',
                'kind = "engine"',
                'description = "synthetic plugin fixture"',
                'entrypoint = "dft_workbench.plugins.partial_plugin.plugin:register"',
                'depends = []',
                'optional_dependencies = []',
            ]
        ),
        encoding="utf-8",
    )
    config = Config.load(home=tmp_path / "home")
    config.set_enabled_plugins(["partial_plugin"])
    short_canary = "PLUGIN_SHORT_CANARY"
    long_canary = "PLUGIN_PREFIX-" + ("z" * 600) + "-PLUGIN_SUFFIX"

    def register(registry, _context):
        registry.command("partial_plugin.ping", lambda _ctx, _params: {"ok": True})
        registry.register_tool(
            "partial_plugin",
            "partial_plugin.ping",
            {"description": "synthetic", "parameters": {}, "required": []},
        )
        try:
            raise LookupError(short_canary)
        except LookupError as inner:
            raise RuntimeError(long_canary) from inner

    plugin_module = types.SimpleNamespace(register=register)
    original_import = importlib.import_module

    def import_module(name: str, package: str | None = None):
        if name == "dft_workbench.plugins.partial_plugin.plugin":
            return plugin_module
        return original_import(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module)
    runtime = Runtime(config, plugin_root=plugin_root)
    status = next(item for item in runtime.plugin_statuses() if item["name"] == "partial_plugin")
    assert status["status"] == "failed"
    assert status["error_code"] == ErrorCode.PLUGIN_INIT_FAILED
    assert status["error"] == "Plugin initialization failed."
    assert status["event_id"]
    assert all(item.name != "partial_plugin.ping" for item in runtime.registry.commands())
    with pytest.raises(WorkbenchError):
        runtime.registry.get_tool_for_mcp("partial_plugin_ping")
    error = next(item for item in runtime.plugin_errors if item.code == ErrorCode.PLUGIN_INIT_FAILED)
    assert error.details["event_id"] == status["event_id"]
    raw, records = _records(config.home)
    assert short_canary.encode() not in raw
    assert long_canary.encode() not in raw
    event = next(record for record in records if record["event_id"] == status["event_id"])
    assert event == {
        "ts": event["ts"],
        "event": "plugin_initialization_failed",
        "phase": "registration",
        "plugin": "unregistered",
        "status": "error",
        "error_code": "PLUGIN_INIT_FAILED",
        "exception_category": "unexpected",
        "event_id": status["event_id"],
    }


def test_unwritable_audit_sink_does_not_change_result_or_emit_fallback(tmp_path: Path, capsys) -> None:
    config = Config.load(home=tmp_path / "home")
    config.set_enabled_plugins([])
    runtime = Runtime(config)
    runtime.audit.path.parent.write_text("sink-blocker", encoding="utf-8")

    def fail(_context, _params):
        raise RuntimeError("NO_STDERR_FALLBACK_CANARY")

    runtime.registry._commands["core.echo"].handler = fail
    result = runtime.call("core.echo", {})
    captured = capsys.readouterr()
    assert result.status.value == "error"
    assert result.errors[0].code == ErrorCode.INTERNAL_ERROR
    assert result.errors[0].details["event_id"]
    assert captured.out == captured.err == ""


@pytest.mark.subprocess
def test_pdf_worker_output_does_not_reflect_synthetic_path(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/knowledge/pdf_worker.py"
    canary = "PDF_PATH_CANARY"
    missing_path = tmp_path / f"{canary}.pdf"
    request = {"input": str(missing_path), "render_dir": str(tmp_path / "render")}
    completed = subprocess.run(
        [sys.executable, "-s", str(worker), json.dumps(request)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0
    assert canary not in completed.stdout + completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is False
    assert payload["reason"] in {"pdf_backend_unavailable", "pdf_parse_failed"}

    with pytest.raises(WorkbenchError) as caught:
        parse_pdf(missing_path, python_executable=sys.executable)
    assert caught.value.code in {ErrorCode.KNOWLEDGE_PDF_UNAVAILABLE, ErrorCode.KNOWLEDGE_PARSE_FAILED}
    assert canary not in caught.value.message
    assert caught.value.details == {}


@pytest.mark.subprocess
def test_ocr_worker_rejects_invalid_request_without_echo(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/knowledge/ocr_worker.py"
    canary = "OCR_REQUEST_CANARY"
    completed = subprocess.run(
        [sys.executable, "-s", str(worker), json.dumps({"images": canary})],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0
    assert canary not in completed.stdout + completed.stderr
    assert json.loads(completed.stdout) == {"ok": False, "reason": "invalid request", "unavailable": True}


@pytest.mark.subprocess
def test_sumo_worker_failure_artifact_does_not_echo_request(tmp_path: Path) -> None:
    worker = Path(__file__).parents[1] / "src/dft_workbench/plugins/sumo/worker.py"
    run = tmp_path / "sumo-run"
    run.mkdir()
    canary = "SUMO_REQUEST_CANARY"
    request = {
        "input_root": str(run / "inputs"),
        "output_root": str(run),
        "parameters": {"plot_types": [], "synthetic_canary": canary},
    }
    request_path = run / "request.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-I", str(worker), str(request_path)],
        cwd=run,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    result_bytes = (run / ".result.json").read_bytes()
    assert completed.returncode == 1
    assert canary not in completed.stdout + completed.stderr
    assert canary.encode() not in result_bytes
    result = json.loads(result_bytes)
    assert result["error"] in {"CALCULATION_INVALID", "PLOT_BACKEND_UNAVAILABLE", "PLOT_BACKEND_FAILED"}
    assert "reason" not in result
def test_audit_timestamp_is_bounded_service_utc_milliseconds(tmp_path: Path) -> None:
    logger = AuditLogger(tmp_path / "home")
    logger.set_registered_commands({"core.echo": "core"})
    record = {
        "ts": logger._timestamp(),
        "event": "command",
        "phase": "result",
        "command": "core.echo",
        "plugin": "core",
        "status": "ok",
        "duration_ms": 0,
        "event_id": logger.new_event_id(),
    }
    assert len(record["ts"]) == 29
    assert logger._write(record)
    before = logger.path.read_bytes()

    invalid_timestamps = (
        "2026-11-17T00:00:00.1234569876543210123456789+00:00",
        "2026-11-17 00:00:00.000+00:00",
        "2026-11-17_00:00:00.000+00:00",
        "2026-11-17T00:00:00.000",
        "2026-11-17T00:00:00.000Z",
        "2026-11-17T00:00:00.000-05:00",
        "2026-02-30T00:00:00.000+00:00",
        "٢٠٢٦-11-17T00:00:00.000+00:00",
        "2026-11-17☃00:00:00.000+00:00",
        "2026-11-17T00:00:00.000+00:0x",
    )
    for timestamp in invalid_timestamps:
        assert not logger._write(dict(record, ts=timestamp)), timestamp
        assert logger.path.read_bytes() == before

    assert not logger._write(dict(record, duration_ms=10**400))
    assert logger.path.read_bytes() == before
    stored = [json.loads(line) for line in before.splitlines()]
    assert len(stored) == 1
    assert stored[0]["event_id"] == record["event_id"]
    assert stored[0]["ts"] == record["ts"]


def test_compute_jobs_runtime_audit_records_owner_and_hides_inputs(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    remote_canary = "/scratch/AUDIT_REMOTE_PATH_CANARY/inputs/static"
    local_canary = home / "AUDIT_LOCAL_PATH_CANARY_known_hosts"
    local_canary.write_text("example.invalid ssh-ed25519 AAAA\n", encoding="utf-8")
    identity = home / "id_ed25519"
    identity.write_text("not-a-real-key\n", encoding="utf-8")
    payload = {
        "schema_version": "1.0",
        "profiles": {
            "site": {
                "host": "cluster.example.invalid",
                "port": 22,
                "user": "researcher",
                "known_hosts": str(local_canary),
                "identity_file": str(identity),
                "remote_run_root": "/scratch/AUDIT_REMOTE_PATH_CANARY/dftw",
                "partition": "compute",
                "account": "project-123",
                "vasp_executable": "/opt/vasp/6.5/bin/vasp_std",
                "timeout_seconds": 30,
                "max_result_mib": 256,
                "max_nodes": 8,
                "max_mpi_ranks": 64,
                "max_threads_per_rank": 8,
                "max_memory_mib_per_node": 64_000,
                "max_walltime_min": 1440,
                "input_sets": {"static": remote_canary},
            }
        },
    }
    (home / "compute.toml").write_text(tomli_w.dumps(payload), encoding="utf-8")
    config = Config.load(home=home)
    config.set_enabled_plugins(["compute_jobs"])
    runtime = Runtime(config)

    status = next(item for item in runtime.plugin_statuses() if item["name"] == "compute_jobs")
    assert status["status"] == "loaded"
    assert set(status["commands"]) == {
        "compute_jobs.prepare",
        "compute_jobs.profiles",
        "compute_jobs.status",
    }

    success = runtime.call("compute_jobs.profiles", {})
    assert success.status.value == "ok"
    assert success.data["profiles"][0]["profile_id"] == "site"

    failure = runtime.call(
        "compute_jobs.prepare",
        {
            "profile_id": "site",
            "input_set_id": "static",
            "memory_mib_per_node": 64_001,
            "walltime_min": 30,
        },
    )
    assert failure.status.value == "invalid"
    assert failure.errors[0].code == ErrorCode.ARGUMENT_INVALID

    invalid_request = runtime.call("compute_jobs.status", {"run_id": "AUDIT_RUN_ID_CANARY"})
    assert invalid_request.status.value == "invalid"
    assert invalid_request.errors[0].code == ErrorCode.ARGUMENT_INVALID

    raw, records = _records(home)
    for canary in (
        "AUDIT_REMOTE_PATH_CANARY",
        "AUDIT_LOCAL_PATH_CANARY",
        "AUDIT_RUN_ID_CANARY",
        "cluster.example.invalid",
        "researcher",
        "project-123",
    ):
        assert canary.encode() not in raw

    allowed_fields = {
        "ts",
        "event",
        "phase",
        "command",
        "plugin",
        "status",
        "duration_ms",
        "error_code",
        "event_id",
        "exception_category",
    }
    for record in records:
        assert set(record) <= allowed_fields
        assert record["event_id"]

    load_event = next(
        record
        for record in records
        if record["event"] == "plugin_diagnostic_omitted" and record["plugin"] == "compute_jobs"
    )
    assert load_event["phase"] == "registration"

    success_event = next(record for record in records if record.get("command") == "compute_jobs.profiles")
    assert success_event["plugin"] == "compute_jobs"
    assert success_event["event"] == "command"
    assert success_event["status"] == "ok"

    failure_event = next(record for record in records if record.get("command") == "compute_jobs.prepare")
    assert failure_event["plugin"] == "compute_jobs"
    assert failure_event["status"] == "invalid"
    assert failure_event["error_code"] == ErrorCode.ARGUMENT_INVALID
    assert failure_event["exception_category"] == "workbench_error"
    assert failure_event["event_id"] == failure.errors[0].details["event_id"]

    request_event = next(record for record in records if record.get("command") == "compute_jobs.status")
    assert request_event["plugin"] == "compute_jobs"
    assert request_event["status"] == "invalid"
    assert request_event["error_code"] == ErrorCode.ARGUMENT_INVALID
    assert request_event["event_id"] == invalid_request.errors[0].details["event_id"]


def test_compute_jobs_plugin_failure_is_attributed_without_inputs(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    config = Config.load(home=home)
    config.set_enabled_plugins(["compute_jobs"])
    canary = "COMPUTE_PLUGIN_INIT_CANARY"

    def register(_registry, _context):
        raise RuntimeError(canary)

    plugin_module = types.SimpleNamespace(register=register)
    original_import = importlib.import_module

    def import_module(name: str, package: str | None = None):
        if name == "dft_workbench.plugins.compute_jobs.plugin":
            return plugin_module
        return original_import(name, package)

    monkeypatch.setattr(importlib, "import_module", import_module)
    runtime = Runtime(config)
    status = next(item for item in runtime.plugin_statuses() if item["name"] == "compute_jobs")
    assert status["status"] == "failed"
    assert status["error_code"] == ErrorCode.PLUGIN_INIT_FAILED
    assert status["event_id"]

    raw, records = _records(config.home)
    assert canary.encode() not in raw
    event = next(record for record in records if record["event_id"] == status["event_id"])
    assert event == {
        "ts": event["ts"],
        "event": "plugin_initialization_failed",
        "phase": "registration",
        "plugin": "compute_jobs",
        "status": "error",
        "error_code": "PLUGIN_INIT_FAILED",
        "exception_category": "unexpected",
        "event_id": status["event_id"],
    }


def test_all_builtin_plugins_record_command_and_registration_audit_events(tmp_path: Path) -> None:
    home = tmp_path / "home"
    config = Config.load(home=home)
    plugins = [
        "vasp",
        "data_export",
        "electronic_structure",
        "convergence",
        "structure_analysis",
        "catalysis",
        "thermodynamics",
        "qe",
        "sumo",
        "knowledge",
    ]
    config.set_enabled_plugins(plugins)
    runtime = Runtime(config)

    for command, params in (
        ("catalysis.adsorption_energy", {}),
        ("convergence.analyze", {}),
        ("qe.inspect_calculation", {}),
        ("structure_analysis.distance", {}),
        ("thermodynamics.harmonic", {}),
    ):
        result = runtime.call(command, params)
        assert result.status.value == "invalid"

    _, records = _records(home)
    recorded_commands = {record.get("command"): record for record in records if record.get("event") == "command"}
    for command in (
        "catalysis.adsorption_energy",
        "convergence.analyze",
        "qe.inspect_calculation",
        "structure_analysis.distance",
        "thermodynamics.harmonic",
    ):
        assert command in recorded_commands
        assert recorded_commands[command]["plugin"] == command.split(".", 1)[0]
        assert recorded_commands[command]["error_code"] == ErrorCode.ARGUMENT_INVALID
