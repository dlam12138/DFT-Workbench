"""Subprocess-only fault injection, loaded by temporary test sitecustomize.

Production code has no delay tool, worker path parameter, or fixture switch.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path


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
            (directory / "worker.pid").write_text(str(os.getpid()))
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-S",
                    "-c",
                    "import pathlib,time,sys; time.sleep(3); pathlib.Path(sys.argv[1]).write_text('late')",
                    str(directory / "descendant-late"),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            (directory / "descendant.pid").write_text(str(child.pid))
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
    original_start = WorkerExecutor._start

    async def start(self):
        await original_start(self)
        mode = os.environ.get("DFTW_TEST_STARTUP")
        if mode:
            (Path(os.environ["DFTW_TEST_FAULT_DIR"]) / "startup.pid").write_text(str(self.process.pid))
        if mode == "delay":
            await anyio.sleep(20)
        if mode == "deny":
            raise OSError("STDERR-SECRET-request-body")

    WorkerExecutor._start = start
    if os.environ.get("DFTW_TEST_STARTUP") == "assign-deny":
        from dft_workbench.interfaces.mcp_process import WindowsJob

        def assign(self, pid):
            (Path(os.environ["DFTW_TEST_FAULT_DIR"]) / "startup.pid").write_text(str(pid))
            raise OSError("STDERR-SECRET-request-body")

        WindowsJob.assign = assign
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
