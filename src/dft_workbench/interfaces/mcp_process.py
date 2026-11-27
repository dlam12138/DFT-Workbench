"""Contained, deadline-limited processes for the MCP adapter only."""

from __future__ import annotations

import asyncio
import copy
import json
import subprocess
import sys
from contextlib import suppress
from typing import Any

import anyio

from ..core.errors import ErrorCode
from ..core.models import ResultEnvelope, Status
from ..core.process import WindowsJob
from ..core.runtime import Runtime

__all__ = ["WindowsJob", "WorkerExecutor", "failure"]


def failure(code: ErrorCode | str, message: str) -> dict[str, Any]:
    return ResultEnvelope.failure("mcp.call", status=Status.ERROR, code=code, message=message).to_jsonable()


class WorkerExecutor:
    """One active call, no waiting queue; fixed code plus a frozen parent policy."""

    def __init__(self, runtime: Runtime) -> None:
        config = runtime.config
        self.snapshot = {
            "home": str(config.home),
            "config_path": str(config.config_path),
            "config": copy.deepcopy(config.raw),
            "tools": copy.deepcopy(runtime.list_tools()),
            "workspaces": [
                {
                    "workspace_id": item.workspace_id,
                    "name": item.name,
                    "root": str(item.root),
                    "created_at": item.created_at,
                }
                for item in runtime.workspaces._workspaces.values()
            ],
        }
        self.limit = config.mcp.max_message_bytes
        self.timeout = config.mcp.request_timeout_seconds
        self.active = False
        self.closed = False
        self.process: asyncio.subprocess.Process | None = None
        self.job: WindowsJob | None = None
        self.lifecycle = anyio.Lock()
        self.response_task: asyncio.Task[bytes] | None = None
        self.call_scope: anyio.CancelScope | None = None

    async def _start(self) -> None:
        # The Windows job is created before the worker, so a failed assignment
        # can only leave an inert process that cleanup kills directly.
        self.job = WindowsJob()
        # Only OS process creation/registration is non-cancellable. No worker
        # initialization wait is inside this shield.
        with anyio.CancelScope(shield=True):
            self.process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "dft_workbench.interfaces.mcp_worker",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                limit=self.limit + 1,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.job.assign(self.process.pid)

    async def _cleanup(self) -> None:
        # Cancellation is deferred until every owned process has been reaped.
        with anyio.CancelScope(shield=True):
            async with self.lifecycle:
                await self._cleanup_locked()

    async def _cleanup_locked(self) -> None:
        process, job = self.process, self.job
        response_task = self.response_task
        self.response_task = None
        self.process = self.job = None
        if response_task:
            response_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await response_task
        try:
            if job:
                # Closing the job is also a kill primitive if explicit
                # termination fails. Continue to reap the direct worker.
                try:
                    job.terminate()
                except OSError:
                    job.close()
            if process:
                if process.returncode is None:
                    # Also handles assignment failure before any work was sent.
                    try:
                        process.kill()
                    except ProcessLookupError:
                        pass
                if process.stdin:
                    process.stdin.close()
                # Process.wait() can block after the OS process is dead when
                # oversized stdout paused its reader. Drain bounded chunks.
                if process.stdout:
                    while await process.stdout.read(65_536):
                        pass
                await process.wait()
            if job and job.handle:
                with anyio.fail_after(5):
                    while job.active_count():
                        await anyio.sleep(0.01)
        finally:
            if job:
                job.close()

    async def close(self) -> None:
        self.closed = True
        if self.call_scope:
            self.call_scope.cancel()
        await self._cleanup()

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.active:
            return failure(ErrorCode.MCP_BUSY, "Another MCP tool call is active; no request was queued.")
        if self.closed:
            return failure(ErrorCode.MCP_WORKER_FAILED, "The MCP connection has closed.")
        self.active = True
        try:
            with anyio.fail_after(self.timeout) as scope:
                self.call_scope = scope
                async with self.lifecycle:
                    if self.closed:
                        raise OSError("Connection closed.")
                    await self._start()
                if self.closed:
                    raise OSError("Connection closed.")
                # Deliver pending cancellation/deadline before sending work.
                await anyio.lowlevel.checkpoint()
                process = self.process
                assert process and process.stdin and process.stdout
                response_task = self.response_task = asyncio.create_task(process.stdout.readline())
                packet = dict(self.snapshot, name=name, arguments=arguments)
                process.stdin.write((json.dumps(packet, ensure_ascii=False) + "\n").encode("utf-8"))
                await process.stdin.drain()
                process.stdin.close()
                line = await response_task
                if not line or len(line) > self.limit:
                    raise ValueError("Invalid worker frame.")
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise ValueError("Invalid worker result.")
                if payload.get("worker_error") == "MCP_MESSAGE_TOO_LARGE":
                    return failure(ErrorCode.MCP_MESSAGE_TOO_LARGE, "MCP result exceeds the configured byte limit.")
                # Validate the result shape before returning any worker data.
                return ResultEnvelope.model_validate(payload).to_jsonable()
            return failure(ErrorCode.MCP_WORKER_FAILED, "The MCP connection has closed.")
        except TimeoutError:
            return failure(
                ErrorCode.MCP_TIMEOUT, "MCP tool deadline exceeded; work was terminated. Do not retry automatically."
            )
        except Exception:
            return failure(
                ErrorCode.MCP_WORKER_FAILED, "MCP worker failed; work was terminated. Do not retry automatically."
            )
        finally:
            await self._cleanup()
            self.call_scope = None
            self.active = False
