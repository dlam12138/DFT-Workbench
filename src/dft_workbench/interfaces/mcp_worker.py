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


def execute(packet: dict[str, Any]) -> dict[str, Any]:
    from ..core import runtime as runtime_module
    from ..core.config import Config
    from ..core.workspace import Workspace, WorkspaceRegistry

    config = Config(
        home=Path(packet["home"]),
        config_path=Path(packet["config_path"]),
        source=None,
        raw=packet["config"],
    )

    class SnapshotRegistry(WorkspaceRegistry):
        def load(self) -> None:
            # Runtime handlers still use the normal WorkspaceRegistry API, but
            # a concurrent workspaces.toml edit cannot expand this connection.
            self._workspaces = {
                item["workspace_id"]: Workspace(
                    workspace_id=item["workspace_id"],
                    name=item["name"],
                    root=Path(item["root"]),
                    created_at=item["created_at"],
                )
                for item in packet["workspaces"]
            }

    # This isolated one-call process must not first load the mutable on-disk
    # registry, including during built-in plugin initialization.
    runtime_module.WorkspaceRegistry = SnapshotRegistry
    runtime = runtime_module.Runtime(config)
    if runtime.list_tools() != packet["tools"]:
        raise ValueError("Worker registry differs from the parent snapshot.")
    return runtime.call_mcp_tool(packet["name"], packet["arguments"]).to_jsonable()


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
    from mcp.os.win32.utilities import rebind_std_handle_to_fd

    rebind_std_handle_to_fd(1)
    try:
        payload = execute(packet)
        frame = (json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(frame) > limit:
            frame = b'{"worker_error":"MCP_MESSAGE_TOO_LARGE"}\n'
    except Exception:
        frame = b'{"worker_error":"MCP_WORKER_FAILED"}\n'
    with os.fdopen(wire, "wb") as result:
        result.write(frame)


if __name__ == "__main__":
    main()
