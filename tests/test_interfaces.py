from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import tomli_w

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.interfaces import cli

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "src"


def _run_dftw(home: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-B", "-m", "dft_workbench", "--home", str(home), *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )


def test_python_api_calls_registry(dftw_home: Path) -> None:
    workbench = Workbench.from_config(home=dftw_home)
    result = workbench.call("core.echo", message="python")
    assert result.status.value == "ok"
    assert result.data["message"] == "python"
    result = workbench.call("vasp.plugin_info")
    assert result.status.value == "ok"
    assert "inspect_calculation" in result.data["capabilities"]


def test_python_api_same_error_shape(dftw_home: Path) -> None:
    result = Workbench.from_config(home=dftw_home).call("core.echo", message="")
    assert result.status.value == "invalid"
    assert result.errors[0].code == "ARGUMENT_INVALID"


@pytest.mark.subprocess
def test_cli_calls_same_command(dftw_home: Path) -> None:
    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "core.echo",
            "--params",
            '{"message":"cli"}',
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == "ok"
    assert payload["data"]["message"] == "cli"


@pytest.mark.subprocess
def test_workspace_cli_init_paths_and_collect_sumo_json(dftw_home: Path, tmp_path: Path) -> None:
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["sumo"])
    output_root = config.security.output_root
    run_root = output_root / "sumo" / "cli-fixture"
    run_root.mkdir(parents=True)
    (run_root / "plot.png").write_bytes(b"synthetic plot\n")
    (run_root / "data.csv").write_text("energy,dos\n0,1\n", encoding="utf-8")
    (run_root / "validation.json").write_text('{"numeric_readback":true}\n', encoding="utf-8")
    output_files = []
    for name in ("plot.png", "data.csv", "validation.json"):
        path = run_root / name
        output_files.append(
            {
                "relative_path": f"sumo/cli-fixture/{name}",
                "size_bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    manifest_relative = "sumo/cli-fixture/manifest.json"
    (run_root / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "kind": "sumo.plot",
                "status": "partial",
                "output_files": output_files,
                "validation_path": "sumo/cli-fixture/validation.json",
            }
        ),
        encoding="utf-8",
    )

    initialized = _run_dftw(
        dftw_home,
        "--json",
        "workspace",
        "init",
        "--id",
        "cli-project",
        "--name",
        "CLI project",
        "--inbox-root",
        str(tmp_path / "inboxes"),
    )
    assert initialized.returncode == 0, initialized.stderr
    init_payload = json.loads(initialized.stdout)
    assert init_payload["workspace_id"] == "cli-project"
    assert Path(init_payload["inbox_path"]).is_dir()

    listed = _run_dftw(dftw_home, "--json", "workspace", "paths", "cli-project")
    assert listed.returncode == 0, listed.stderr
    paths_payload = json.loads(listed.stdout)
    assert paths_payload["inbox_path"] == init_payload["inbox_path"]
    assert Path(paths_payload["runs_path"]).is_dir()
    assert Path(paths_payload["deliverables_path"]).is_dir()

    collected = _run_dftw(
        dftw_home,
        "--json",
        "workspace",
        "collect",
        "cli-project",
        "--task",
        "dos-plot",
        "--sumo-manifest",
        manifest_relative,
    )
    assert collected.returncode == 0, collected.stderr
    collect_payload = json.loads(collected.stdout)
    assert collect_payload["task_name"] == "dos-plot"
    assert {item["relative_path"] for item in collect_payload["files"]} == {
        "plot.png",
        "data.csv",
        "validation.json",
    }
    assert (Path(paths_payload["deliverables_path"]) / "dos-plot" / "collection_manifest.json").is_file()


@pytest.mark.subprocess
def test_workspace_collect_run_id_dispatch_and_argument_errors(
    dftw_home: Path,
    tmp_path: Path,
) -> None:
    from test_compute_jobs import (
        BAND_RESULT_FILES,
        RUN_ID,
        FakeAdapter,
        _complete_files,
        _make_environment,
        _terminal_run,
    )

    from dft_workbench.workspace_layout import init_user_workspace

    config, home, _output_root = _make_environment(tmp_path, enabled=("compute_jobs",))
    fake = FakeAdapter(files=_complete_files(BAND_RESULT_FILES))
    _artifact, service = _terminal_run(config, fake, result_set="band")
    service.fetch(RUN_ID)
    paths = init_user_workspace(config, workspace_id="run-id-project", inbox_root=tmp_path / "inboxes")
    completed = _run_dftw(
        home,
        "--json",
        "workspace",
        "collect",
        "run-id-project",
        "--task",
        "relax",
        "--run-id",
        RUN_ID,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["workspace_id"] == "run-id-project"
    assert payload["task_name"] == "relax"
    assert len(payload["files"]) == len(BAND_RESULT_FILES) + 3
    assert (Path(paths["runs_path"]) / "relax" / RUN_ID / "collection_manifest.json").is_file()

    prefix = ["--home", str(dftw_home), "--json", "workspace", "collect", "project"]
    for arguments in (
        [*prefix, "--task", "relax"],
        [*prefix, "--task", "relax", "--run-id", RUN_ID, "--sumo-manifest", "sumo/manifest.json"],
        [*prefix, "--run-id", RUN_ID],
    ):
        with pytest.raises(SystemExit) as caught:
            cli.main(arguments)
        assert caught.value.code == 2

    with pytest.raises(SystemExit) as missing_workspace_id:
        cli.main(["--home", str(dftw_home), "--json", "workspace", "init"])
    assert missing_workspace_id.value.code == 2


@pytest.mark.parametrize("exit_code", [0, 1, 2])
def test_setup_check_cli_returns_diagnostic_exit_code_without_runtime(
    dftw_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exit_code: int,
) -> None:
    observed: dict[str, object] = {}

    def run_check(**kwargs: object) -> dict[str, object]:
        observed.update(kwargs)
        return {
            "schema_version": "1.0",
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "component": "compute",
            "checks": [],
        }

    monkeypatch.setattr(cli, "run_setup_check", run_check)
    monkeypatch.setattr(cli, "_runtime", lambda _args: pytest.fail("setup check must not create a Runtime"))
    monkeypatch.setattr(cli, "_config", lambda _args: pytest.fail("setup check must not load Config in the CLI"))
    home = tmp_path / "not-created-home"
    config_path = tmp_path / "config.toml"
    result = cli.main(
        [
            "--home",
            str(home),
            "--config",
            str(config_path),
            "--json",
            "setup",
            "check",
            "--component",
            "compute",
            "--profile",
            "site",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert result == exit_code
    assert payload["exit_code"] == exit_code
    assert observed == {
        "home": home,
        "config_path": config_path,
        "component": "compute",
        "profile_id": "site",
    }


@pytest.mark.subprocess
def test_setup_check_leaves_empty_home_for_starter_init(tmp_path: Path) -> None:
    empty_home = tmp_path / "setup-check-home"
    checked = _run_dftw(empty_home, "setup", "check")
    assert checked.returncode in {0, 1}, checked.stderr
    assert not empty_home.exists() or not any(empty_home.iterdir())

    initialized = _run_dftw(empty_home, "starter", "init")
    assert initialized.returncode == 0, initialized.stderr
    assert (empty_home / "config.toml").is_file()


@pytest.mark.subprocess
def test_setup_sumo_no_probe_persists_and_reads_back_config(tmp_path: Path) -> None:
    home = tmp_path / "sumo-setup-home"
    configured = _run_dftw(
        home,
        "--json",
        "setup",
        "sumo",
        "--python-executable",
        sys.executable,
        "--no-probe",
    )
    assert configured.returncode == 0, configured.stderr
    payload = json.loads(configured.stdout)
    assert payload["saved"] is True
    assert payload["probe_status"] == "skipped"

    reopened = Config.load(home=home)
    sumo_options = reopened.raw["plugins"]["sumo"]
    expected_python = (
        Path(sys.executable).resolve()
        if sys.platform == "win32"
        else Path(sys.executable).parent.resolve() / Path(sys.executable).name
    )
    assert Path(sumo_options["python_executable"]) == expected_python
    assert sumo_options["timeout_seconds"] == payload["timeout_seconds"]
    assert "sumo" in reopened.enabled_plugins


@pytest.mark.subprocess
def test_cli_json_is_utf8_under_gbk_console_encoding(
    dftw_home: Path, tmp_path: Path
) -> None:
    temporary_root = tmp_path / "temporary"
    temporary_root.mkdir()
    capture_root = tmp_path / "cli-gbk-captures"
    env = os.environ.copy()
    env.update(
        {
            "DFTW_HOME": str(dftw_home),
            "DFTW_CONFIG": "",
            "TEMP": str(temporary_root),
            "TMP": str(temporary_root),
            "PYTHONUTF8": "0",
            "PYTHONIOENCODING": "gbk:strict",
        }
    )

    def run_capture(name: str, argv: list[str]) -> subprocess.CompletedProcess[bytes]:
        completed = subprocess.run(
            argv,
            capture_output=True,
            env=env,
            timeout=30,
            check=False,
        )
        case_root = capture_root / name
        case_root.mkdir(parents=True, exist_ok=True)
        stdout_path = case_root / "stdout.bin"
        stderr_path = case_root / "stderr.bin"
        stdout_path.write_bytes(completed.stdout)
        stderr_path.write_bytes(completed.stderr)
        result = {
            "argv": argv,
            "cwd": str(Path.cwd()),
            "exit_code": completed.returncode,
            "environment": {
                key: env[key]
                for key in (
                    "DFTW_HOME",
                    "DFTW_CONFIG",
                    "TEMP",
                    "TMP",
                    "PYTHONUTF8",
                    "PYTHONIOENCODING",
                )
            },
            "stdout": {
                "path": str(stdout_path),
                "bytes": len(completed.stdout),
                "sha256": hashlib.sha256(completed.stdout).hexdigest(),
            },
            "stderr": {
                "path": str(stderr_path),
                "bytes": len(completed.stderr),
                "sha256": hashlib.sha256(completed.stderr).hexdigest(),
            },
        }
        (case_root / "command-result.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return completed

    encoding_probe = run_capture(
        "encoding-probe",
        [
            sys.executable,
            "-B",
            "-c",
            "import sys; print(sys.flags.utf8_mode); print(sys.stdout.encoding); print(sys.stdout.errors)",
        ],
    )
    assert encoding_probe.returncode == 0
    assert encoding_probe.stderr == b""
    probe_lines = encoding_probe.stdout.decode("ascii", errors="strict").splitlines()
    assert probe_lines[0] == "0"
    assert probe_lines[1].lower().replace("-", "") in {"gbk", "cp936"}
    assert probe_lines[2] == "strict"

    message = "F04_CLI_UTF8_BODY_CANARY Ω 中文材料 🧬"
    try:
        message.encode("gbk", errors="strict")
    except UnicodeEncodeError:
        pass
    else:
        raise AssertionError("the synthetic emoji must not be representable in GBK")
    positive = run_capture(
        "positive-json",
        [
            sys.executable,
            "-B",
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "core.echo",
            "--params",
            json.dumps({"message": message}, ensure_ascii=False),
        ],
    )
    assert positive.returncode == 0
    assert positive.stderr == b""
    assert all(byte < 128 for byte in positive.stdout)
    positive_text = positive.stdout.decode("utf-8", errors="strict")
    positive_payload = json.loads(positive_text)
    assert positive_payload["status"] == "ok"
    assert positive_payload["data"]["message"] == message

    unknown_command_canary = "F04_UNKNOWN_COMMAND_UTF8_CANARY"
    unknown_command = run_capture(
        "unknown-command",
        [
            sys.executable,
            "-B",
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            f"unregistered_{unknown_command_canary}",
            "--params",
            "{}",
        ],
    )
    assert unknown_command.returncode == 2
    assert unknown_command.stderr == b""
    unknown_command_text = unknown_command.stdout.decode("utf-8", errors="strict")
    unknown_command_payload = json.loads(unknown_command_text)
    assert unknown_command_payload["command"] == "unregistered"
    assert unknown_command_payload["errors"][0]["code"] == "COMMAND_UNKNOWN"
    assert unknown_command_payload["errors"][0]["message"] == "Unknown command."
    assert unknown_command_payload["errors"][0]["details"]["event_id"]
    assert unknown_command_canary not in unknown_command_text

    unknown_argument_canary = "F04_UNKNOWN_ARGUMENT_UTF8_CANARY"
    unknown_argument = run_capture(
        "unknown-argument",
        [
            sys.executable,
            "-B",
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "core.echo",
            "--params",
            json.dumps(
                {"message": "safe", f"unknown_{unknown_argument_canary}": "synthetic"}
            ),
        ],
    )
    assert unknown_argument.returncode == 2
    assert unknown_argument.stderr == b""
    unknown_argument_text = unknown_argument.stdout.decode("utf-8", errors="strict")
    unknown_argument_payload = json.loads(unknown_argument_text)
    assert unknown_argument_payload["errors"][0]["code"] == "ARGUMENT_INVALID"
    assert unknown_argument_payload["errors"][0]["message"] == "Unknown argument(s)."
    assert unknown_argument_payload["errors"][0]["details"]["event_id"]
    assert unknown_argument_canary not in unknown_argument_text

    raw_log = (dftw_home / "logs" / "workbench.jsonl").read_bytes()
    assert raw_log
    audit_text = raw_log.decode("utf-8", errors="strict")
    audit_records = [json.loads(line) for line in audit_text.splitlines()]
    assert audit_records
    assert all("message" not in record for record in audit_records)
    assert message not in audit_text
    for marker in (
        "F04_CLI_UTF8_BODY_CANARY",
        unknown_command_canary,
        unknown_argument_canary,
    ):
        assert marker.encode("ascii") not in raw_log
    logged_event_ids = {record["event_id"] for record in audit_records}
    expected_event_ids = {
        unknown_command_payload["errors"][0]["details"]["event_id"],
        unknown_argument_payload["errors"][0]["details"]["event_id"],
    }
    assert expected_event_ids <= logged_event_ids


@pytest.mark.subprocess
def test_cli_treats_unknown_as_a_result_not_an_error(dftw_home: Path, tmp_path: Path) -> None:
    root = tmp_path / "empty-workspace"
    root.mkdir()
    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    added = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "workspace",
            "add",
            "--name",
            "empty",
            "--id",
            "empty",
            "--path",
            str(root),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert added.returncode == 0, added.stderr
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "vasp.scan_workspace",
            "--params",
            '{"workspace_id":"empty"}',
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == "unknown"


@pytest.mark.subprocess
def test_cli_failure_envelopes_do_not_echo_unregistered_names(dftw_home: Path) -> None:
    canary = "F04-CLI-NAME-CANARY"
    unknown_command = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            f"unregistered_{canary}",
            "--params",
            "{}",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert unknown_command.returncode == 2
    unknown_payload = json.loads(unknown_command.stdout)
    assert unknown_payload["command"] == "unregistered"
    assert unknown_payload["errors"][0]["message"] == "Unknown command."
    assert unknown_payload["errors"][0]["details"]["event_id"]
    assert canary not in unknown_command.stdout + unknown_command.stderr

    unknown_argument = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "core.echo",
            "--params",
            json.dumps({"message": "safe", f"unknown_{canary}": "synthetic"}),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert unknown_argument.returncode == 2
    argument_payload = json.loads(unknown_argument.stdout)
    assert argument_payload["errors"][0]["message"] == "Unknown argument(s)."
    assert argument_payload["errors"][0]["details"]["event_id"]
    assert canary not in unknown_argument.stdout + unknown_argument.stderr
    raw_log = (dftw_home / "logs" / "workbench.jsonl").read_bytes()
    assert canary.encode() not in raw_log
    event_ids = {
        unknown_payload["errors"][0]["details"]["event_id"],
        argument_payload["errors"][0]["details"]["event_id"],
    }
    assert event_ids <= {json.loads(line)["event_id"] for line in raw_log.splitlines()}


def _read_message(proc: subprocess.Popen[str]) -> dict:
    assert proc.stdout is not None
    line = proc.stdout.readline()
    assert line, "MCP server closed stdout"
    return json.loads(line)


def _mcp_tools_list(dftw_home: Path) -> list[dict]:
    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(dftw_home)
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "dft_workbench", "--home", str(dftw_home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest-tools-list", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        _read_message(proc)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
        proc.stdin.flush()
        return _read_message(proc)["result"]["tools"]
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=10)
        if proc.stderr:
            proc.stderr.close()


def _mcp_tool_result(dftw_home: Path, name: str, arguments_json: str) -> dict:
    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(dftw_home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        _read_message(proc)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(
            '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":'
            + json.dumps(name)
            + ',"arguments":'
            + arguments_json
            + "}}\n"
        )
        proc.stdin.flush()
        return _read_message(proc)["result"]
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=10)
        if proc.stderr:
            proc.stderr.close()


def _mcp_tool_payload(dftw_home: Path, name: str, arguments: dict) -> dict:
    result = _mcp_tool_result(dftw_home, name, json.dumps(arguments))
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


@pytest.mark.subprocess
def test_tool_lists_expose_stage_handoff_and_band_result_set(dftw_home: Path) -> None:
    config = Config.load(home=dftw_home)
    default_python_tools = Workbench(config).list_tools()
    assert len(default_python_tools) == 24
    assert "vasp_check_stage_handoff" in {tool["name"] for tool in default_python_tools}
    assert "vasp_read_ionic_frames" in {tool["name"] for tool in default_python_tools}
    assert "vasp_read_neb" in {tool["name"] for tool in default_python_tools}
    assert "data_export_export_extxyz" in {tool["name"] for tool in default_python_tools}

    config.set_enabled_plugins(["vasp", "data_export", "compute_jobs"])
    python_tools = Workbench(config).list_tools()
    cli_result = _run_dftw(dftw_home, "--json", "tools", "list")
    assert cli_result.returncode == 0, cli_result.stderr
    cli_tools = json.loads(cli_result.stdout)
    mcp_tools = _mcp_tools_list(dftw_home)

    for tools in (python_tools, cli_tools, mcp_tools):
        names = {tool["name"] for tool in tools}
        assert "vasp_check_stage_handoff" in names
        compute_tool = next(tool for tool in tools if tool["name"] == "compute_jobs_prepare")
        assert compute_tool["inputSchema"]["properties"]["result_set"]["enum"] == ["basic", "dos", "band"]


@pytest.mark.subprocess
def test_compute_prepare_result_sets_match_through_all_three_entries(
    dftw_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["compute_jobs"])
    known_hosts = dftw_home / "known_hosts"
    identity = dftw_home / "id_ed25519"
    known_hosts.write_text("example.invalid ssh-ed25519 AAAA\n", encoding="utf-8")
    identity.write_text("synthetic identity placeholder\n", encoding="utf-8")
    profile = {
        "host": "cluster.example.edu",
        "port": 22,
        "user": "researcher",
        "known_hosts": str(known_hosts),
        "identity_file": str(identity),
        "remote_run_root": "/scratch/researcher/dftw",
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
        "input_sets": {"static": "/scratch/researcher/inputs/static"},
    }
    (dftw_home / "compute.toml").write_text(
        tomli_w.dumps({"schema_version": "1.0", "profiles": {"site": profile}}),
        encoding="utf-8",
    )
    common = {
        "profile_id": "site",
        "input_set_id": "static",
        "memory_mib_per_node": 4096,
        "walltime_min": 30,
    }

    def assert_prepared(data: dict, result_set: str) -> None:
        expected_files = [
            "INCAR", "POSCAR", "KPOINTS", "CONTCAR", "OUTCAR", "OSZICAR", "vasprun.xml"
        ]
        if result_set == "dos":
            expected_files.append("DOSCAR")
        elif result_set == "band":
            expected_files.extend(["EIGENVAL", "PROCAR"])
        assert data["result_set"] == result_set
        assert data["result_files"] == expected_files
        plan_path = config.security.output_root / data["plan_path"]
        plan = json.loads(plan_path.read_bytes())
        expected_schema = {"basic": "1.0", "dos": "2.0", "band": "3.0"}[result_set]
        assert plan["schema_version"] == expected_schema
        assert plan["result_files"] == expected_files

    for result_set in ("basic", "dos", "band"):
        arguments = dict(common)
        if result_set != "basic":
            arguments["result_set"] = result_set

        python_result = Workbench(config).call("compute_jobs.prepare", **arguments)
        assert python_result.status.value == "ok", python_result.to_jsonable()
        assert_prepared(python_result.data, result_set)

        argv = ["--home", str(dftw_home), "--json", "call", "compute_jobs.prepare", "--params", json.dumps(arguments)]
        assert cli.main(argv) == 0
        cli_payload = json.loads(capsys.readouterr().out)
        assert cli_payload["status"] == "ok"
        assert_prepared(cli_payload["data"], result_set)

        mcp_payload = _mcp_tool_payload(dftw_home, "compute_jobs_prepare", arguments)
        assert mcp_payload["status"] == "ok"
        assert_prepared(mcp_payload["data"], result_set)


def _mcp_tool_payload_with_capture(
    dftw_home: Path, name: str, arguments: dict, capture_dir: Path
) -> dict:
    capture_dir.mkdir(parents=True, exist_ok=True)
    temp_dir = capture_dir / "temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    env["DFTW_CONFIG"] = ""
    env["TEMP"] = str(temp_dir)
    env["TMP"] = str(temp_dir)
    env["TMPDIR"] = str(temp_dir)
    init = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-f01-zero-readable", "version": "1"},
                },
            }
        )
        + "\n"
    ).encode("utf-8")
    notification = (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n").encode("utf-8")
    call = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        + "\n"
    ).encode("utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(dftw_home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    try:
        proc.stdin.write(init)
        proc.stdin.flush()
        init_response = proc.stdout.readline()
        assert init_response
        proc.stdin.write(notification + call)
        proc.stdin.flush()
        call_response = proc.stdout.readline()
        assert call_response
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
    stderr = proc.stderr.read()
    proc.stdout.close()
    proc.stderr.close()
    input_path = capture_dir / "input.wire"
    stdout_path = capture_dir / "stdout.wire"
    stderr_path = capture_dir / "stderr.bin"
    input_path.write_bytes(init + notification + call)
    stdout_path.write_bytes(init_response + call_response)
    stderr_path.write_bytes(stderr)
    (capture_dir / "command-result.json").write_text(
        json.dumps(
            {
                "argv": [sys.executable, "-m", "dft_workbench", "--home", str(dftw_home), "mcp", "serve"],
                "cwd": str(Path.cwd()),
                "environment": {
                    key: env[key]
                    for key in ("DFTW_HOME", "DFTW_CONFIG", "TEMP", "TMP")
                },
                "exit_code": proc.returncode,
                "input_wire": {
                    "path": str(input_path),
                    "bytes": input_path.stat().st_size,
                    "sha256": hashlib.sha256(input_path.read_bytes()).hexdigest(),
                },
                "stdout": {
                    "path": str(stdout_path),
                    "bytes": stdout_path.stat().st_size,
                    "sha256": hashlib.sha256(stdout_path.read_bytes()).hexdigest(),
                },
                "stderr": {
                    "path": str(stderr_path),
                    "bytes": stderr_path.stat().st_size,
                    "sha256": hashlib.sha256(stderr_path.read_bytes()).hexdigest(),
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return json.loads(call_response)["result"]


@pytest.mark.subprocess
def test_mcp_handshake_list_and_call(dftw_home: Path) -> None:
    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(dftw_home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        initialized = _read_message(proc)
        assert initialized["result"]["serverInfo"]["name"] == "dft-workbench"

        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
        proc.stdin.flush()
        listed = _read_message(proc)
        names = {tool["name"] for tool in listed["result"]["tools"]}
        assert {"core_echo", "vasp_plugin_info", "data_export_export", "data_export_validate"} <= names
        assert "data_export_export_electronic" in names
        assert "vasp_check_stage_handoff" in names
        assert "vasp_read_ionic_frames" in names
        assert "data_export_export_table" in names
        assert "data_export_export_extxyz" in names
        assert "vasp_read_neb" in names
        assert len(names) == 24
        assert not any(name.startswith("electronic_structure_") for name in names)

        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "core_echo", "arguments": {"message": "mcp"}},
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        called = _read_message(proc)
        assert called["result"]["isError"] is False
        payload = json.loads(called["result"]["content"][0]["text"])
        assert payload["data"]["message"] == "mcp"
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=10)
        if proc.stderr:
            proc.stderr.close()


@pytest.mark.subprocess
def test_mcp_tool_list_follows_enabled_plugins(dftw_home: Path) -> None:
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp"])
    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    proc = subprocess.Popen(
        [sys.executable, "-m", "dft_workbench", "--home", str(dftw_home), "mcp", "serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        _read_message(proc)
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
        proc.stdin.flush()
        names = {tool["name"] for tool in _read_message(proc)["result"]["tools"]}
        assert "vasp_read_ionic_frames" in names
        assert "vasp_read_neb" in names
        assert len(names) == 19
        assert "vasp_read_bader" in names
        assert "vasp_read_xdatcar" in names
        assert "vasp_read_vibrations" in names
        assert "vasp_audit_static_terms" in names
        assert "vasp_read_structure" in names
        assert "vasp_plugin_info" in names
        assert "vasp_check_stage_handoff" in names
        assert "data_export_export" not in names
        assert "data_export_validate" not in names
    finally:
        if proc.stdin:
            proc.stdin.close()
        proc.wait(timeout=10)
        if proc.stderr:
            proc.stderr.close()


@pytest.mark.subprocess
@pytest.mark.parametrize("command,selection,expected_status", [
    ("vasp.read_bader", {"limit": 1}, "partial"),
    ("structure_analysis.bader_sites", {
        "source": "CONTCAR", "length_unit": "angstrom", "density_kind": "electron_density",
    }, "partial"),
    ("structure_analysis.bader_sites", {
        "source": "CONTCAR", "length_unit": "bohr", "density_kind": "electron_density",
    }, "unknown"),
])
def test_bader_tools_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, command: str, selection: dict, expected_status: str,
) -> None:
    from bader_fixtures import GEOMETRY, acf

    root = tmp_path / "basins"
    root.mkdir()
    (root / "CONTCAR").write_text(GEOMETRY, encoding="utf-8")
    (root / "ACF.dat").write_text(acf(), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "structure_analysis"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", **selection}
    expected = Workbench(config).call_dict(command, **args)
    assert expected["status"] == expected_status
    completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert completed.returncode == 0, completed.stderr
    mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
    assert not mcp["isError"]
    assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])



@pytest.mark.subprocess
@pytest.mark.parametrize("command,selection,expected_status", [
    ("vasp.read_xdatcar", {"end_frame": 3, "stride": 2, "site_indices": [2], "limit": 1}, "ok"),
    ("structure_analysis.trajectory", {"start_frame": 2, "pair": [1, 2], "periodic_axes": "ab"}, "partial"),
])
def test_trajectory_tools_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, command: str, selection: dict, expected_status: str,
) -> None:
    from trajectory_fixtures import xdatcar

    root = tmp_path / "trajectory"
    root.mkdir()
    (root / "XDATCAR").write_text(xdatcar(), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "structure_analysis"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", **selection}
    expected = Workbench(config).call_dict(command, **args)
    assert expected["status"] == expected_status
    completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert completed.returncode == 0, completed.stderr
    mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
    assert not mcp["isError"]
    assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])



@pytest.mark.subprocess
@pytest.mark.parametrize("command,selection,expected_status", [
    ("vasp.read_vibrations", {"limit": 1}, "partial"),
    ("vasp.read_vibrations", {"assume_default_masses": True}, "partial"),
    ("thermodynamics.harmonic", {"assume_default_masses": True, "temperature_k": 0, "translation_modes": [4, 5, 6]}, "partial"),
    ("thermodynamics.ideal_gas", {
        "temperature_k": 298.15, "pressure_pa": 100000, "geometry": "linear", "assume_default_masses": True,
        "symmetry_number": 2, "electronic_degeneracy": 1, "rigid_modes": [2, 3, 4, 5, 6],
    }, "partial"),
    ("thermodynamics.harmonic", {"temperature_k": 300}, "unknown"),
    ("thermodynamics.harmonic", {"temperature_k": 0, "translation_modes": [4, 5, 6]}, "partial"),
    ("thermodynamics.ideal_gas", {
        "temperature_k": 298.15, "pressure_pa": 100000, "geometry": "linear",
        "symmetry_number": 2, "electronic_degeneracy": 1, "rigid_modes": [2, 3, 4, 5, 6],
    }, "partial"),
])
def test_vibration_tools_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, command: str, selection: dict, expected_status: str,
) -> None:
    from vibration_fixtures import modes_text, modes_with_defaults

    root = tmp_path / "molecule"
    root.mkdir()
    fixture = modes_with_defaults if selection.get("assume_default_masses") else modes_text
    (root / "OUTCAR").write_text(fixture(), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "thermodynamics"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", **selection}
    expected = Workbench(config).call_dict(command, **args)
    assert expected["status"] == expected_status
    completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert completed.returncode == 0, completed.stderr
    mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
    assert not mcp["isError"]
    assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])



@pytest.mark.subprocess
@pytest.mark.parametrize("command,selection,expected_status", [
    ("vasp.audit_static_terms", {
        "calculation_paths": ["ads", "clean", "gas"], "roles": ["periodic", "periodic", "isolated"],
    }, "partial"),
    ("catalysis.adsorption_energy", {
        "adsorbed_path": "ads", "clean_path": "clean", "reference_path": "gas", "reference_kind": "half_diatomic",
    }, "partial"),
    ("catalysis.reaction_energy", {
        "calculation_paths": ["ads", "clean", "gas"], "roles": ["periodic", "periodic", "isolated"],
        "coefficients": [2, -2, -1],
    }, "partial"),
    ("catalysis.reaction_energy", {
        "calculation_paths": ["ads", "clean", "gas"], "roles": ["periodic", "periodic", "isolated"],
        "coefficients": [1, -1, -1],
    }, "unknown"),
    ("catalysis.barrier", {
        "initial_path": "ads", "transition_path": "candidate", "final_path": "final",
    }, "partial"),
    ("catalysis.barrier", {
        "initial_path": "ads", "transition_path": "permuted", "final_path": "final",
    }, "unknown"),
])
def test_static_chemistry_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, command: str, selection: dict, expected_status: str,
) -> None:
    from static_fixtures import adsorption_fixture, static_case

    root = tmp_path / "chemistry"
    root.mkdir()
    adsorption_fixture(root)
    static_case(root, "candidate", ["Si", "Si", "H"], -13, shift=0.04)
    if selection.get("transition_path") == "permuted":
        static_case(root, "permuted", ["Si", "Si", "H"], -13,
                    coordinates=[(0.2, 0.1, 0.2), (0, 0.1, 0.2), (0.4, 0.1, 0.2)])
    static_case(root, "final", ["Si", "Si", "H"], -14.2, shift=0.1)
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "catalysis"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", **selection}
    expected = Workbench(config).call_dict(command, **args)
    assert expected["status"] == expected_status
    if selection.get("transition_path") == "permuted":
        assert expected["data"]["forward_barrier_eV"] is None
        assert expected["data"]["audit"]["conflicts"][0]["code"] == "geometry.repeated_state"
    completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert completed.returncode == 0, completed.stderr
    mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
    assert not mcp["isError"]
    assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])


@pytest.mark.subprocess
def test_adr0032_tools_through_all_three_entries(dftw_home: Path, tmp_path: Path) -> None:
    from static_fixtures import adsorption_fixture, static_case
    from vibration_fixtures import modes_text

    root = tmp_path / "adr0032"
    root.mkdir()
    adsorption_fixture(root)
    static_case(root, "candidate", ["Si", "Si", "H"], -13.0, shift=0.04)
    static_case(root, "final", ["Si", "Si", "H"], -14.2, shift=0.1)

    # Minimal 2-endpoint + 1-image NEB directory matching ads/candidate/final geometries.
    neb = root / "neb"
    neb.mkdir()
    (neb / "INCAR").write_text("IMAGES = 1\nLCLIMB = .TRUE.\nEDIFFG = -0.05\n", encoding="utf-8")
    for idx, (src, energy) in enumerate([("ads", -14.0), ("candidate", -13.0), ("final", -14.2)]):
        img = neb / f"{idx:02d}"
        img.mkdir()
        (img / "POSCAR").write_text((root / src / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
        if idx == 1:
            (img / "CONTCAR").write_text((root / src / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
        out = (
            " vasp.6.5.0\n NIONS = 3\n"
            " aborting loop because EDIFF is reached\n"
            " FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
            f" free  energy   TOTEN  = {energy - 0.002:.8f} eV\n"
            f" energy  without entropy= {energy + 0.002:.8f}  energy(sigma->0) = {energy:.8f}\n"
            " NEB: tangent force, max. force 0.010000 0.020000\n"
            " reached required accuracy - stopping structural energy minimisation\n"
            " General timing and accounting informations for this job:\n"
        )
        (img / "OUTCAR").write_text(out, encoding="utf-8")

    # Matching vibration dir for H2 reference in free_energy test.
    gas_dir = root / "gas_vib"
    gas_dir.mkdir()
    (gas_dir / "POSCAR").write_text((root / "gas" / "POSCAR").read_text(encoding="utf-8"), encoding="utf-8")
    (gas_dir / "OUTCAR").write_text(modes_text(), encoding="utf-8")

    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "catalysis", "thermodynamics"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")

    cases = [
        ("vasp.read_neb", {"workspace_id": "project", "calculation_path": "neb"}, "partial"),
        ("vasp.audit_static_terms", {
            "workspace_id": "project", "calculation_paths": ["ads", "clean", "gas"],
            "roles": ["periodic", "periodic", "isolated"], "protocol": "catalysis-static-pbe-v2",
        }, "partial"),
        ("thermodynamics.harmonic", {
            "workspace_id": "project", "calculation_path": "gas_vib",
            "temperature_k": 300.0, "translation_modes": [4, 5, 6],
            "low_frequency_cutoff_cm_inverse": 100.0,
        }, "partial"),
        ("catalysis.barrier", {
            "workspace_id": "project", "initial_path": "ads", "transition_path": "candidate",
            "final_path": "final", "neb_path": "neb",
        }, "partial"),
        ("catalysis.free_energy", {
            "workspace_id": "project", "calculation_paths": ["ads", "clean", "gas"],
            "roles": ["periodic", "periodic", "isolated"], "coefficients": [2, -2, -1],
            "temperature_k": 298.15, "thermal_models": ["none", "none", "ideal_gas"],
            "vibration_paths": [None, None, "gas_vib"],
            "excluded_modes_specs": ["", "", "2,3,4,5,6"],
            "pressures_pa": [None, None, 100000.0],
            "geometries": [None, None, "linear"],
            "symmetry_numbers": [None, None, 2],
            "electronic_degeneracies": [None, None, 1],
            "low_frequency_cutoff_cm_inverse": 100.0,
        }, "partial"),
    ]
    for command, args, expected_status in cases:
        expected = Workbench(config).call_dict(command, **args)
        assert expected["status"] == expected_status, (command, expected)
        completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
        assert completed.returncode == 0, completed.stderr
        mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
        assert not mcp["isError"]
        assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])


@pytest.mark.subprocess
@pytest.mark.parametrize("command,selection", [
    ("vasp.read_structure", {"source": "CONTCAR", "limit": 1}),
    ("structure_analysis.distance", {"site_a": 1, "site_b": 2}),
    ("structure_analysis.neighbors", {"site_index": 1, "cutoff_a": 1.5, "periodic_axes": "ab"}),
    ("structure_analysis.relaxation", {"constraint_tolerance": 0.0001}),
    ("structure_analysis.relaxation", {"check_site_order": True, "limit": 1}),
])
def test_structure_tools_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, command: str, selection: dict,
) -> None:
    root = tmp_path / "geometry"
    root.mkdir()
    text = "test\n1\n3 0 0\n1 3 0\n0 0 4\nO H\n1 1\nSelective dynamics\nDirect\n0 0 0 F F F\n0.9 0 0 T T T\n"
    (root / "POSCAR").write_text(text, encoding="utf-8")
    (root / "CONTCAR").write_text(text.replace("0 0 0 F", "0 0.1 0 F"), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "structure_analysis"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", **selection}
    expected = Workbench(config).call_dict(command, **args)
    assert expected["status"] == ("partial" if command == "structure_analysis.relaxation" else "ok")
    if selection.get("check_site_order"):
        assert expected["data"]["site_order_check"]["outcome"] == "file_order_minimum"
        assert expected["data"]["rows"][0]["geometric_final_site"] == 1
    completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert completed.returncode == 0, completed.stderr
    mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
    assert not mcp["isError"]
    assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])



@pytest.mark.subprocess
@pytest.mark.parametrize("fingerprint", [None, "p0_sha256"])
def test_vasp_scan_workspace_is_identical_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, fingerprint: str | None
) -> None:
    root = tmp_path / "data"
    calc = root / "calc-001"
    calc.mkdir(parents=True)
    payload_text = "synthetic interface-parity fixture\n"
    for name in ("OUTCAR", "OSZICAR", "vasprun.xml", "INCAR", "KPOINTS", "POSCAR", "CONTCAR"):
        (calc / name).write_text(payload_text, encoding="utf-8")

    WorkspaceRegistry(Config.load(home=dftw_home)).add(name="project", path=root, workspace_id="project")

    params = {"workspace_id": "project"}
    if fingerprint:
        params["fingerprint"] = fingerprint
    python_payload = Workbench.from_config(home=dftw_home).call("vasp.scan_workspace", **params).to_jsonable()
    assert python_payload["status"] == "ok"
    assert ("fingerprints" in python_payload["data"]) == bool(fingerprint)
    if fingerprint:
        assert python_payload["data"]["fingerprints"]["hashed"] == 1

    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "vasp.scan_workspace",
            "--params",
            json.dumps(params),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    cli_payload = json.loads(completed.stdout)

    mcp_payload = _mcp_tool_payload(dftw_home, "vasp_scan_workspace", params)

    assert cli_payload == python_payload
    assert mcp_payload == python_payload


@pytest.mark.subprocess
def test_non_finite_number_is_rejected_through_all_three_entries(dftw_home: Path) -> None:
    Config.load(home=dftw_home).set_enabled_plugins(["vasp", "data_export", "sumo"])

    python_result = Workbench.from_config(home=dftw_home).call(
        "sumo.bandstats",
        workspace_id="unused",
        filenames=["unused.xml"],
        degeneracy_tol=float("inf"),
    ).to_jsonable()

    env = os.environ.copy()
    env["DFTW_HOME"] = str(dftw_home)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "sumo.bandstats",
            "--params",
            '{"workspace_id":"unused","filenames":["unused.xml"],"degeneracy_tol":1e999}',
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 2, completed.stderr
    cli_result = json.loads(completed.stdout)

    mcp_result = _mcp_tool_result(
        dftw_home,
        "sumo_bandstats",
        '{"workspace_id":"unused","filenames":["unused.xml"],"degeneracy_tol":1e999}',
    )
    assert mcp_result["isError"] is True
    mcp_payload = json.loads(mcp_result["content"][0]["text"])

    for payload in (python_result, cli_result, mcp_payload):
        assert payload["status"] == "invalid"
        assert payload["errors"][0]["code"] == "ARGUMENT_INVALID"
        assert payload["errors"][0]["message"] == "Parameter 'degeneracy_tol' must be finite."


def _comparison_fixture(root: Path, name: str, *, encut: int, energy: float, version: str = "6.5.0") -> None:
    calc = root / name
    calc.mkdir(parents=True)
    poscar = """Si
1.0
5.43 0 0
0 5.43 0
0 0 5.43
Si
2
Direct
0 0 0
0.25 0.25 0.25
"""
    incar = f"""ENCUT = {encut}
GGA = PE
METAGGA = SCAN
LHFCALC = .FALSE.
LDAU = .FALSE.
NELECT = 8
ISPIN = 1
LSORBIT = .FALSE.
LNONCOLLINEAR = .FALSE.
SAXIS = 0 0 1
NUPDOWN = 0
ISMEAR = 0
SIGMA = 0.05
ICHARG = 2
NELM = 60
EDIFF = 1e-6
PREC = Accurate
LREAL = .FALSE.
ALGO = Normal
ADDGRID = .TRUE.
LASPH = .TRUE.
LMAXMIX = 4
NSW = 0
IBRION = -1
ISIF = 2
"""
    outcar = f""" vasp.{version}
 NIONS = 2
 Iteration 1(1)
 aborting loop because EDIFF is reached
 FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)
 free  energy   TOTEN  =      {energy:.8f} eV
 energy  without entropy=    {energy:.8f}  energy(sigma->0) =    {energy:.8f}
 Elapsed time (sec): 1.0
 General timing and accounting informations for this job:
"""
    (calc / "POSCAR").write_text(poscar, encoding="utf-8")
    (calc / "CONTCAR").write_text(poscar, encoding="utf-8")
    (calc / "INCAR").write_text(incar, encoding="utf-8")
    (calc / "KPOINTS").write_text("Synthetic mesh\n0\nGamma\n2 2 2\n0 0 0\n", encoding="utf-8")
    (calc / "OUTCAR").write_text(outcar, encoding="utf-8")
    (calc / "OSZICAR").write_text(f" 1 F= {energy:.8f} E0= {energy:.8f}\n", encoding="utf-8")
    (calc / "POTCAR").write_text(
        "TITEL = PAW_PBE Si 05Jan2001\nENMAX = 245.345; ENMIN = 180.0\n",
        encoding="utf-8",
    )


@pytest.mark.subprocess
@pytest.mark.parametrize(
    ("versions", "comparability"),
    [
        (("6.5.0", "6.5.0"), "partially_comparable"),
        (("6.4.2", "6.4.2"), "partially_comparable"),
        (("6.4.3", "6.4.3"), "partially_comparable"),
        (("6.4.2", "6.4.3"), "not_comparable"),
        (("6.4.3", "6.5.0"), "not_comparable"),
    ],
)
def test_compare_calculations_has_same_python_cli_and_actual_mcp_result(
    dftw_home: Path, tmp_path: Path, versions: tuple[str, str], comparability: str
) -> None:
    root = tmp_path / "synthetic-workspace"
    root.mkdir()
    _comparison_fixture(root, "calc-400", encut=400, energy=-10.0, version=versions[0])
    _comparison_fixture(root, "calc-520", encut=520, energy=-10.1, version=versions[1])
    WorkspaceRegistry(Config.load(home=dftw_home)).add(name="project", path=root, workspace_id="project")
    arguments = {
        "workspace_id": "project",
        "calculation_paths": ["calc-400", "calc-520"],
        "purpose": "encut_convergence",
        "energy_quantity": "free_energy_TOTEN_eV",
        "scan_protocol": "uniform_fixed_fractional",
    }

    python_payload = Workbench.from_config(home=dftw_home).call(
        "vasp.compare_calculations", **arguments
    ).to_jsonable()
    data = python_payload["data"]
    assert data["comparability"] == comparability
    assert [row["version_evidence"]["reported_versions"] for row in data["calculations"]] == [[v] for v in versions]
    if comparability == "not_comparable":
        assert data["evidence_grade"] == "INVALID_FOR_STATED_PURPOSE"
        assert {item["code"] for item in data["conflicts"]} == {"version.mismatch"}
    else:
        assert python_payload["status"] == "partial"
        assert data["evidence_grade"] == "CONDITIONALLY_USABLE"

    env = os.environ.copy()
    env.pop("DFTW_CONFIG", None)
    env["DFTW_HOME"] = str(dftw_home)
    cli = subprocess.run(
        [
            sys.executable,
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--json",
            "call",
            "vasp.compare_calculations",
            "--params",
            json.dumps(arguments),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert cli.returncode == 0, cli.stderr
    cli_payload = json.loads(cli.stdout)

    mcp_payload = _mcp_tool_payload(
        dftw_home,
        "vasp_compare_calculations",
        arguments,
    )
    assert python_payload == cli_payload == mcp_payload
    assert mcp_payload["data"]["scan_points"][1]["energy_eV"] == -10.1


@pytest.mark.subprocess
@pytest.mark.parametrize("version_conflict", [None, "between_calculations", "within_calculation"])
def test_convergence_has_same_python_cli_and_actual_mcp_result(
    dftw_home: Path, tmp_path: Path, version_conflict: str | None
) -> None:
    root = tmp_path / "scan-inputs"
    root.mkdir()
    _comparison_fixture(root, "calc-400", encut=400, energy=-10.0, version="6.4.2")
    _comparison_fixture(root, "calc-480", encut=480, energy=-10.001, version="6.4.2")
    version = "6.4.3" if version_conflict == "between_calculations" else "6.4.2"
    _comparison_fixture(root, "calc-520", encut=520, energy=-10.002, version=version)
    if version_conflict == "within_calculation":
        xml = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
        (root / "calc-520" / "vasprun.xml").write_text(xml.replace(">6.4.2<", ">6.4.3<"), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "convergence"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    arguments = {
        "workspace_id": "project",
        "calculation_paths": ["calc-520", "calc-400", "calc-480"],
        "scan_type": "encut",
        "energy_tolerance_mev_per_atom": 1,
    }
    python_payload = Workbench(config).call("convergence.analyze", **arguments).to_jsonable()
    assert python_payload["status"] == "partial"
    data = python_payload["data"]
    assert [point["energy_eV"] for point in data["scan_points"]] == [-10.002, -10.0, -10.001]
    if version_conflict:
        assert data["evidence_grade"] == "INVALID_FOR_STATED_PURPOSE"
        assert data["assessment"]["outcome"] == "not_comparable"
        code = "version.source_conflict" if version_conflict == "within_calculation" else "version.mismatch"
        assert any(item["code"] == code for item in data["conflicts"])
        assert all(point["delta_meV_per_atom"] is None for point in data["scan_points"])
    else:
        assert data["evidence_grade"] == "CONDITIONALLY_USABLE"
        assert data["assessment"]["outcome"] == "condition_met"
        assert data["assessment"]["candidate_input_index"] == 2
        assert data["assessment"]["energy_span_meV_per_atom"] == 1.0

    completed = _run_dftw(dftw_home, "--json", "call", "convergence.analyze", "--params", json.dumps(arguments))
    assert completed.returncode == 0, completed.stderr
    mcp_payload = _mcp_tool_payload(dftw_home, "convergence_analyze", arguments)
    assert python_payload == json.loads(completed.stdout) == mcp_payload


@pytest.mark.subprocess
def test_unconverged_xml_keeps_evidence_without_exposing_workspace(dftw_home: Path, tmp_path: Path) -> None:
    from pymatgen.io.vasp.outputs import UnconvergedVASPWarning

    marker = "private-xml-workspace"
    workspace = tmp_path / marker
    workspace.mkdir()
    xml = Path(__file__).with_name("vasprun_min.xml").read_text(encoding="utf-8")
    xml = xml.replace('name="NELM" type="int">60', 'name="NELM" type="int">1')
    xml = xml.replace('name="IBRION" type="int">0', 'name="IBRION" type="int">2')
    xml = xml.replace('name="NSW" type="int">0', 'name="NSW" type="int">3')
    xml = xml.replace('<separator name="electronic">', '<separator name="electronic"><i name="NSW" type="int">3</i>')
    (workspace / "vasprun.xml").write_text(xml, encoding="utf-8")
    config = Config.load(home=dftw_home)
    WorkspaceRegistry(config).add(name="project", path=workspace, workspace_id="project")
    args = {"workspace_id": "project"}
    command = "vasp.inspect_calculation"
    with pytest.warns(UnconvergedVASPWarning) as caught:
        payload = Workbench(config).call_dict(command, **args)
    assert payload["data"]["convergence"]["electronic"] == "not_converged"
    assert "vasprun.xml reports converged_electronic=false." in payload["data"]["convergence"]["evidence"]
    assert all(marker not in str(warning.message) for warning in caught)
    assert marker not in json.dumps(payload)
    cli_result = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert cli_result.returncode == 0 and json.loads(cli_result.stdout) == payload
    assert marker not in cli_result.stderr
    capture = tmp_path / "capture"
    mcp = _mcp_tool_payload_with_capture(dftw_home, "vasp_inspect_calculation", args, capture)
    assert mcp["structuredContent"] == json.loads(mcp["content"][0]["text"]) == payload
    assert marker.encode() not in (capture / "stderr.bin").read_bytes()
    assert marker.encode() not in (capture / "stdout.wire").read_bytes()


@pytest.mark.subprocess
def test_outcar_warning_does_not_expose_source_text_through_mcp(dftw_home: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "warning-input"
    workspace.mkdir()
    _comparison_fixture(workspace, "calc", encut=400, energy=-10.0)
    canary = r"C:\SYNTHETIC-WARNING-CANARY\job"
    with (workspace / "calc" / "OUTCAR").open("a", encoding="utf-8") as stream:
        stream.write(f"WARNING: diagnostic for {canary}\n")
    config = Config.load(home=dftw_home)
    WorkspaceRegistry(config).add(name="project", path=workspace, workspace_id="project")
    arguments = {"workspace_id": "project", "calculation_path": "calc"}
    payload = _mcp_tool_payload(dftw_home, "vasp_check_convergence", arguments)
    assert payload == Workbench(config).call_dict("vasp.check_convergence", **arguments)
    assert "OUTCAR reports a warning." in payload["warnings"]
    assert "SYNTHETIC-WARNING-CANARY" not in json.dumps(payload)


@pytest.mark.subprocess
def test_compare_version_delimiters_match_python_cli_and_response_first_mcp(
    dftw_home: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "synthetic-version-workspace"
    workspace.mkdir()
    cases = {
        "clean": {
            "marker": " VASP.6.5.0 24Sep2024",
            "status": "partial",
            "version_status": "observed_supported",
            "versions": ["6.5.0"],
            "unrecognized": 0,
            "comparability": "partially_comparable",
        },
        "colon": {
            "marker": "vasp.6.5.0:F01_V4_COLON_PRIVATE_CANARY /synthetic/private/path",
            "status": "unknown",
            "version_status": "unrecognized",
            "versions": [],
            "unrecognized": 1,
            "comparability": "unknown",
        },
        "mixed": {
            "marker": (
                "vasp.6.5.0 24Sep2024\n"
                "vasp.6.5.0::F01_V4_COLON_PRIVATE_CANARY /synthetic/private/path"
            ),
            "status": "unknown",
            "version_status": "unrecognized",
            "versions": ["6.5.0"],
            "unrecognized": 1,
            "comparability": "unknown",
        },
    }
    arguments_by_case: dict[str, dict] = {}
    for case_name, expected in cases.items():
        calculation_paths = [f"{case_name}-400", f"{case_name}-520"]
        for calculation_path, encut, energy in zip(calculation_paths, (400, 520), (-10.0, -10.1), strict=True):
            _comparison_fixture(workspace, calculation_path, encut=encut, energy=energy)
            outcar_path = workspace / calculation_path / "OUTCAR"
            original_lines = [
                line
                for line in outcar_path.read_text(encoding="utf-8").splitlines()
                if "vasp." not in line.lower()
            ]
            outcar_path.write_text(expected["marker"] + "\n" + "\n".join(original_lines) + "\n", encoding="utf-8")
        arguments_by_case[case_name] = {
            "workspace_id": "project",
            "calculation_paths": calculation_paths,
            "purpose": "encut_convergence",
            "energy_quantity": "free_energy_TOTEN_eV",
            "scan_protocol": "uniform_fixed_fractional",
        }

    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp"])
    WorkspaceRegistry(config).add(name="synthetic-version", path=workspace, workspace_id="project")

    capture_root = tmp_path / "F01-v4-version-boundary-evidence"
    capture_root.mkdir()
    selected_env_keys = (
        "DFTW_CONFIG",
        "DFTW_HOME",
        "TEMP",
        "TMP",
        "TMPDIR",
        "PYTHONPATH",
        "PYTHONHOME",
        "VASP_PP_PATH",
        "PMG_VASP_PSP_DIR",
    )

    def isolated_env(temp_dir: Path) -> dict[str, str]:
        temp_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        for key in list(env):
            upper = key.upper()
            if upper.startswith(("DFTW_", "VASP_", "PMG_")) or upper in {
                "PYTHONHOME",
                "PYTHONPATH",
                "PYTHONSTARTUP",
                "PYTHONUSERBASE",
            }:
                env.pop(key, None)
        env.update(
            {
                "DFTW_CONFIG": "",
                "DFTW_HOME": str(dftw_home),
                "TEMP": str(temp_dir),
                "TMP": str(temp_dir),
                "TMPDIR": str(temp_dir),
                "PYTHONPATH": str(SOURCE_ROOT),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        return env

    def digest(raw: bytes) -> str:
        return hashlib.sha256(raw).hexdigest()

    python_payloads: dict[str, dict] = {}
    python_records = []
    with Workbench.from_config(home=dftw_home) as workbench:
        for case_name, arguments in arguments_by_case.items():
            started = time.perf_counter()
            payload = workbench.call("vasp.compare_calculations", **arguments).to_jsonable()
            duration = time.perf_counter() - started
            result_path = capture_root / f"python-{case_name}.json"
            result_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            raw_result = result_path.read_bytes()
            python_payloads[case_name] = payload
            python_records.append(
                {
                    "entry": "Python Workbench.call",
                    "case": case_name,
                    "cwd": str(Path.cwd()),
                    "environment": {key: os.environ.get(key) for key in selected_env_keys},
                    "duration_seconds": duration,
                    "status": payload["status"],
                    "response": {"path": str(result_path), "bytes": len(raw_result), "sha256": digest(raw_result)},
                }
            )

    for case_name, arguments in arguments_by_case.items():
        cli_dir = capture_root / "cli" / case_name
        cli_dir.mkdir(parents=True)
        env = isolated_env(cli_dir / "temp")
        argv = [
            sys.executable,
            "-B",
            "-m",
            "dft_workbench",
            "--home",
            str(dftw_home),
            "--config",
            str(dftw_home / "config.toml"),
            "--json",
            "call",
            "vasp.compare_calculations",
            "--params",
            json.dumps(arguments, ensure_ascii=False),
        ]
        started = time.perf_counter()
        completed = subprocess.run(argv, cwd=Path.cwd(), env=env, capture_output=True, timeout=60, check=False)
        duration = time.perf_counter() - started
        stdout_path, stderr_path = cli_dir / "stdout.bin", cli_dir / "stderr.bin"
        stdout_path.write_bytes(completed.stdout)
        stderr_path.write_bytes(completed.stderr)
        assert completed.returncode == 0, completed.stderr.decode("utf-8", errors="replace")
        cli_payload = json.loads(completed.stdout.decode("utf-8", errors="strict"))
        assert cli_payload == python_payloads[case_name]
        command_record = {
            "entry": "CLI subprocess",
            "case": case_name,
            "argv": argv,
            "cwd": str(Path.cwd()),
            "environment": {key: env.get(key) for key in selected_env_keys},
            "duration_seconds": duration,
            "exit_code": completed.returncode,
            "stdout": {"path": str(stdout_path), "bytes": len(completed.stdout), "sha256": digest(completed.stdout)},
            "stderr": {"path": str(stderr_path), "bytes": len(completed.stderr), "sha256": digest(completed.stderr)},
        }
        (cli_dir / "command-result.json").write_text(json.dumps(command_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    mcp_dir = capture_root / "mcp"
    mcp_dir.mkdir()
    mcp_temp = mcp_dir / "temp"
    env = isolated_env(mcp_temp)
    argv = [
        sys.executable,
        "-B",
        "-m",
        "dft_workbench",
        "--home",
        str(dftw_home),
        "--config",
        str(dftw_home / "config.toml"),
        "mcp",
        "serve",
    ]
    started = time.perf_counter()
    process = subprocess.Popen(argv, cwd=Path.cwd(), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    sent_frames: list[bytes] = []
    received_frames: list[bytes] = []
    mcp_payloads: dict[str, dict] = {}
    try:
        initialize = (
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "f01-v4-boundary-probe", "version": "1"},
                    },
                }
            )
            + "\n"
        ).encode("utf-8")
        sent_frames.append(initialize)
        process.stdin.write(initialize)
        process.stdin.flush()
        initialize_response = process.stdout.readline()
        assert initialize_response
        received_frames.append(initialize_response)
        assert json.loads(initialize_response)["id"] == 1

        notification = (json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n").encode("utf-8")
        sent_frames.append(notification)
        process.stdin.write(notification)
        process.stdin.flush()

        for request_id, (case_name, arguments) in enumerate(arguments_by_case.items(), start=2):
            request = (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": request_id,
                        "method": "tools/call",
                        "params": {"name": "vasp_compare_calculations", "arguments": arguments},
                    },
                    ensure_ascii=False,
                )
                + "\n"
            ).encode("utf-8")
            sent_frames.append(request)
            process.stdin.write(request)
            process.stdin.flush()
            response_line = process.stdout.readline()
            assert response_line, f"MCP closed before responding to id {request_id}"
            received_frames.append(response_line)
            response = json.loads(response_line)
            assert response["id"] == request_id
            tool_result = response["result"]
            assert tool_result["isError"] is False
            text_payload = json.loads(tool_result["content"][0]["text"])
            assert tool_result["structuredContent"] == text_payload
            assert text_payload == python_payloads[case_name]
            mcp_payloads[case_name] = text_payload

        # Keep stdin open through the id=2 response and all subsequent responses.
        process.stdin.close()
        stdout_tail = process.stdout.read()
        stderr_raw = process.stderr.read()
        received_frames.append(stdout_tail)
        return_code = process.wait(timeout=15)
    finally:
        if process.poll() is None:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
            try:
                process.stdout.read()
                process.stderr.read()
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.stdout.read()
                process.stderr.read()
                process.wait(timeout=15)
        if process.stdin:
            process.stdin.close()
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()

    duration = time.perf_counter() - started
    stdout_bytes = b"".join(received_frames)
    input_bytes = b"".join(sent_frames)
    input_path, stdout_path, stderr_path = mcp_dir / "input.wire", mcp_dir / "stdout.wire", mcp_dir / "stderr.bin"
    input_path.write_bytes(input_bytes)
    stdout_path.write_bytes(stdout_bytes)
    stderr_path.write_bytes(stderr_raw)
    mcp_record = {
        "entry": "interactive real MCP stdio wire; responses read before closing stdin",
        "argv": argv,
        "cwd": str(Path.cwd()),
        "environment": {key: env.get(key) for key in selected_env_keys},
        "duration_seconds": duration,
        "exit_code": return_code,
        "request_ids": [1, 2, 3, 4],
        "request_ids_responded_before_stdin_close": [1, 2, 3, 4],
        "stdout": {"path": str(stdout_path), "bytes": len(stdout_bytes), "sha256": digest(stdout_bytes)},
        "stderr": {"path": str(stderr_path), "bytes": len(stderr_raw), "sha256": digest(stderr_raw)},
        "input_wire": {"path": str(input_path), "bytes": len(input_bytes), "sha256": digest(input_bytes)},
        "tail_after_last_response": {"bytes": len(stdout_tail), "sha256": digest(stdout_tail)},
    }
    (mcp_dir / "command-result.json").write_text(json.dumps(mcp_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    assert return_code == 0

    for case_name, expected in cases.items():
        payload = python_payloads[case_name]
        assert payload["status"] == expected["status"]
        assert payload["data"]["comparability"] == expected["comparability"]
        assert [point["encut_eV"] for point in payload["data"]["scan_points"]] == [400.0, 520.0]
        for calculation in payload["data"]["calculations"]:
            version = calculation["version_evidence"]
            assert version["status"] == expected["version_status"]
            assert version["reported_versions"] == expected["versions"]
            assert version["unrecognized_marker_count"] == expected["unrecognized"]
        if expected["version_status"] != "observed_supported":
            assert not any(
                check["status"] == "not_applicable" and check["code"].startswith("applicability.")
                for check in payload["data"]["checks"]
            )

    exported = json.dumps({"python": python_payloads, "mcp": mcp_payloads}, ensure_ascii=False)
    assert "F01_V4_COLON_PRIVATE_CANARY" not in exported
    assert "/synthetic/private/path" not in exported

    audit_path = dftw_home / "logs" / "workbench.jsonl"
    audit_raw = audit_path.read_bytes()
    audit_lines = [json.loads(line) for line in audit_raw.decode("utf-8", errors="strict").splitlines()]
    event_ids = [line["event_id"] for line in audit_lines]
    assert audit_raw
    assert len(event_ids) >= 9
    assert all(event_ids)
    assert len(event_ids) == len(set(event_ids))
    assert b"F01_V4_COLON_PRIVATE_CANARY" not in audit_raw
    assert b"/synthetic/private/path" not in audit_raw
    audit_record = {
        "path": str(audit_path),
        "bytes": len(audit_raw),
        "sha256": digest(audit_raw),
        "line_count": len(audit_lines),
        "unique_event_ids": len(set(event_ids)),
        "event_ids": event_ids,
    }
    (capture_root / "audit.jsonl").write_bytes(audit_raw)
    final_record = {
        "scope_kind": "synthetic runtime/CLI/MCP version boundary only",
        "home": str(dftw_home),
        "workspace": str(workspace),
        "case_expectations": cases,
        "python_calls": python_records,
        "cli_calls": [json.loads(path.read_text(encoding="utf-8")) for path in sorted((capture_root / "cli").glob("*/command-result.json"))],
        "mcp_session": mcp_record,
        "audit": audit_record,
        "response_parity": True,
        "data_boundary": "All calculation inputs and canaries in pytest basetemp are synthetic; no real POTCAR body or prohibited scientific files were read.",
    }
    (capture_root / "entry-results.json").write_text(json.dumps(final_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.mark.subprocess
def test_compare_raw_outcar_version_bytes_match_python_cli_and_response_first_mcp(
    dftw_home: Path, tmp_path: Path
) -> None:
    workspace = tmp_path / "synthetic-raw-byte-version-workspace"
    workspace.mkdir()
    raw_canary = b"F01_V5_BYTE_CANARY"
    private_path = b"/synthetic/private/v5"
    scenarios = {
        "clean": {
            "marker": b" VASP.6.5.0 24Sep2024\n",
            "status": "partial",
            "comparability": "partially_comparable",
            "version_status": "observed_supported",
            "versions": ["6.5.0"],
            "unrecognized": 0,
        },
        "invalid-suffix": {
            "marker": b" VASP.6.5.0\xffF01_V5_BYTE_CANARY /synthetic/private/v5\n",
            "status": "unknown",
            "comparability": "unknown",
            "version_status": "unrecognized",
            "versions": [],
            "unrecognized": 1,
        },
        "invalid-token-interior": {
            "marker": b" VASP.6.\xff5.0 F01_V5_BYTE_CANARY /synthetic/private/v5\n",
            "status": "unknown",
            "comparability": "unknown",
            "version_status": "unrecognized",
            "versions": [],
            "unrecognized": 1,
        },
        "invalid-marker-interior": {
            "marker": b" VA\xffSP.6.5.0:F01_V5_BYTE_CANARY /synthetic/private/v5\n",
            "status": "unknown",
            "comparability": "unknown",
            "version_status": "unrecognized",
            "versions": [],
            "unrecognized": 1,
        },
        "mixed-invalid-suffix": {
            "marker": (
                b" VASP.6.5.0 24Sep2024\n"
                b" VASP.6.5.0\xffF01_V5_BYTE_CANARY /synthetic/private/v5\n"
            ),
            "status": "unknown",
            "comparability": "unknown",
            "version_status": "unrecognized",
            "versions": ["6.5.0"],
            "unrecognized": 1,
        },
        "mixed-invalid-marker-interior": {
            "marker": (
                b" VASP.6.5.0 24Sep2024\n"
                b" VA\xffSP.6.5.0:F01_V5_BYTE_CANARY /synthetic/private/v5\n"
            ),
            "status": "unknown",
            "comparability": "unknown",
            "version_status": "unrecognized",
            "versions": ["6.5.0"],
            "unrecognized": 1,
        },
        "unrelated-invalid-body": {
            "marker": b" VASP.6.5.0 24Sep2024\n",
            "body_suffix": b"\xff F01_V5_BYTE_CANARY /synthetic/private/v5\n",
            "status": "partial",
            "comparability": "partially_comparable",
            "version_status": "observed_supported",
            "versions": ["6.5.0"],
            "unrecognized": 0,
        },
    }
    arguments_by_case: dict[str, dict] = {}
    raw_input_records: list[dict] = []
    for case_name, scenario in scenarios.items():
        calculation_paths = [f"{case_name}-400", f"{case_name}-520"]
        for calculation_path, encut, energy in zip(
            calculation_paths, (400, 520), (-10.0, -10.1), strict=True
        ):
            _comparison_fixture(workspace, calculation_path, encut=encut, energy=energy)
            calc = workspace / calculation_path
            outcar_path = calc / "OUTCAR"
            existing = outcar_path.read_bytes()
            non_version_lines = [
                line for line in existing.splitlines(keepends=True) if b"vasp." not in line.lower()
            ]
            raw_input = scenario["marker"] + b"".join(non_version_lines)
            raw_input += scenario.get("body_suffix", b"")
            outcar_path.write_bytes(raw_input)
            raw_input_records.append(
                {
                    "case": case_name,
                    "calculation_path": calculation_path,
                    "outcar_path": str(outcar_path),
                    "bytes": len(raw_input),
                    "sha256": hashlib.sha256(raw_input).hexdigest(),
                    "marker_hex": scenario["marker"].hex(),
                    "full_input_hex": raw_input.hex(),
                }
            )
        arguments_by_case[case_name] = {
            "workspace_id": "project",
            "calculation_paths": calculation_paths,
            "purpose": "encut_convergence",
            "energy_quantity": "free_energy_TOTEN_eV",
            "scan_protocol": "uniform_fixed_fractional",
        }

    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp"])
    WorkspaceRegistry(config).add(name="synthetic-byte-version", path=workspace, workspace_id="project")

    capture_root = tmp_path / "F01-v5-raw-byte-entry-evidence"
    capture_root.mkdir()
    (capture_root / "raw-inputs.json").write_text(
        json.dumps(raw_input_records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    selected_env_keys = (
        "DFTW_CONFIG", "DFTW_HOME", "TEMP", "TMP", "TMPDIR", "PYTHONPATH", "PYTHONHOME",
        "VASP_PP_PATH", "PMG_VASP_PSP_DIR", "DFTW_PRIVATE_GAAS_ROOT", "DFTW_SUMO_PYTHON",
    )

    def isolated_env(temp_dir: Path) -> dict[str, str]:
        temp_dir.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        for key in list(env):
            upper = key.upper()
            if upper.startswith(("DFTW_", "VASP_", "PMG_")) or upper in {
                "PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE",
                "MPLBACKEND", "MPLCONFIGDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
            }:
                env.pop(key, None)
        env.update(
            {
                "DFTW_CONFIG": "",
                "DFTW_HOME": str(dftw_home),
                "TEMP": str(temp_dir),
                "TMP": str(temp_dir),
                "TMPDIR": str(temp_dir),
                "PYTHONPATH": str(SOURCE_ROOT),
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        return env

    python_payloads: dict[str, dict] = {}
    python_records: list[dict] = []
    with Workbench.from_config(home=dftw_home) as workbench:
        for case_name, arguments in arguments_by_case.items():
            started = time.perf_counter()
            payload = workbench.call("vasp.compare_calculations", **arguments).to_jsonable()
            duration = time.perf_counter() - started
            result_path = capture_root / f"python-{case_name}.json"
            raw_result = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
            result_path.write_bytes(raw_result)
            python_payloads[case_name] = payload
            python_records.append(
                {
                    "entry": "Python Workbench.call",
                    "case": case_name,
                    "cwd": str(Path.cwd()),
                    "environment": {key: os.environ.get(key) for key in selected_env_keys},
                    "duration_seconds": duration,
                    "exit_code": 0,
                    "response": {
                        "path": str(result_path), "bytes": len(raw_result),
                        "sha256": hashlib.sha256(raw_result).hexdigest(),
                    },
                }
            )

    cli_records: list[dict] = []
    cli_payloads: dict[str, dict] = {}
    for case_name, arguments in arguments_by_case.items():
        cli_dir = capture_root / "cli" / case_name
        cli_dir.mkdir(parents=True)
        env = isolated_env(cli_dir / "temp")
        argv = [
            sys.executable, "-B", "-m", "dft_workbench", "--home", str(dftw_home),
            "--config", str(dftw_home / "config.toml"), "--json", "call",
            "vasp.compare_calculations", "--params", json.dumps(arguments, ensure_ascii=False),
        ]
        started = time.perf_counter()
        completed = subprocess.run(
            argv, cwd=Path.cwd(), env=env, capture_output=True, timeout=60, check=False
        )
        duration = time.perf_counter() - started
        stdout_path, stderr_path = cli_dir / "stdout.bin", cli_dir / "stderr.bin"
        stdout_path.write_bytes(completed.stdout)
        stderr_path.write_bytes(completed.stderr)
        assert completed.returncode == 0
        assert completed.stderr == b""
        cli_payload = json.loads(completed.stdout.decode("utf-8", errors="strict"))
        assert cli_payload == python_payloads[case_name]
        cli_payloads[case_name] = cli_payload
        record = {
            "entry": "CLI subprocess", "case": case_name, "argv": argv, "cwd": str(Path.cwd()),
            "environment": {key: env.get(key) for key in selected_env_keys},
            "duration_seconds": duration, "exit_code": completed.returncode,
            "stdout": {"path": str(stdout_path), "bytes": len(completed.stdout), "sha256": hashlib.sha256(completed.stdout).hexdigest()},
            "stderr": {"path": str(stderr_path), "bytes": len(completed.stderr), "sha256": hashlib.sha256(completed.stderr).hexdigest()},
        }
        (cli_dir / "command-result.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        cli_records.append(record)

    mcp_dir = capture_root / "mcp"
    mcp_dir.mkdir()
    env = isolated_env(mcp_dir / "temp")
    argv = [
        sys.executable, "-B", "-m", "dft_workbench", "--home", str(dftw_home),
        "--config", str(dftw_home / "config.toml"), "mcp", "serve",
    ]
    started = time.perf_counter()
    process = subprocess.Popen(
        argv, cwd=Path.cwd(), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    sent_frames: list[bytes] = []
    received_frames: list[bytes] = []
    mcp_payloads: dict[str, dict] = {}
    responded_ids: list[int] = []
    stdout_tail = b""
    stderr_raw = b""
    mcp_return_code: int | None = None
    mcp_exception: str | None = None
    try:
        initialize = (
            json.dumps(
                {
                    "jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "f01-v5-raw-byte", "version": "1"},
                    },
                }
            ) + "\n"
        ).encode("utf-8")
        sent_frames.append(initialize)
        process.stdin.write(initialize)
        process.stdin.flush()
        initialize_response = process.stdout.readline()
        assert initialize_response
        received_frames.append(initialize_response)
        assert json.loads(initialize_response)["id"] == 1

        notification = (
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}) + "\n"
        ).encode("utf-8")
        sent_frames.append(notification)
        process.stdin.write(notification)
        process.stdin.flush()

        for request_id, (case_name, arguments) in enumerate(arguments_by_case.items(), start=2):
            request = (
                json.dumps(
                    {
                        "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                        "params": {"name": "vasp_compare_calculations", "arguments": arguments},
                    },
                    ensure_ascii=False,
                ) + "\n"
            ).encode("utf-8")
            sent_frames.append(request)
            process.stdin.write(request)
            process.stdin.flush()
            response_line = process.stdout.readline()
            assert response_line, f"MCP did not respond before stdin close for id {request_id}"
            received_frames.append(response_line)
            response = json.loads(response_line.decode("utf-8", errors="strict"))
            assert response["id"] == request_id
            tool_result = response["result"]
            assert tool_result["isError"] is False
            text_payload = json.loads(tool_result["content"][0]["text"])
            assert tool_result["structuredContent"] == text_payload
            assert text_payload == python_payloads[case_name]
            mcp_payloads[case_name] = text_payload
            responded_ids.append(request_id)
    except Exception as exc:
        # Preserve synthetic command evidence if the response-first probe fails.
        mcp_exception = type(exc).__name__
        raise
    finally:
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        try:
            if process.stdout:
                stdout_tail = process.stdout.read()
            if process.stderr:
                stderr_raw = process.stderr.read()
            mcp_return_code = process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            if process.stdout:
                stdout_tail += process.stdout.read()
            if process.stderr:
                stderr_raw += process.stderr.read()
            mcp_return_code = process.wait(timeout=15)
        if process.stdin:
            process.stdin.close()
        if process.stdout:
            process.stdout.close()
        if process.stderr:
            process.stderr.close()
        stdout_bytes = b"".join(received_frames) + stdout_tail
        input_bytes = b"".join(sent_frames)
        input_path, stdout_path, stderr_path = mcp_dir / "input.wire", mcp_dir / "stdout.wire", mcp_dir / "stderr.bin"
        input_path.write_bytes(input_bytes)
        stdout_path.write_bytes(stdout_bytes)
        stderr_path.write_bytes(stderr_raw)
        mcp_record = {
            "entry": "response-first real MCP stdio wire; stdin stays open until all tools/call responses arrive",
            "argv": argv, "cwd": str(Path.cwd()),
            "environment": {key: env.get(key) for key in selected_env_keys},
            "duration_seconds": time.perf_counter() - started,
            "exit_code": mcp_return_code,
            "request_ids": [1, *range(2, 2 + len(arguments_by_case))],
            "request_ids_responded_before_stdin_close": [1, *responded_ids],
            "stdin_closed_after_responses": len(responded_ids) == len(arguments_by_case),
            "input_wire": {"path": str(input_path), "bytes": len(input_bytes), "sha256": hashlib.sha256(input_bytes).hexdigest()},
            "stdout": {"path": str(stdout_path), "bytes": len(stdout_bytes), "sha256": hashlib.sha256(stdout_bytes).hexdigest()},
            "stderr": {"path": str(stderr_path), "bytes": len(stderr_raw), "sha256": hashlib.sha256(stderr_raw).hexdigest()},
            "stdout_tail_after_last_response": {"bytes": len(stdout_tail), "sha256": hashlib.sha256(stdout_tail).hexdigest()},
            "exception_category": mcp_exception,
        }
        (mcp_dir / "command-result.json").write_text(
            json.dumps(mcp_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    assert mcp_return_code == 0
    assert stderr_raw == b""
    assert stdout_tail == b""
    assert len(responded_ids) == len(arguments_by_case)

    for case_name, scenario in scenarios.items():
        payload = python_payloads[case_name]
        assert payload["status"] == scenario["status"]
        assert payload["data"]["comparability"] == scenario["comparability"]
        assert [point["encut_eV"] for point in payload["data"]["scan_points"]] == [400.0, 520.0]
        for calculation in payload["data"]["calculations"]:
            version = calculation["version_evidence"]
            assert version["status"] == scenario["version_status"]
            assert version["reported_versions"] == scenario["versions"]
            assert version["unrecognized_marker_count"] == scenario["unrecognized"]
        if scenario["version_status"] != "observed_supported":
            assert not any(
                check["status"] == "not_applicable" and check["code"].startswith("applicability.")
                for check in payload["data"]["checks"]
            )

    result_bytes = json.dumps(
        {"python": python_payloads, "cli": cli_payloads, "mcp": mcp_payloads}, ensure_ascii=False
    ).encode("utf-8")
    assert raw_canary not in result_bytes
    assert private_path not in result_bytes
    assert b"\xff" not in result_bytes
    mcp_wire = (mcp_dir / "stdout.wire").read_bytes()
    assert raw_canary not in mcp_wire
    assert private_path not in mcp_wire

    audit_path = dftw_home / "logs" / "workbench.jsonl"
    audit_raw = audit_path.read_bytes()
    audit_lines = [
        json.loads(line)
        for line in audit_raw.decode("utf-8", errors="strict").splitlines()
        if line
    ]
    command_rows = [
        row for row in audit_lines
        if row.get("event") == "command" and row.get("command") == "vasp.compare_calculations"
    ]
    expected_calls = (
        [{"entry": "Python Workbench.call", "case": case} for case in scenarios]
        + [{"entry": "CLI subprocess", "case": case} for case in scenarios]
        + [{"entry": "MCP tools/call", "case": case} for case in scenarios]
    )
    assert len(command_rows) == len(expected_calls)
    event_ids = [row["event_id"] for row in command_rows]
    assert all(event_ids) and len(event_ids) == len(set(event_ids))
    assert audit_raw and raw_canary not in audit_raw and private_path not in audit_raw
    audit_correlations = [
        {**expected, "event_id": row["event_id"], "status": row["status"], "duration_ms": row["duration_ms"]}
        for expected, row in zip(expected_calls, command_rows, strict=True)
    ]
    audit_copy = capture_root / "audit.jsonl"
    audit_copy.write_bytes(audit_raw)

    final_record = {
        "scope_kind": "synthetic raw-byte version decoding across Python, CLI and response-first MCP",
        "cwd": str(Path.cwd()),
        "home": str(dftw_home),
        "workspace": str(workspace),
        "raw_inputs": raw_input_records,
        "expectations": {
            name: {key: value for key, value in scenario.items() if key not in {"marker", "body_suffix"}}
            for name, scenario in scenarios.items()
        },
        "python_calls": python_records,
        "cli_calls": cli_records,
        "mcp_session": mcp_record,
        "audit": {
            "path": str(audit_copy), "bytes": len(audit_raw), "sha256": hashlib.sha256(audit_raw).hexdigest(),
            "line_count": len(audit_lines), "comparison_call_count": len(command_rows),
            "unique_event_ids": len(set(event_ids)), "per_call_event_ids": audit_correlations,
        },
        "response_parity": True,
        "safety_assertions": {
            "canary_and_synthetic_path_absent_from_results_wire_and_audit": True,
            "undecodable_byte_absent_from_serialized_results": True,
            "malformed_versions_unknown_and_no_version_not_applicable": True,
            "fixtures_are_synthetic": True,
        },
        "data_boundary": "All OUTCAR files are synthetic bytes written by this test under pytest basetemp; no real VASP directory or backend is used.",
    }
    (capture_root / "entry-results.json").write_text(
        json.dumps(final_record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


@pytest.mark.subprocess
@pytest.mark.parametrize(
    ("case", "calculation_paths", "expected_readable", "expected_failed"),
    [
        ("two-missing", ["missing-a", "missing-b"], 0, 2),
        ("two-empty", ["empty-a", "empty-b"], 0, 2),
        ("mixed-missing-empty", ["missing-a", "empty-a"], 0, 2),
        ("one-readable", ["calc-readable", "missing-a"], 1, 1),
    ],
)
def test_compare_zero_or_one_readable_inputs_match_python_cli_and_actual_mcp(
    dftw_home: Path,
    tmp_path: Path,
    case: str,
    calculation_paths: list[str],
    expected_readable: int,
    expected_failed: int,
) -> None:
    root = tmp_path / "synthetic-workspace"
    root.mkdir()
    for name in ("empty-a", "empty-b"):
        (root / name).mkdir()
    if expected_readable:
        _comparison_fixture(root, "calc-readable", encut=400, energy=-10.0)
    WorkspaceRegistry(Config.load(home=dftw_home)).add(
        name=f"empty-project-{case}", path=root, workspace_id="project"
    )
    arguments = {
        "workspace_id": "project",
        "calculation_paths": calculation_paths,
        "purpose": "encut_convergence",
    }

    python_payload = Workbench.from_config(home=dftw_home).call(
        "vasp.compare_calculations", **arguments
    ).to_jsonable()
    (tmp_path / "python-result.json").write_text(
        json.dumps(python_payload, indent=2) + "\n", encoding="utf-8"
    )

    cli_temp = tmp_path / "cli-temp"
    cli_temp.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "DFTW_HOME": str(dftw_home),
            "DFTW_CONFIG": "",
            "TEMP": str(cli_temp),
            "TMP": str(cli_temp),
        }
    )
    argv = [
        sys.executable,
        "-m",
        "dft_workbench",
        "--home",
        str(dftw_home),
        "--json",
        "call",
        "vasp.compare_calculations",
        "--params",
        json.dumps(arguments),
    ]
    cli = subprocess.run(argv, capture_output=True, env=env, timeout=60, check=False)
    cli_stdout_path = tmp_path / "cli-stdout.bin"
    cli_stderr_path = tmp_path / "cli-stderr.bin"
    cli_stdout_path.write_bytes(cli.stdout)
    cli_stderr_path.write_bytes(cli.stderr)
    assert cli.returncode == 0, cli.stderr.decode("utf-8", errors="replace")
    cli_payload = json.loads(cli.stdout.decode("utf-8"))
    (tmp_path / "cli-command-result.json").write_text(
        json.dumps(
            {
                "argv": argv,
                "cwd": str(Path.cwd()),
                "environment": {key: env[key] for key in ("DFTW_HOME", "DFTW_CONFIG", "TEMP", "TMP")},
                "exit_code": cli.returncode,
                "stdout": {
                    "path": str(cli_stdout_path),
                    "bytes": len(cli.stdout),
                    "sha256": hashlib.sha256(cli.stdout).hexdigest(),
                },
                "stderr": {
                    "path": str(cli_stderr_path),
                    "bytes": len(cli.stderr),
                    "sha256": hashlib.sha256(cli.stderr).hexdigest(),
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    mcp_result = _mcp_tool_payload_with_capture(
        dftw_home,
        "vasp_compare_calculations",
        arguments,
        tmp_path / "mcp-capture",
    )
    assert mcp_result["isError"] is False
    mcp_payload = json.loads(mcp_result["content"][0]["text"])
    assert python_payload == cli_payload == mcp_payload
    assert python_payload["status"] == "partial"
    assert python_payload["data"]["comparability"] == "unknown"
    assert python_payload["data"]["coverage"] == {
        "requested_count": 2,
        "readable_count": expected_readable,
        "failed_count": expected_failed,
        "all_inputs_read": False,
        "analysis_scope": "readable_subset_only",
    }
    rows = python_payload["data"]["calculations"]
    assert [item["requested_index"] for item in rows] == [1, 2]
    assert sum(item["read_status"] == "read" for item in rows) == expected_readable
    assert sum(item["read_status"] == "failed" for item in rows) == expected_failed
    assert len(python_payload["data"]["failed_inputs"]) == expected_failed
    assert all(item["error_code"] for item in python_payload["data"]["failed_inputs"])
    failed_indices = {item["requested_index"] for item in python_payload["data"]["failed_inputs"]}
    points = python_payload["data"]["scan_points"]
    assert [item["requested_index"] for item in points] == [1, 2]
    assert all(
        point["encut_eV"] is None
        and point["encut_available"] is False
        and point["encut_source"] is None
        for point in points
        if point["requested_index"] in failed_indices
    )


@pytest.mark.subprocess
def test_three_entry_public_ranking_retains_blocker_and_identity_unknown(
    dftw_home: Path, tmp_path: Path
) -> None:
    root = tmp_path / "synthetic-ranking"
    root.mkdir()
    for name, encut, energy in (
        ("calc-400", 400, -10.0),
        ("calc-460", 460, -10.05),
        ("calc-520", 520, -10.1),
    ):
        _comparison_fixture(root, name, encut=encut, energy=energy)
    WorkspaceRegistry(Config.load(home=dftw_home)).add(
        name="ranking-project", path=root, workspace_id="project"
    )
    arguments = {
        "workspace_id": "project",
        "calculation_paths": ["calc-400", "calc-460", "calc-520"],
        "purpose": "energy_ranking",
    }
    python_payload = Workbench.from_config(home=dftw_home).call(
        "vasp.compare_calculations", **arguments
    ).to_jsonable()
    cli_temp = tmp_path / "cli-temp"
    cli_temp.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "DFTW_HOME": str(dftw_home),
            "DFTW_CONFIG": "",
            "TEMP": str(cli_temp),
            "TMP": str(cli_temp),
        }
    )
    argv = [
        sys.executable,
        "-m",
        "dft_workbench",
        "--home",
        str(dftw_home),
        "--json",
        "call",
        "vasp.compare_calculations",
        "--params",
        json.dumps(arguments),
    ]
    cli = subprocess.run(argv, capture_output=True, env=env, timeout=60, check=False)
    cli_stdout_path = tmp_path / "cli-stdout.bin"
    cli_stderr_path = tmp_path / "cli-stderr.bin"
    cli_stdout_path.write_bytes(cli.stdout)
    cli_stderr_path.write_bytes(cli.stderr)
    assert cli.returncode == 0, cli.stderr.decode("utf-8", errors="replace")
    cli_payload = json.loads(cli.stdout.decode("utf-8"))
    (tmp_path / "cli-command-result.json").write_text(
        json.dumps(
            {
                "argv": argv,
                "cwd": str(Path.cwd()),
                "environment": {key: env[key] for key in ("DFTW_HOME", "DFTW_CONFIG", "TEMP", "TMP")},
                "exit_code": cli.returncode,
                "stdout": {
                    "path": str(cli_stdout_path),
                    "bytes": len(cli.stdout),
                    "sha256": hashlib.sha256(cli.stdout).hexdigest(),
                },
                "stderr": {
                    "path": str(cli_stderr_path),
                    "bytes": len(cli.stderr),
                    "sha256": hashlib.sha256(cli.stderr).hexdigest(),
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    mcp_result = _mcp_tool_payload_with_capture(
        dftw_home,
        "vasp_compare_calculations",
        arguments,
        tmp_path / "mcp-capture",
    )
    assert mcp_result["isError"] is False
    mcp_payload = json.loads(mcp_result["content"][0]["text"])
    assert python_payload == cli_payload == mcp_payload
    data = python_payload["data"]
    assert python_payload["status"] == "partial"
    assert data["comparability"] == "not_comparable"
    assert any(item["code"] == "parameter.ENCUT" for item in data["conflicts"])
    assert any(item["code"] == "potential.execution_identity" for item in data["unknowns"])
    assert data["coverage"] == {
        "requested_count": 3,
        "readable_count": 3,
        "failed_count": 0,
        "all_inputs_read": True,
        "analysis_scope": "full_request",
    }
    assert [item["requested_index"] for item in data["calculations"]] == [1, 2, 3]

@pytest.mark.subprocess
@pytest.mark.parametrize("command,selection,status", [
    ("qe.inspect_calculation", {"target_pressure_kbar": 3}, "ok"),
    ("qe.read_scf", {"view": "iterations", "limit": 2}, "partial"),
    ("qe.read_forces", {"cycle_index": 2, "limit": 1, "target_pressure_kbar": 0}, "partial"),
    ("qe.read_forces", {"cycle_index": 3}, "unknown"),
])
def test_qe_through_all_three_entries(
    dftw_home: Path, tmp_path: Path, command: str, selection: dict, status: str,
) -> None:
    from qe_fixtures import relax

    root = tmp_path / "calculation"
    root.mkdir()
    (root / "vc-relax.out").write_text(relax(forces=status != "unknown"), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["qe"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", "source": "vc-relax.out", **selection}
    expected = Workbench(config).call_dict(command, **args)
    assert expected["status"] == status
    completed = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    assert completed.returncode == 0, completed.stderr
    mcp = _mcp_tool_result(dftw_home, command.replace(".", "_"), json.dumps(args))
    assert not mcp["isError"]
    assert expected == json.loads(completed.stdout) == mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])

    assert "private-source-do-not-echo" not in completed.stdout + completed.stderr + json.dumps(mcp)


@pytest.mark.subprocess
def test_qe_malformed_output_through_all_three_entries(dftw_home: Path, tmp_path: Path) -> None:
    from qe_fixtures import HEADER, cycle

    root = tmp_path / "pw"
    root.mkdir()
    (root / "pw.out").write_text(HEADER + cycle("private-source-do-not-echo"), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["qe"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project"}
    expected = Workbench(config).call_dict("qe.inspect_calculation", **args)
    completed = _run_dftw(dftw_home, "--json", "call", "qe.inspect_calculation", "--params", json.dumps(args))
    assert completed.returncode != 0
    mcp = _mcp_tool_result(dftw_home, "qe_inspect_calculation", json.dumps(args))
    assert mcp["isError"]
    responses = expected, json.loads(completed.stdout), mcp["structuredContent"], json.loads(mcp["content"][0]["text"])
    for response in responses:
        assert response["errors"][0]["code"] == "CALCULATION_INVALID"
        assert response["errors"][0]["details"]["reason"] == "pw_number"
    assert "private-source-do-not-echo" not in completed.stdout + completed.stderr + json.dumps(mcp)

@pytest.mark.subprocess
@pytest.mark.parametrize("dataset,fmt,opts,status", [
    ("qe_forces", "csv", {"target_pressure_kbar": 3}, "ok"),
    ("bader", "json", {}, "partial"),
])
def test_export_scientific_table_through_three_entries(
    dftw_home: Path, tmp_path: Path, dataset: str, fmt: str, opts: dict, status: str,
) -> None:
    from bader_fixtures import acf
    from qe_fixtures import relax

    root = tmp_path / "tables"
    root.mkdir()
    (root / "pw.out").write_text(relax(), encoding="utf-8")
    (root / "ACF.dat").write_text(acf(), encoding="utf-8")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "qe", "data_export"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    wb = Workbench(config)
    command = "data_export.export_table"

    def args(label):
        return dict(workspace_id="project", dataset=dataset, format=fmt, output_path=f"{label}.{fmt}", **opts)

    python = wb.call_dict(command, **args("python"))
    cli = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args("cli")))
    assert cli.returncode == 0, cli.stderr
    mcp = _mcp_tool_result(dftw_home, "data_export_export_table", json.dumps(args("mcp")))
    assert not mcp["isError"] and mcp["structuredContent"] == json.loads(mcp["content"][0]["text"])
    results = [python, json.loads(cli.stdout), mcp["structuredContent"]]
    assert "private-source-do-not-echo" not in json.dumps(results) + cli.stderr
    assert all(r["status"] == status for r in results)
    assert len({r["data"]["publication"]["operation_id"] for r in results}) == 3
    baseline = python["data"]
    for label, result in zip(("python", "cli", "mcp"), results, strict=True):
        assert result["warnings"] == python["warnings"]
        data = result["data"]
        assert data["output_path"] == args(label)["output_path"]
        for key in ("output_sha256", "row_count", "columns", "verification"):
            assert data[key] == baseline[key]
        for key in ("table", "source_files", "status", "warnings", "staged_numeric_readback"):
            assert data["manifest"][key] == baseline["manifest"][key]
    check = {"manifest_path": baseline["manifest_path"]}
    expected = wb.call_dict("data_export.validate", **check)
    assert expected["data"]["verified"] and expected["data"]["status"] == status
    cli = _run_dftw(dftw_home, "--json", "call", "data_export.validate", "--params", json.dumps(check))
    assert cli.returncode == 0 and json.loads(cli.stdout) == expected
    assert _mcp_tool_payload(dftw_home, "data_export_validate", check) == expected


@pytest.mark.subprocess
def test_table_selection_error_is_consistent_across_entry_points(dftw_home: Path) -> None:
    command = "data_export.export_table"
    args = {"workspace_id": "p", "dataset": "trajectory", "format": "json", "stride": 3}
    result = Workbench(Config.load(home=dftw_home)).call_dict(command, **args)
    cli = _run_dftw(dftw_home, "--json", "call", command, "--params", json.dumps(args))
    mcp = _mcp_tool_result(dftw_home, "data_export_export_table", json.dumps(args))
    assert cli.returncode != 0 and mcp["isError"]
    for reply in (result, json.loads(cli.stdout), mcp["structuredContent"], json.loads(mcp["content"][0]["text"])):
        assert reply["status"] == "invalid" and reply["errors"][0]["code"] == "ARGUMENT_INVALID"


@pytest.mark.subprocess
def test_read_ionic_frames_through_three_entries(dftw_home: Path, tmp_path: Path) -> None:
    root = tmp_path / "ionic"
    root.mkdir()
    outcar = (
        " vasp.6.5.0 16Dec24 complex\n"
        "   VRHFIN =Cu: d10 s1\n"
        "   ions per type =              1\n"
        "   NIONS =      1\n"
        "   NSW    =      1    number of steps for IOM\n"
        "   IBRION =      2    ionic relax: 0-MD 1-quasi-New 2-CG\n"
        "   ISPIN  =      1    spin polarized calculation?\n"
        "      direct lattice vectors                 reciprocal lattice vectors\n"
        "      4.000000000  0.000000000  0.000000000     0.250000000  0.000000000  0.000000000\n"
        "      0.000000000  4.000000000  0.000000000     0.000000000  0.250000000  0.000000000\n"
        "      0.000000000  0.000000000 10.000000000     0.000000000  0.000000000  0.100000000\n"
        "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        "  aborting loop because EDIFF is reached\n"
        "  in kB       1.00000   2.00000   3.00000   0.00000   0.00000   0.00000\n"
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      2.00000        0.030000     0.040000     0.000000\n"
        " -----------------------------------------------------------------------------------\n"
        "  FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        "  ---------------------------------------------------\n"
        "  free  energy   TOTEN  =      -5.50000000 eV\n"
        "  energy  without entropy=     -5.40000000  energy(sigma->0) =     -5.45000000\n"
        " General timing and accounting informations for this job:\n"
    )
    (root / "OUTCAR").write_text(outcar, encoding="utf-8", newline="\n")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")
    args = {"workspace_id": "project", "include_sites": True}
    python = Workbench(config).call_dict("vasp.read_ionic_frames", **args)
    cli = _run_dftw(dftw_home, "--json", "call", "vasp.read_ionic_frames", "--params", json.dumps(args))
    assert cli.returncode == 0, cli.stderr
    mcp = _mcp_tool_payload(dftw_home, "vasp_read_ionic_frames", args)
    assert python["status"] == "ok"
    assert json.loads(cli.stdout) == python
    assert mcp == python
    assert python["data"]["rows"][0]["forces_eV_per_A"] == [[0.03, 0.04, 0.0]]


@pytest.mark.subprocess
def test_export_extxyz_through_three_entries(dftw_home: Path, tmp_path: Path) -> None:
    root = tmp_path / "extxyz_src"
    root.mkdir()
    outcar = (
        " vasp.6.5.0 16Dec24 complex\n"
        "   VRHFIN =Cu: d10 s1\n"
        "   ions per type =              1\n"
        "   NIONS =      1\n"
        "   NSW    =      1    number of steps for IOM\n"
        "   IBRION =      2    ionic relax: 0-MD 1-quasi-New 2-CG\n"
        "   ISPIN  =      1    spin polarized calculation?\n"
        "      direct lattice vectors                 reciprocal lattice vectors\n"
        "      4.000000000  0.000000000  0.000000000     0.250000000  0.000000000  0.000000000\n"
        "      0.000000000  4.000000000  0.000000000     0.000000000  0.250000000  0.000000000\n"
        "      0.000000000  0.000000000 10.000000000     0.000000000  0.000000000  0.100000000\n"
        "--------------------------------------- Iteration      1(   1)  ---------------------------------------\n"
        "  aborting loop because EDIFF is reached\n"
        "  in kB       1.00000   2.00000   3.00000   0.10000   0.20000   0.30000\n"
        " POSITION                                       TOTAL-FORCE (eV/Angst)\n"
        " -----------------------------------------------------------------------------------\n"
        "      0.00000      0.00000      2.00000        0.030000     0.040000     0.000000\n"
        " -----------------------------------------------------------------------------------\n"
        "  FREE ENERGIE OF THE ION-ELECTRON SYSTEM (eV)\n"
        "  ---------------------------------------------------\n"
        "  free  energy   TOTEN  =      -5.50000000 eV\n"
        "  energy  without entropy=     -5.40000000  energy(sigma->0) =     -5.45000000\n"
        " General timing and accounting informations for this job:\n"
    )
    (root / "OUTCAR").write_text(outcar, encoding="utf-8", newline="\n")
    config = Config.load(home=dftw_home)
    config.set_enabled_plugins(["vasp", "data_export"])
    WorkspaceRegistry(config).add(name="project", path=root, workspace_id="project")

    def args(entry: str) -> dict:
        return {"workspace_id": "project", "output_path": f"mlip/{entry}.extxyz"}

    python = Workbench(config).call_dict("data_export.export_extxyz", **args("python"))
    cli = _run_dftw(dftw_home, "--json", "call", "data_export.export_extxyz", "--params", json.dumps(args("cli")))
    assert cli.returncode == 0, cli.stderr
    cli_payload = json.loads(cli.stdout)
    mcp_payload = _mcp_tool_payload(dftw_home, "data_export_export_extxyz", args("mcp"))

    for entry, payload in (("python", python), ("cli", cli_payload), ("mcp", mcp_payload)):
        assert payload["status"] == "ok", payload
        assert payload["data"]["dataset_kind"] == "mlip.vasp_extxyz"
        assert payload["data"]["frame_count"] == 1
        assert payload["data"]["output_path"] == f"mlip/{entry}.extxyz"
        checked = _mcp_tool_payload(
            dftw_home,
            "data_export_validate",
            {"manifest_path": payload["data"]["manifest_path"]},
        )
        assert checked["status"] == "ok" and checked["data"]["verified"] is True
        assert checked["data"]["dataset_kind"] == "mlip.vasp_extxyz"

    bytes_py = (config.security.output_root / "mlip/python.extxyz").read_bytes()
    bytes_cli = (config.security.output_root / "mlip/cli.extxyz").read_bytes()
    bytes_mcp = (config.security.output_root / "mlip/mcp.extxyz").read_bytes()
    assert bytes_py == bytes_cli == bytes_mcp
