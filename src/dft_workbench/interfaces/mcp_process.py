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
from ..core.process import PosixProcessGroup, ProcessContainment, WindowsJob, create_process_containment
from ..core.runtime import Runtime

__all__ = ["PosixProcessGroup", "WindowsJob", "WorkerExecutor", "failure"]


def failure(code: ErrorCode | str, message: str) -> dict[str, Any]:
    return ResultEnvelope.failure("mcp.call", status=Status.ERROR, code=code, message=message).to_jsonable()


async def _reap_worker(
    process: asyncio.subprocess.Process | None,
    job: ProcessContainment | None,
) -> None:
    try:
        if job:
            # Closing the containment handle/group is also a cleanup primitive if
            # explicit termination fails. Continue to reap the direct worker.
            try:
                job.terminate()
            except OSError:
                await job.close_async()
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
        if job and job.active:
            with anyio.fail_after(5):
                while job.active_count():
                    job.terminate()
                    await anyio.sleep(0.01)
    finally:
        if job:
            await job.close_async()


class WorkerExecutor:
    """One active call, no waiting queue; fixed code plus a frozen parent policy."""

    def __init__(self, runtime: Runtime) -> None:
        config = runtime.config
        self.snapshot = {
            "kind": "init",
            "home": str(config.home),
            "config_path": str(config.config_path),
            "config": copy.deepcopy(config.raw),
            "tools": copy.deepcopy(runtime.list_tools()),
            "tool_owners": {tool.mcp_name: tool.owner for tool in runtime.registry.tools()},
            "loaded_plugins": runtime.plugin_manager.loaded_names(),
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
        self._init_frame = (json.dumps(self.snapshot, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
            "utf-8"
        )
        self.limit = config.mcp.max_message_bytes
        self.timeout = config.mcp.request_timeout_seconds
        self.active = False
        self.closed = False
        self.process: asyncio.subprocess.Process | None = None
        self.job: ProcessContainment | None = None
        self.lifecycle = anyio.Lock()
        self.response_task: asyncio.Task[bytes] | None = None
        self.call_scope: anyio.CancelScope | None = None
        self._standby_process: asyncio.subprocess.Process | None = None
        self._standby_job: ProcessContainment | None = None
        self._standby_ready = False
        self._standby_task: asyncio.Task[None] | None = None
        self._standby_lock = anyio.Lock()

    async def _start(self) -> None:
        # Process containment is prepared before/at spawn so a failed
        # assignment only leaves an inert process that cleanup kills directly.
        job = create_process_containment()
        self.job = job
        # Only OS process creation/Windows-job registration is non-cancellable.
        # POSIX guardian readiness waits remain cancellable outside this shield.
        with anyio.CancelScope(shield=True):
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-B",
                "-m",
                "dft_workbench.interfaces.mcp_worker",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                limit=self.limit + 1,
                **job.spawn_kwargs(),
            )
            self.process = proc
            if isinstance(job, WindowsJob):
                job.assign(proc.pid)
        if not isinstance(job, WindowsJob):
            await job.assign_async(proc.pid)

    def _schedule_standby(self) -> None:
        if self.closed:
            return
        if self._standby_task is not None and not self._standby_task.done():
            return
        if self._standby_process is not None:
            return
        self._standby_task = asyncio.create_task(self._warm_standby())

    async def _warm_standby(self) -> None:
        proc: asyncio.subprocess.Process | None = None
        job: ProcessContainment | None = None
        try:
            async with self._standby_lock:
                if self.closed or self._standby_process is not None:
                    return
                job = create_process_containment()
                with anyio.CancelScope(shield=True):
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-B",
                        "-m",
                        "dft_workbench.interfaces.mcp_worker",
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        limit=self.limit + 1,
                        **job.spawn_kwargs(),
                    )
                    if isinstance(job, WindowsJob):
                        job.assign(proc.pid)
                if not isinstance(job, WindowsJob):
                    await job.assign_async(proc.pid)
                self._standby_process = proc
                self._standby_job = job
                self._standby_ready = False
            assert proc.stdin and proc.stdout
            proc.stdin.write(self._init_frame)
            await proc.stdin.drain()
            ready_line = await proc.stdout.readline()
            if not ready_line or len(ready_line) > self.limit or json.loads(ready_line) != {"ready": True}:
                raise ValueError("Invalid standby readiness frame.")
            async with self._standby_lock:
                if self.closed or self._standby_process is not proc or proc.returncode is not None:
                    if self._standby_process is proc:
                        self._standby_process = None
                        self._standby_job = None
                        self._standby_ready = False
                    with anyio.CancelScope(shield=True):
                        await _reap_worker(proc, job)
                    return
                self._standby_ready = True
        except asyncio.CancelledError:
            with anyio.CancelScope(shield=True):
                async with self._standby_lock:
                    if self._standby_process is proc:
                        self._standby_process = None
                        self._standby_job = None
                        self._standby_ready = False
                    await _reap_worker(proc, job)
            raise
        except Exception:
            with anyio.CancelScope(shield=True):
                async with self._standby_lock:
                    if self._standby_process is proc:
                        self._standby_process = None
                        self._standby_job = None
                        self._standby_ready = False
                    await _reap_worker(proc, job)

    async def _claim_standby(self) -> tuple[asyncio.subprocess.Process, ProcessContainment] | None:
        task = self._standby_task
        if task is not None and not task.done():
            try:
                await task
            except BaseException:
                if not task.done():
                    task.cancel()
                with anyio.CancelScope(shield=True):
                    with suppress(asyncio.CancelledError, Exception):
                        await task
                raise
        async with self._standby_lock:
            proc, job, ready = self._standby_process, self._standby_job, self._standby_ready
            self._standby_process = None
            self._standby_job = None
            self._standby_ready = False
            self._standby_task = None
        if proc is None or job is None:
            return None
        if ready and proc.returncode is None:
            return proc, job
        with anyio.CancelScope(shield=True):
            await _reap_worker(proc, job)
        return None

    async def _close_standby(self) -> None:
        with anyio.CancelScope(shield=True):
            task = self._standby_task
            self._standby_task = None
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
            async with self._standby_lock:
                proc, job = self._standby_process, self._standby_job
                self._standby_process = None
                self._standby_job = None
                self._standby_ready = False
            await _reap_worker(proc, job)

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
        await _reap_worker(process, job)

    async def close(self) -> None:
        self.closed = True
        if self.call_scope:
            self.call_scope.cancel()
        await self._cleanup()
        await self._close_standby()

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.active:
            return failure(ErrorCode.MCP_BUSY, "Another MCP tool call is active; no request was queued.")
        if self.closed:
            return failure(ErrorCode.MCP_WORKER_FAILED, "The MCP connection has closed.")
        self.active = True
        healthy_completion = False
        try:
            with anyio.fail_after(self.timeout) as scope:
                self.call_scope = scope
                claimed = await self._claim_standby()
                if claimed is not None:
                    proc, job = claimed
                    try:
                        with anyio.CancelScope(shield=True):
                            async with self.lifecycle:
                                if self.closed:
                                    await _reap_worker(proc, job)
                                    raise OSError("Connection closed.")
                                self.process = proc
                                self.job = job
                    except BaseException:
                        with anyio.CancelScope(shield=True):
                            await _reap_worker(proc, job)
                        raise
                    if self.closed:
                        raise OSError("Connection closed.")
                    # Deliver pending cancellation/deadline before sending work.
                    await anyio.lowlevel.checkpoint()
                    process = self.process
                    assert process and process.stdin and process.stdout
                else:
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
                    process.stdin.write(self._init_frame)
                    await process.stdin.drain()
                    ready_task = self.response_task = asyncio.create_task(process.stdout.readline())
                    ready_line = await ready_task
                    self.response_task = None
                    if (
                        not ready_line
                        or len(ready_line) > self.limit
                        or json.loads(ready_line) != {"ready": True}
                    ):
                        raise ValueError("Invalid worker readiness frame.")
                    await anyio.lowlevel.checkpoint()

                call_frame = (
                    json.dumps(
                        {"kind": "call", "name": name, "arguments": arguments},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                ).encode("utf-8")
                response_task = self.response_task = asyncio.create_task(process.stdout.readline())
                process.stdin.write(call_frame)
                await process.stdin.drain()
                process.stdin.close()
                line = await response_task
                self.response_task = None
                if not line or len(line) > self.limit:
                    raise ValueError("Invalid worker frame.")
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise ValueError("Invalid worker result.")
                if payload.get("worker_error") == "MCP_MESSAGE_TOO_LARGE":
                    healthy_completion = True
                    return failure(ErrorCode.MCP_MESSAGE_TOO_LARGE, "MCP result exceeds the configured byte limit.")
                # Validate the result shape before returning any worker data.
                validated = ResultEnvelope.model_validate(payload).to_jsonable()
                healthy_completion = True
                return validated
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
            if healthy_completion and not self.closed:
                self._schedule_standby()
