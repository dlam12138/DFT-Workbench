"""Official MCP SDK stdio adapter."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from mcp import types
from mcp.server import Server

from ..core.runtime import WORKBENCH_VERSION, Runtime
from .mcp_process import WorkerExecutor
from .mcp_transport import InputLimitExceeded, bounded_stdio


def _only_expected_input_rejections(error: BaseException) -> bool:
    if isinstance(error, InputLimitExceeded):
        return True
    if isinstance(error, BaseExceptionGroup):
        return bool(error.exceptions) and all(_only_expected_input_rejections(item) for item in error.exceptions)
    return False


def _tool_types(runtime: Runtime) -> list[types.Tool]:
    tools: list[types.Tool] = []
    for item in runtime.list_tools():
        annotations = item.get("annotations", {})
        tools.append(
            types.Tool(
                name=item["name"],
                title=item.get("title"),
                description=item["description"],
                inputSchema=item["inputSchema"],
                annotations=types.ToolAnnotations(
                    readOnlyHint=annotations.get("readOnlyHint"),
                    destructiveHint=False,
                    idempotentHint=False,
                    openWorldHint=False,
                ),
            )
        )
    return tools


async def run(runtime: Runtime) -> None:
    executor = WorkerExecutor(runtime)

    async def on_list_tools(_context: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=_tool_types(runtime))

    async def on_call_tool(_context: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        payload = await executor.call(params.name, params.arguments or {})
        text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            structuredContent=payload,
            isError=payload["status"] in {"invalid", "error"},
        )

    server = Server(
        "dft-workbench",
        version=WORKBENCH_VERSION,
        instructions=(
            "DFT Workbench exposes reviewed, schema-validated tools only. "
            "P0 provides VASP basic readers and CSV/JSON export with manifests; "
            "when enabled, sumo_plot provides bands/DOS from VASP XML without Origin. "
            "Call tools/list to discover the currently enabled command set, including any native VASP electronic readers. "
            "Use only listed tools and read scientific warnings separately from output verification."
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )
    try:
        async with bounded_stdio(runtime.config.mcp.max_message_bytes, executor.close) as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())
    except BaseExceptionGroup as exc:
        if not _only_expected_input_rejections(exc):
            raise
    except InputLimitExceeded:
        # BoundedInput rejects hostile frames with a fixed reason and closes the
        # connection; do not let the SDK's task group print an exception group.
        return


def serve(runtime: Runtime) -> None:
    asyncio.run(run(runtime))
