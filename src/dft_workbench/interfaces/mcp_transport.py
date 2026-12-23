"""Byte-bounded adapters around the official SDK's stdio transport.

The limit counts the complete UTF-8 JSON line, including its newline. No
request bytes are decoded, parsed, or included in diagnostics before the cap.
"""

from __future__ import annotations

import json
import sys
from contextlib import asynccontextmanager
from typing import Any

import anyio
from mcp.server.stdio import _claim_fd, _open_stdin_diversion, _open_stdout_diversion, stdio_server


class InputLimitExceeded(Exception):
    """Close this connection without reflecting any of its input."""


MAX_JSON_DEPTH = 128


def _exceeds_json_depth(text: str, max_depth: int = MAX_JSON_DEPTH) -> bool:
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > max_depth:
                return True
        elif ch in "}]":
            if depth > 0:
                depth -= 1
    return False


class BoundedInput:
    def __init__(self, stream: Any, limit: int, on_close: Any) -> None:
        self.stream, self.limit, self.on_close = stream, limit, on_close

    def __aiter__(self) -> BoundedInput:
        return self

    async def __anext__(self) -> str:
        # readline(size) also returns at size with no newline: it never buffers
        # an unbounded hostile line. Abandon a blocked read when disconnected.
        line = await anyio.to_thread.run_sync(self.stream.readline, self.limit + 1, abandon_on_cancel=True)
        if len(line) > self.limit:
            await self.on_close()
            raise InputLimitExceeded("MCP input exceeds the configured byte limit.")
        if not line:
            await self.on_close()
            raise StopAsyncIteration
        try:
            text = line.decode("utf-8", errors="strict")
        except UnicodeError:
            await self.on_close()
            raise InputLimitExceeded("MCP input is not valid UTF-8.") from None
        if _exceeds_json_depth(text):
            await self.on_close()
            raise InputLimitExceeded("MCP input exceeds the maximum JSON nesting depth.")
        try:
            json.loads(text)
        except (ValueError, RecursionError):
            await self.on_close()
            raise InputLimitExceeded("MCP input is not valid JSON.") from None
        return text


class BoundedOutput:
    def __init__(self, stream: Any, limit: int) -> None:
        self.stream, self.limit = stream, limit

    async def write(self, text: str) -> None:
        frame = text.encode("utf-8")
        if len(frame) > self.limit:
            # Inspect the already serialized *entire* SDK frame, so content
            # plus structuredContent and all escaping/metadata are counted.
            original = json.loads(text)
            request_id = original.get("id")
            replacement = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32001, "message": "MCP_MESSAGE_TOO_LARGE"},
            }
            frame = (json.dumps(replacement, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if len(frame) > self.limit:
                # A huge string request ID cannot be safely reflected in cap.
                raise InputLimitExceeded("MCP response identifier exceeds the byte limit.")
        await anyio.to_thread.run_sync(self.stream.write, frame, abandon_on_cancel=True)

    async def flush(self) -> None:
        await anyio.to_thread.run_sync(self.stream.flush, abandon_on_cancel=True)


@asynccontextmanager
async def bounded_stdio(limit: int, on_close: Any):
    # Reuse SDK ownership/diversion, so accidental handler output cannot enter
    # the protocol. These private APIs are checked against the installed SDK.
    source, restore_in = _claim_fd(0, sys.stdin, "rb", _open_stdin_diversion)
    restore_out = None
    try:
        sink, restore_out = _claim_fd(1, sys.stdout, "wb", _open_stdout_diversion)
        async with stdio_server(BoundedInput(source, limit, on_close), BoundedOutput(sink, limit)) as streams:
            yield streams
    finally:
        try:
            with anyio.CancelScope(shield=True):
                await on_close()
        finally:
            if restore_out:
                restore_out()
            if restore_in:
                restore_in()
