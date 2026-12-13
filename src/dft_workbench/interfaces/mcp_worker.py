"""Fixed one-request MCP worker; input is data, never an executable path.

No work is performed until the parent has installed process containment and
sent a configuration/registry snapshot. There is no model-selected worker.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def _build_runtime(packet: dict[str, Any], *, lazy: bool) -> Any:
    from ..core import runtime as runtime_module
    from ..core.config import Config
    from ..core.workspace import Workspace, WorkspaceRegistry

    config = Config(
        home=Path(packet["home"]),
        config_path=Path(packet["config_path"]),
        source=None,
        raw=packet["config"],
    )
    snapshot = tuple(
        Workspace(
            workspace_id=item["workspace_id"],
            name=item["name"],
            root=Path(item["root"]),
            created_at=item["created_at"],
        )
        for item in packet["workspaces"]
    )
    # This isolated one-call process uses the parent's frozen workspace snapshot
    # and never loads the mutable on-disk registry.
    allowed = frozenset(packet.get("loaded_plugins", ())) if lazy else None
    return runtime_module.Runtime(
        config,
        workspace_registry=WorkspaceRegistry(config, snapshot=snapshot),
        lazy_plugins=lazy,
        allowed_plugins=allowed,
    )


def _execute_call(
    runtime: Any,
    init_packet: dict[str, Any],
    mcp_name: str,
    arguments: dict[str, Any] | None,
    *,
    tools_by_name: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    declared = tools_by_name.get(mcp_name)
    if declared is not None:
        tool_owners = init_packet.get("tool_owners")
        owner = tool_owners.get(mcp_name) if isinstance(tool_owners, dict) else None
        if not isinstance(owner, str):
            raise ValueError("Worker snapshot is missing target tool owner.")
        if owner != "core" and not runtime.ensure_plugin_loaded(owner):
            raise ValueError("Worker failed to load target plugin.")
        tool_spec = runtime.registry.get_tool_for_mcp(mcp_name)
        if runtime._tool_payload(tool_spec) != declared:
            raise ValueError("Worker registry differs from the parent snapshot.")
    return runtime.call_mcp_tool(mcp_name, arguments).to_jsonable()


def execute(packet: dict[str, Any]) -> dict[str, Any]:
    runtime = _build_runtime(packet, lazy=False)
    if runtime.list_tools() != packet["tools"]:
        raise ValueError("Worker registry differs from the parent snapshot.")
    return runtime.call_mcp_tool(packet["name"], packet["arguments"]).to_jsonable()


def _rebind_stdout_handle() -> None:
    """Point Win32 STD_OUTPUT_HANDLE at fd 1 without importing the full MCP SDK."""
    if sys.platform != "win32":
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    kernel32.SetStdHandle.restype = wintypes.BOOL
    if not kernel32.SetStdHandle(wintypes.DWORD(-11), wintypes.HANDLE(msvcrt.get_osfhandle(1))):
        raise OSError("SetStdHandle failed for fd 1")


def _serialize_result(payload: dict[str, Any], limit: int) -> bytes:
    frame = (json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(frame) > limit:
        return b'{"worker_error":"MCP_MESSAGE_TOO_LARGE"}\n'
    return frame


def main() -> None:
    # The initial packet is trusted parent data. EOF before assignment exits
    # without initializing Runtime or starting any descendant process.
    line = sys.stdin.buffer.readline(64 * 1024 * 1024 + 1)
    if not line or len(line) > 64 * 1024 * 1024:
        return
    packet = json.loads(line)
    limit = packet["config"]["mcp"]["max_message_bytes"]
    # Keep a private response descriptor; stray Python/native/child stdout is
    # discarded and can never become either a worker frame or an MCP frame.
    wire = os.dup(1)
    os.dup2(2, 1)
    _rebind_stdout_handle()

    if packet.get("kind") != "init":
        try:
            payload = execute(packet)
            frame = _serialize_result(payload, limit)
        except Exception:
            frame = b'{"worker_error":"MCP_WORKER_FAILED"}\n'
        with os.fdopen(wire, "wb") as result:
            result.write(frame)
        return

    try:
        runtime = _build_runtime(packet, lazy=True)
        tools_by_name = {item["name"]: item for item in packet["tools"]}
    except Exception:
        with os.fdopen(wire, "wb") as result:
            result.write(b'{"worker_error":"MCP_WORKER_FAILED"}\n')
        return

    # Acknowledge init on the raw fd before reading the call frame so result
    # writing via os.fdopen(wire, "wb") happens only once, after execution.
    os.write(wire, b'{"ready":true}\n')
    call_line = sys.stdin.buffer.readline(64 * 1024 * 1024 + 1)
    if not call_line:
        os.close(wire)
        return
    if len(call_line) > 64 * 1024 * 1024:
        with os.fdopen(wire, "wb") as result:
            result.write(b'{"worker_error":"MCP_WORKER_FAILED"}\n')
        return

    try:
        call_packet = json.loads(call_line)
        if not isinstance(call_packet, dict) or call_packet.get("kind") != "call":
            raise ValueError("Invalid worker call frame.")
        payload = _execute_call(
            runtime,
            packet,
            call_packet["name"],
            call_packet.get("arguments"),
            tools_by_name=tools_by_name,
        )
        frame = _serialize_result(payload, limit)
    except Exception:
        frame = b'{"worker_error":"MCP_WORKER_FAILED"}\n'
    with os.fdopen(wire, "wb") as result:
        result.write(frame)


if __name__ == "__main__":
    main()
