"""Subprocess-only fault injection, loaded by temporary test sitecustomize.

Production code has no delay tool, worker path parameter, or fixture switch.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _publish_pid(path: Path, pid: int) -> None:
    # Readers use the existence of the marker as a readiness signal.
    pending = path.with_suffix(".tmp")
    pending.write_text(str(pid))
    pending.rename(path)


def install() -> None:
    import anyio

    from dft_workbench.core.models import ResultEnvelope, Status
    from dft_workbench.core.runtime import Runtime
    from dft_workbench.interfaces.mcp_process import WorkerExecutor

    original = Runtime.call_mcp_tool

    def call(self, name, arguments):
        mode = (arguments or {}).get("message")
        directory = Path(os.environ["DFTW_TEST_FAULT_DIR"])
        if mode in {"fixture:slow", "fixture:finish"}:
            _publish_pid(directory / "worker.pid", os.getpid())
            # A Windows venv can launch a redirector. Have the interpreter
            # that could actually write the late marker report its own PID.
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-S",
                    "-c",
                    "import os,pathlib,time,sys; print(os.getpid(), flush=True); "
                    "time.sleep(20); pathlib.Path(sys.argv[1]).write_text('late')",
                    str(directory / "descendant-late"),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}),
            )
            with child.stdout:
                descendant_pid = int(child.stdout.readline())
            if child.pid != descendant_pid:
                _publish_pid(directory / "launcher.pid", child.pid)
            _publish_pid(directory / "descendant.pid", descendant_pid)
            if mode == "fixture:slow":
                print("STDERR-SECRET-request-body", file=sys.stderr, flush=True)
                time.sleep(20)
                (directory / "worker-late").write_text("late")
            return ResultEnvelope.success("core.echo", {"message": "finished"})
        if mode == "fixture:duplicate":
            return ResultEnvelope.success("core.echo", {"message": "雪" * 650})
        if mode == "fixture:huge":
            return ResultEnvelope.success("core.echo", {"message": "雪" * 10_000})
        if mode == "fixture:partial":
            return ResultEnvelope(
                command="core.echo", status=Status.PARTIAL, data={"value": None}, warnings=["fixture"]
            )
        if mode == "fixture:fail":
            print("STDERR-SECRET-request-body", file=sys.stderr, flush=True)
            raise RuntimeError("STDERR-SECRET-request-body")
        return original(self, name, arguments)

    Runtime.call_mcp_tool = call
    original_execute = WorkerExecutor.call

    original_cleanup = WorkerExecutor._cleanup

    async def cleanup(self):
        timing = getattr(self, "_fixture_timing", None)
        if timing is not None and self.call_scope is not None:
            # Record the instant the deadline hands over to shielded cleanup.
            # No fixture I/O is on the timed execution path.
            timing.setdefault("cleanup", anyio.current_time())
            timing.setdefault("deadline", self.call_scope.deadline)
        await original_cleanup(self)

    WorkerExecutor._cleanup = cleanup

    async def execute(self, name, arguments):
        watched = arguments.get("message") == "fixture:slow" and not self.active
        if watched:
            self._fixture_timing = {"entered": anyio.current_time()}
        try:
            return await original_execute(self, name, arguments)
        finally:
            # The OS can report every PID dead while the executor is still
            # draining pipes. Signal readiness only after it releases the call.
            if watched and not self.active:
                timing, self._fixture_timing = self._fixture_timing, None
                timing["released"] = anyio.current_time()
                directory = Path(os.environ["DFTW_TEST_FAULT_DIR"])
                (directory / "call-timing.json").write_text(json.dumps(timing), encoding="ascii")
                (directory / "call-released").touch()

    WorkerExecutor.call = execute
    original_start = WorkerExecutor._start

    async def start(self):
        await original_start(self)
        mode = os.environ.get("DFTW_TEST_STARTUP")
        if mode:
            _publish_pid(Path(os.environ["DFTW_TEST_FAULT_DIR"]) / "startup.pid", self.process.pid)
        if mode == "delay":
            await anyio.sleep(20)
        if mode == "deny":
            raise OSError("STDERR-SECRET-request-body")

    WorkerExecutor._start = start
    if os.environ.get("DFTW_TEST_STARTUP") == "assign-deny":
        if sys.platform == "win32":
            from dft_workbench.interfaces.mcp_process import WindowsJob

            def assign(self, pid):
                _publish_pid(Path(os.environ["DFTW_TEST_FAULT_DIR"]) / "startup.pid", pid)
                raise OSError("STDERR-SECRET-request-body")

            WindowsJob.assign = assign
        else:
            from dft_workbench.interfaces.mcp_process import PosixProcessGroup

            async def assign_async(self, pid):
                _publish_pid(Path(os.environ["DFTW_TEST_FAULT_DIR"]) / "startup.pid", pid)
                raise OSError("STDERR-SECRET-request-body")

            PosixProcessGroup.assign_async = assign_async
    # Inject a malformed oversized worker frame at the worker's private writer,
    # without exposing a test-only code path in the production entrypoint.
    if os.environ.get("DFTW_TEST_SPAM"):
        original_fdopen = os.fdopen

        def fdopen(fd, *args, **kwargs):
            marker = Path(os.environ["DFTW_TEST_FAULT_DIR"]) / "worker.pid"
            if args and args[0] == "wb" and marker.exists() and marker.read_text() == str(os.getpid()):
                os.write(fd, b"X" * 100_000)
                time.sleep(20)
            return original_fdopen(fd, *args, **kwargs)

        os.fdopen = fdopen
