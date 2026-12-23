from __future__ import annotations

import asyncio
import ctypes
import hashlib
import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

import anyio
import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.interfaces.mcp_transport import BoundedInput, BoundedOutput, InputLimitExceeded

LIMIT = 4096
ROOT = Path(__file__).resolve().parents[1]
# A tool deadline includes cold interpreter and SDK startup on Windows.
# Only tests exercising the deadline itself need a short timeout.
CALL_TIMEOUT = 15


def alive(pid: int) -> bool:
    if sys.platform == "win32":
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.OpenProcess.restype = wintypes.HANDLE
        api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = api.OpenProcess(0x1000, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:  # ERROR_INVALID_PARAMETER for a PID that no longer exists
                return False
            raise ctypes.WinError(error)
        try:
            code = wintypes.DWORD()
            if not api.GetExitCodeProcess(handle, ctypes.byref(code)):
                raise ctypes.WinError(ctypes.get_last_error())
            return code.value == 259  # STILL_ACTIVE
        finally:
            api.CloseHandle(handle)

    if sys.platform.startswith("linux"):
        try:
            stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
        except OSError:
            return False
        rparen = stat_text.rfind(")")
        if rparen != -1:
            rest = stat_text[rparen + 2 :].lstrip()
            if rest and rest[0] in {"Z", "X", "x"}:
                return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_for(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "Timed out waiting for owned test process state."
        time.sleep(0.02)


class Connection:
    def __init__(
        self, directory: Path, *, timeout=CALL_TIMEOUT, startup=None, spam=False, plugins=None, fixture=True, prepare=None,
        limit=LIMIT,
    ):
        self.directory = directory
        self.limit = limit
        self.timeout = timeout
        self.home = directory / "home"
        self.home.mkdir(parents=True)
        config = Config.load(home=self.home)
        config.raw["core"]["enabled_plugins"] = plugins or []
        config.raw["mcp"] = {"transport": "stdio", "max_message_bytes": limit, "request_timeout_seconds": timeout}
        config.save()
        if prepare:
            prepare(config)
        env = os.environ.copy()
        env.pop("DFTW_CONFIG", None)
        env.update(
            {
                "DFTW_HOME": str(self.home),
                "TEMP": str(directory / "temp"),
                "TMP": str(directory / "temp"),
                "TMPDIR": str(directory / "temp"),
            }
        )
        (directory / "temp").mkdir()
        env.pop("DFTW_PRIVATE_GAAS_ROOT", None)
        env.pop("DFTW_SUMO_PYTHON", None)
        self.environment = {
            key: env.get(key, "")
            for key in ("DFTW_HOME", "DFTW_CONFIG", "TEMP", "TMP", "TMPDIR", "DFTW_PRIVATE_GAAS_ROOT", "DFTW_SUMO_PYTHON")
        }
        if fixture:
            hook = directory / "hook"
            hook.mkdir()
            (hook / "sitecustomize.py").write_text("from mcp_fault_fixture import install\ninstall()\n")
            env["PYTHONPATH"] = os.pathsep.join([str(hook), str(ROOT / "tests"), str(ROOT / "src")])
            env["DFTW_TEST_FAULT_DIR"] = str(directory)
            if startup:
                env["DFTW_TEST_STARTUP"] = startup
            if spam:
                env["DFTW_TEST_SPAM"] = "1"
        self.process = subprocess.Popen(
            [sys.executable, "-m", "dft_workbench", "--home", str(self.home), "mcp", "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}),
        )
        self.frames = queue.Queue()
        self.raw_frames = []
        self.raw_inputs = bytearray()
        self.stderr = bytearray()

        def read_stdout():
            for frame in iter(self.process.stdout.readline, b""):
                self.raw_frames.append(frame)
                self.frames.put(frame)
            self.frames.put(None)

        def read_stderr():
            self.stderr.extend(self.process.stderr.read())

        self.threads = [
            threading.Thread(target=read_stdout, daemon=True),
            threading.Thread(target=read_stderr, daemon=True),
        ]
        for thread in self.threads:
            thread.start()
        self.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "limits-test", "version": "1"},
                },
            }
        )
        assert self.receive()["result"]["serverInfo"]["name"] == "dft-workbench"
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, data):
        self.write((json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))

    def write(self, frame):
        self.raw_inputs.extend(frame)
        self.process.stdin.write(frame)
        self.process.stdin.flush()

    def call(self, message="pong", request_id=2, name="core_echo", arguments=None):
        self.send(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": {"message": message} if arguments is None else arguments},
            }
        )

    def receive(self, timeout=None):
        # Allow for server-side cleanup and transport after the tool deadline.
        frame = self.frames.get(timeout=self.timeout + 5 if timeout is None else timeout)
        assert frame is not None, f"Server exited ({self.process.poll()}); stderr length={len(self.stderr)}."
        assert len(frame) <= self.limit
        return json.loads(frame)

    def marker(self, name):
        return self.directory / name

    def read_marker_text(self, name: str, *, encoding: str = "utf-8", timeout: float | None = None) -> str:
        path = self.marker(name)
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            try:
                return path.read_text(encoding=encoding)
            except (FileNotFoundError, PermissionError) as exc:
                if time.monotonic() >= deadline:
                    if isinstance(exc, FileNotFoundError):
                        raise AssertionError(f"Timed out waiting for marker {name!r}.") from exc
                    raise
                time.sleep(0.02)

    def worker_tree(self):
        descendant = int(self.read_marker_text("descendant.pid"))
        worker = int(self.read_marker_text("worker.pid"))
        pids = [worker, descendant]
        if self.marker("launcher.pid").exists():
            pids.append(int(self.read_marker_text("launcher.pid")))
        return pids

    def close(self):
        if not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Only this test's server is ever terminated. Its job owns workers.
            self.process.kill()
            self.process.wait(timeout=5)
            raise
        finally:
            for thread in self.threads:
                thread.join(timeout=1)
            self.process.stdout.close()
            self.process.stderr.close()


@pytest.fixture
def connection(tmp_path):
    opened = []

    def create(**kwargs):
        directory = tmp_path / str(len(opened))
        result = Connection(directory, **kwargs)
        opened.append(result)
        return result

    yield create
    for item in opened:
        item.close()


def error_code(response):
    assert response["result"]["isError"] is True
    return response["result"]["structuredContent"]["errors"][0]["code"]


def assert_stopped(connection, pids):
    # The PIDs include both actual writers. Once they exit no later write is possible.
    assert not [pid for pid in pids if alive(pid)]
    assert not connection.marker("worker-late").exists()
    assert not connection.marker("descendant-late").exists()


def save_transport_capture(connection, name, *, worker_pids=()):
    directory = connection.directory / "transport-evidence"
    directory.mkdir(exist_ok=True)
    raw_files = {
        "input": (directory / f"{name}.input.wire", bytes(connection.raw_inputs)),
        "stdout": (directory / f"{name}.stdout.wire", b"".join(connection.raw_frames)),
        "stderr": (directory / f"{name}.stderr.wire", bytes(connection.stderr)),
    }
    for path, payload in raw_files.values():
        path.write_bytes(payload)
    manifest = directory / f"{name}.json"
    manifest.write_text(
        json.dumps(
            {
                "argv": connection.process.args,
                "cwd": str(ROOT),
                "exit_code": connection.process.returncode,
                "worker_pids": list(worker_pids),
                "stdout_frames": len(connection.raw_frames),
                "stderr_bytes": len(connection.stderr),
                "environment": connection.environment,
                "process_tree_reaped": all(not alive(pid) for pid in worker_pids),
                # The default pytest temporary directory can be on another drive.
                "file_base": "manifest_directory",
                "files": {
                    key: {
                        "path": path.name,
                        "bytes": len(payload),
                        "sha256": hashlib.sha256(payload).hexdigest(),
                    }
                    for key, (path, payload) in raw_files.items()
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    saved = json.loads(manifest.read_text(encoding="utf-8"))
    for key, item in saved["files"].items():
        captured = (manifest.parent / item["path"]).read_bytes()
        assert captured == raw_files[key][1]
        assert len(captured) == item["bytes"]
        assert hashlib.sha256(captured).hexdigest() == item["sha256"]


@pytest.mark.subprocess
def test_input_exact_frame_byte_boundary(connection):
    client = connection(fixture=False)
    request = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "core_echo", "arguments": {"message": "雪"}},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    client.write(request + b" " * (LIMIT - len(request) - 1) + b"\n")
    assert client.receive()["result"]["structuredContent"]["data"]["message"] == "雪"


@pytest.mark.subprocess
@pytest.mark.parametrize("frame", [b"SENSITIVE" + b"x" * LIMIT, ("密" * 1400).encode(), b"x" * LIMIT + b"\n"])
def test_oversized_input_closes_without_newline_or_reflection(connection, frame):
    client = connection(fixture=False)
    client.write(frame)
    client.process.wait(timeout=4)
    assert all(b"SENSITIVE" not in item and b"\xe5\xaf\x86" not in item for item in client.raw_frames)


@pytest.mark.subprocess
@pytest.mark.parametrize(
    "message,code", [("fixture:duplicate", "MCP_MESSAGE_TOO_LARGE"), ("fixture:huge", "MCP_MESSAGE_TOO_LARGE")]
)
def test_complete_serialized_output_is_bounded(connection, message, code):
    client = connection()
    client.call(message)
    response = client.receive()
    if "error" in response:
        assert response["error"] == {"code": -32001, "message": code}
    else:
        assert error_code(response) == code
    client.call(request_id=3)
    assert client.receive()["result"]["structuredContent"]["status"] == "ok"


@pytest.mark.subprocess
def test_timeout_keeps_list_responsive_busy_rejected_and_echo_recovers(connection):
    client = connection(timeout=6)
    submitted = time.monotonic()
    client.call("fixture:slow")
    pids = client.worker_tree()
    assert all(alive(pid) for pid in pids)
    started = time.monotonic()
    client.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    listing = client.receive()
    assert listing["id"] == 3 and listing["result"]["tools"][0]["name"] == "core_echo"
    assert time.monotonic() - started < 0.8
    client.call(request_id=4)
    busy = client.receive()
    assert busy["id"] == 4 and error_code(busy) == "MCP_BUSY"
    expired = client.receive()
    assert expired["id"] == 2 and error_code(expired) == "MCP_TIMEOUT"
    elapsed = time.monotonic() - submitted
    timing = json.loads(client.read_marker_text("call-timing.json", encoding="ascii", timeout=5))
    # Keep the hard execution deadline and its original scheduling tolerance.
    # Reaping a process tree and draining its pipes precede the timeout frame.
    assert timing["deadline"] - timing["entered"] == pytest.approx(client.timeout, abs=0.1)
    assert client.timeout - 0.1 <= timing["cleanup"] - timing["entered"] < client.timeout + 1, timing
    assert 0 <= timing["released"] - timing["cleanup"] < 5, timing
    assert client.timeout - 0.1 <= elapsed < client.timeout + 5 + 1, (elapsed, timing)
    assert_stopped(client, pids)
    client.call(request_id=5)
    recovered = client.receive()
    assert recovered["id"] == 5 and recovered["result"]["structuredContent"]["data"]["message"] == "pong"
    assert b"STDERR-SECRET" not in b"".join(client.raw_frames)


@pytest.mark.subprocess
@pytest.mark.parametrize("reason", ["cancel", "eof", "server-kill", "normal"])
def test_owned_process_tree_lifecycle(connection, reason):
    client = connection()
    client.call("fixture:finish" if reason == "normal" else "fixture:slow")
    pids = client.worker_tree()
    started = time.monotonic()
    if reason == "cancel":
        client.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2, "reason": "test"}}
        )
    elif reason == "eof":
        client.process.stdin.close()
        client.process.wait(timeout=3)
    elif reason == "server-kill":
        client.process.kill()
        client.process.wait(timeout=3)
    else:
        assert client.receive()["result"]["isError"] is False
    # Cancellation and abrupt disconnects have no completion response to wait for.
    if reason != "normal":
        def stopped():
            if reason == "cancel" and not client.marker("call-released").exists():
                return False
            return all(not alive(pid) for pid in pids)

        wait_for(stopped, timeout=2)
    assert time.monotonic() - started < 3
    assert_stopped(client, pids)
    if reason == "cancel":
        client.call(request_id=3)
        response = client.receive()
        if response.get("id") == 2:
            response = client.receive()
        assert response["id"] == 3 and response["result"]["isError"] is False
        assert response["result"]["structuredContent"]["data"]["message"] == "pong"


@pytest.mark.subprocess
def test_malformed_huge_worker_wire_does_not_deadlock_cleanup(connection):
    client = connection(spam=True)
    client.call("fixture:finish")
    pids = client.worker_tree()
    assert error_code(client.receive(timeout=3)) == "MCP_WORKER_FAILED"
    assert_stopped(client, pids)


@pytest.mark.subprocess
@pytest.mark.parametrize("reason", ["timeout", "cancel", "eof", "deny"])
def test_startup_cancellation_cleanup_races(connection, reason):
    client = connection(
        timeout=1 if reason == "timeout" else CALL_TIMEOUT,
        startup="deny" if reason == "deny" else "delay",
    )
    client.call("fixture:slow")
    pid = int(client.read_marker_text("startup.pid", timeout=5))
    started = time.monotonic()
    if reason == "cancel":
        client.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}})
    elif reason == "eof":
        client.process.stdin.close()
        client.process.wait(timeout=3)
    else:
        assert error_code(client.receive()) == ("MCP_TIMEOUT" if reason == "timeout" else "MCP_WORKER_FAILED")
    wait_for(lambda: not alive(pid), timeout=2)
    assert time.monotonic() - started < 3
    assert not client.marker("worker.pid").exists(), "No work is allowed before containment admission."


@pytest.mark.subprocess
def test_public_errors_and_partial_semantics(connection):
    client = connection()
    client.call("fixture:partial")
    result = client.receive()["result"]
    assert result["isError"] is False and result["structuredContent"]["status"] == "partial"
    assert result["structuredContent"]["data"]["value"] is None
    client.call("fixture:fail", request_id=3)
    assert error_code(client.receive()) == "MCP_WORKER_FAILED"
    assert b"STDERR-SECRET" not in b"".join(client.raw_frames)


@pytest.mark.subprocess
@pytest.mark.parametrize(
    "frame,limit",
    [
        (b"\xff\n", LIMIT),
        (b"F04-MCP-REJECT-CANARY" + b"x" * LIMIT + b"\n", LIMIT),
        (b'{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"F04-MCP-REJECT-CANARY",}}\n', LIMIT),
        (b"[" * 3000 + b"0" + b"]" * 3000 + b"\n", 8192),
        (b'{"jsonrpc":"2.0","id":1,"method":"x","params":{"n":' + b"9" * 5000 + b"}}\n", 8192),
    ],
    ids=["invalid-utf8", "oversized", "invalid-json", "json-depth-limit", "integer-digit-limit"],
)
def test_rejected_wire_frames_are_quiet_and_reap_active_worker(connection, frame, limit):
    client = connection(limit=limit)
    client.call("fixture:slow")
    pids = client.worker_tree()
    client.write(frame)
    client.process.wait(timeout=5)
    for thread in client.threads:
        thread.join(timeout=2)

    assert client.process.returncode == 0
    assert bytes(client.stderr) == b""
    assert all(json.loads(item) for item in client.raw_frames)
    assert b"F04-MCP-REJECT-CANARY" not in b"".join(client.raw_frames)
    assert_stopped(client, pids)
    save_transport_capture(client, f"rejected-{len(frame)}-bytes", worker_pids=pids)

    reopened = connection(fixture=False)
    reopened.call(request_id=2)
    response = reopened.receive()
    assert response["result"]["structuredContent"]["data"]["message"] == "pong"
    reopened.close()
    save_transport_capture(reopened, "reopened-normal-connection")


@pytest.mark.subprocess
def test_unknown_mcp_tool_and_argument_key_are_not_reflected(connection):
    client = connection(fixture=False)
    canary = "F04-UNKNOWN-NAME-CANARY"
    client.call(name=f"unknown_{canary}")
    unknown_tool = client.receive()["result"]["structuredContent"]
    assert unknown_tool["command"] == "unregistered"
    assert unknown_tool["errors"][0]["code"] == "TOOL_NOT_EXPOSED"
    assert unknown_tool["errors"][0]["details"]["event_id"]
    assert canary not in json.dumps(unknown_tool)

    client.call(
        name="core_echo",
        arguments={f"unknown_{canary}": "synthetic", "message": "safe"},
        request_id=3,
    )
    unknown_argument = client.receive()["result"]["structuredContent"]
    assert unknown_argument["errors"][0]["code"] == "ARGUMENT_INVALID"
    assert unknown_argument["errors"][0]["message"] == "Unknown argument(s)."
    assert unknown_argument["errors"][0]["details"]["event_id"]
    assert canary not in json.dumps(unknown_argument)
    client.close()
    raw_log = (client.home / "logs" / "workbench.jsonl").read_bytes()
    assert canary.encode() not in raw_log
    event_ids = {unknown_tool["errors"][0]["details"]["event_id"], unknown_argument["errors"][0]["details"]["event_id"]}
    records = [json.loads(line) for line in raw_log.splitlines()]
    assert event_ids <= {record["event_id"] for record in records}
    assert b"F04-UNKNOWN-NAME-CANARY" not in b"".join(client.raw_frames)
    save_transport_capture(client, "unknown-tool-and-argument")


@pytest.mark.subprocess
def test_disabled_tool_and_config_snapshot_cannot_expand(connection):
    client = connection(fixture=False)
    config = Config.load(home=client.home)
    config.set_enabled_plugins(["vasp"])
    client.call(name="vasp_plugin_info", arguments={})
    assert error_code(client.receive()) == "TOOL_NOT_EXPOSED"
    client.send({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert [item["name"] for item in client.receive()["result"]["tools"]] == ["core_echo"]


@pytest.mark.subprocess
def test_workspace_snapshot_does_not_expand_after_server_start(connection, tmp_path):
    client = connection(plugins=["vasp"], fixture=False)
    root = tmp_path / "new-root"
    root.mkdir()
    WorkspaceRegistry(Config.load(home=client.home)).add(name="new", path=root, workspace_id="new")
    client.call(name="vasp_scan_workspace", arguments={"workspace_id": "new"})
    assert error_code(client.receive()) == "WORKSPACE_NOT_FOUND"


@pytest.mark.subprocess
def test_existing_workspace_snapshot_survives_live_registry_corruption(connection, tmp_path):
    root = tmp_path / "root"
    root.mkdir()

    def prepare(config):
        WorkspaceRegistry(config).add(name="frozen", path=root, workspace_id="frozen")

    client = connection(plugins=["vasp"], fixture=False, prepare=prepare)
    (client.home / "workspaces.toml").write_text("malformed live registry")
    (client.home / "config.toml").write_text("malformed live configuration")
    client.call(name="vasp_scan_workspace", arguments={"workspace_id": "frozen"})
    result = client.receive()["result"]
    assert result["isError"] is False
    assert result["structuredContent"]["data"]["workspace_id"] == "frozen"


@pytest.mark.subprocess
def test_model_cannot_select_worker_or_unexposed_command(connection):
    client = connection(fixture=False)
    client.call(arguments={"message": "hello", "worker": "STDERR-SECRET-request-body.py"})
    assert error_code(client.receive()) == "ARGUMENT_INVALID"
    client.call(name="knowledge_fetch", arguments={"url": "STDERR-SECRET-request-body"}, request_id=3)
    assert error_code(client.receive()) == "TOOL_NOT_EXPOSED"
    assert b"STDERR-SECRET" not in b"".join(client.raw_frames)


@pytest.mark.subprocess
def test_failed_job_assignment_refuses_work_and_reaps_inert_worker(connection):
    client = connection(startup="assign-deny")
    client.call("fixture:slow")
    assert error_code(client.receive()) == "MCP_WORKER_FAILED"
    pid = int(client.read_marker_text("startup.pid", timeout=5))
    wait_for(lambda: not alive(pid))
    assert not client.marker("worker.pid").exists()


def test_stdio_claim_failure_restores_first_claim(monkeypatch):
    from dft_workbench.interfaces import mcp_transport

    restored = []
    count = 0

    def claim(*args):
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("fixture")
        return io.BytesIO(), lambda: restored.append(True)

    monkeypatch.setattr(mcp_transport, "_claim_fd", claim)

    async def run():
        async def close():
            pass

        with pytest.raises(OSError):
            async with mcp_transport.bounded_stdio(LIMIT, close):
                pass

    asyncio.run(run())
    assert restored == [True]


def test_decode_is_after_byte_limit_and_output_boundary():
    async def run():
        closed = []

        async def close():
            closed.append(True)

        source = BoundedInput(io.BytesIO(b"\xff" * (LIMIT + 1)), LIMIT, close)
        with pytest.raises(InputLimitExceeded, match="byte limit"):
            await anext(source)
        assert closed
        target = io.BytesIO()
        sink = BoundedOutput(target, LIMIT)
        # Use valid JSON padded precisely to the configured wire boundary.
        frame = '{"jsonrpc":"2.0","id":2,"result":{}}'
        frame += " " * (LIMIT - len(frame.encode()) - 1) + "\n"
        await sink.write(frame)
        assert len(target.getvalue()) == LIMIT
        target.seek(0)
        target.truncate()
        await sink.write(frame + " ")
        assert json.loads(target.getvalue())["error"]["message"] == "MCP_MESSAGE_TOO_LARGE"

    anyio.run(run)


@pytest.mark.subprocess
def test_standby_worker_uses_fresh_process_per_call_and_reaps_on_close(tmp_path):
    from dft_workbench.core.runtime import Runtime
    from dft_workbench.interfaces.mcp_process import WorkerExecutor

    home = tmp_path / "home"
    config = Config.load(home=home)
    config.raw["core"]["enabled_plugins"] = []
    config.raw["mcp"] = {"transport": "stdio", "max_message_bytes": 65536, "request_timeout_seconds": CALL_TIMEOUT}
    config.save()
    executor = WorkerExecutor(Runtime(config))

    async def scenario():
        standby_pid_2: int | None = None
        try:
            first = await executor.call("core_echo", {"message": "first"})
            assert first["status"] == "ok" and first["data"]["message"] == "first"
            assert executor._standby_task is not None
            await executor._standby_task
            assert executor._standby_ready is True and executor._standby_process is not None
            standby_pid_1 = executor._standby_process.pid
            assert alive(standby_pid_1)

            second = await executor.call("core_echo", {"message": "second"})
            assert second["status"] == "ok" and second["data"]["message"] == "second"
            wait_for(lambda: not alive(standby_pid_1))
            assert executor._standby_task is not None
            await executor._standby_task
            assert executor._standby_ready is True and executor._standby_process is not None
            standby_pid_2 = executor._standby_process.pid
            assert standby_pid_2 != standby_pid_1
            assert alive(standby_pid_2)
        finally:
            await executor.close()

        if standby_pid_2 is not None:
            wait_for(lambda: not alive(standby_pid_2))

    asyncio.run(scenario())


@pytest.mark.subprocess
def test_standby_worker_fallback_when_idle_standby_exits_early(tmp_path):
    from dft_workbench.core.runtime import Runtime
    from dft_workbench.interfaces.mcp_process import WorkerExecutor

    home = tmp_path / "home"
    config = Config.load(home=home)
    config.raw["core"]["enabled_plugins"] = []
    config.raw["mcp"] = {"transport": "stdio", "max_message_bytes": 65536, "request_timeout_seconds": CALL_TIMEOUT}
    config.save()
    executor = WorkerExecutor(Runtime(config))

    async def scenario():
        try:
            first = await executor.call("core_echo", {"message": "first"})
            assert first["status"] == "ok"
            assert executor._standby_task is not None
            await executor._standby_task
            assert executor._standby_process is not None
            dead_pid = executor._standby_process.pid
            executor._standby_process.kill()
            await executor._standby_process.wait()
            wait_for(lambda: not alive(dead_pid))

            second = await executor.call("core_echo", {"message": "recovered"})
            assert second["status"] == "ok" and second["data"]["message"] == "recovered"
            if executor._standby_task is not None:
                await executor._standby_task
        finally:
            await executor.close()

    asyncio.run(scenario())


@pytest.mark.subprocess
def test_lazy_worker_loads_only_target_plugin(tmp_path):
    from dft_workbench.core.runtime import Runtime
    from dft_workbench.interfaces import mcp_worker
    from dft_workbench.interfaces.mcp_process import WorkerExecutor

    home = tmp_path / "home"
    config = Config.load(home=home)
    config.raw["core"]["enabled_plugins"] = ["vasp", "data_export", "electronic_structure"]
    config.save()
    parent_runtime = Runtime(config)
    init_packet = WorkerExecutor(parent_runtime).snapshot
    tools_by_name = {item["name"]: item for item in init_packet["tools"]}

    echo_runtime = mcp_worker._build_runtime(init_packet, lazy=True)
    assert echo_runtime.plugin_manager.loaded_names() == []
    echo_result = mcp_worker._execute_call(
        echo_runtime, init_packet, "core_echo", {"message": "ping"}, tools_by_name=tools_by_name
    )
    assert echo_result["data"]["message"] == "ping"
    assert echo_runtime.plugin_manager.loaded_names() == []

    vasp_runtime = mcp_worker._build_runtime(init_packet, lazy=True)
    vasp_result = mcp_worker._execute_call(
        vasp_runtime, init_packet, "vasp_plugin_info", {}, tools_by_name=tools_by_name
    )
    assert vasp_result["status"] == "ok"
    assert vasp_runtime.plugin_manager.loaded_names() == ["vasp"]


@pytest.mark.subprocess
def test_lazy_worker_cross_plugin_dependency_enforced_and_loaded_on_demand(connection, tmp_path):
    calc = tmp_path / "calc"
    calc.mkdir()

    def prepare(config):
        WorkspaceRegistry(config).add(name="calc", path=calc, workspace_id="calc")

    args = {"workspace_id": "calc", "dataset": "dos", "format": "csv"}
    disabled = connection(plugins=["vasp", "data_export"], fixture=False, prepare=prepare, limit=65536)
    disabled.call(name="core_echo", arguments={"message": "warm"}, request_id=2)
    assert disabled.receive()["result"]["structuredContent"]["data"]["message"] == "warm"
    disabled.call(name="data_export_export_electronic", arguments=args, request_id=3)
    assert error_code(disabled.receive()) == "PLUGIN_DEPENDENCY_MISSING"

    enabled = connection(
        plugins=["vasp", "data_export", "electronic_structure"], fixture=False, prepare=prepare, limit=65536
    )
    enabled.call(name="core_echo", arguments={"message": "warm"}, request_id=2)
    assert enabled.receive()["result"]["structuredContent"]["data"]["message"] == "warm"
    enabled.call(name="data_export_export_electronic", arguments=args, request_id=3)
    assert error_code(enabled.receive()) == "CALCULATION_INVALID"
