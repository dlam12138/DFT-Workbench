"""Command bus and reviewed tool declarations with strict ownership rules."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from .errors import ErrorCode, WorkbenchError
from .tool_schema import json_schema, normalize_arguments, validate_command_name, validate_declaration

Handler = Callable[[Any, dict[str, Any]], Any]


@dataclass
class CommandSpec:
    name: str
    owner: str
    handler: Handler
    description: str = ""
    read_only: bool = True


@dataclass
class ToolSpec:
    command_name: str
    owner: str
    mcp_name: str
    declaration: dict[str, Any] = field(default_factory=dict)
    _cached_schema: dict[str, Any] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def description(self) -> str:
        return str(self.declaration["description"])

    @property
    def read_only(self) -> bool:
        return bool(self.declaration.get("read_only", True))

    def input_schema(self) -> dict[str, Any]:
        if self._cached_schema is None:
            self._cached_schema = json_schema(self.declaration)
        return self._cached_schema


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, CommandSpec] = {}
        self._tools: dict[str, ToolSpec] = {}
        self._mcp_to_command: dict[str, str] = {}
        self._active_owner = "core"

    @contextmanager
    def owner_scope(self, owner: str) -> Iterator[None]:
        previous = self._active_owner
        self._active_owner = owner
        try:
            yield
        finally:
            self._active_owner = previous

    def _check_active_owner(self, owner: str, *, code: ErrorCode = ErrorCode.COMMAND_OWNERSHIP_VIOLATION) -> None:
        """Core code may register any owner; a running plugin may not impersonate another."""
        if self._active_owner != "core" and owner != self._active_owner:
            raise WorkbenchError(
                code,
                "A plugin may register commands only inside its own namespace.",
            )

    def command(
        self,
        name: str,
        handler: Handler,
        *,
        owner: str | None = None,
        description: str = "",
        read_only: bool = True,
    ) -> None:
        validate_command_name(name)
        command_owner = owner or self._active_owner
        self._check_active_owner(command_owner)
        if not name.startswith(command_owner + "."):
            raise WorkbenchError(
                ErrorCode.COMMAND_OWNERSHIP_VIOLATION,
                "A plugin may register commands only inside its own namespace.",
            )
        if name in self._commands:
            raise WorkbenchError(ErrorCode.COMMAND_DUPLICATE, f"Command '{name}' is already registered.")
        if not callable(handler):
            raise WorkbenchError(ErrorCode.COMMAND_OWNERSHIP_VIOLATION, "Command handler must be callable.")
        self._commands[name] = CommandSpec(
            name=name,
            owner=command_owner,
            handler=handler,
            description=description,
            read_only=read_only,
        )

    def register_tool(self, owner: str, command_name: str, declaration: Any) -> None:
        self._check_active_owner(owner, code=ErrorCode.TOOL_OWNERSHIP_VIOLATION)
        normalized = validate_declaration(command_name, declaration)
        command = self._commands.get(command_name)
        if command is None:
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID,
                "A tool declaration must refer to an already registered command.",
            )
        if command.owner != owner or not command_name.startswith(owner + "."):
            raise WorkbenchError(
                ErrorCode.TOOL_OWNERSHIP_VIOLATION,
                "A plugin may expose only commands it owns.",
            )
        if command_name in self._tools:
            raise WorkbenchError(ErrorCode.TOOL_DUPLICATE, "Command already has a tool declaration.")
        mcp_name = command_name.replace(".", "_")
        if mcp_name in self._mcp_to_command:
            raise WorkbenchError(ErrorCode.TOOL_NAME_CONFLICT, "MCP tool name collision.")
        tool = ToolSpec(
            command_name=command_name,
            owner=owner,
            mcp_name=mcp_name,
            declaration=normalized,
        )
        self._tools[command_name] = tool
        self._mcp_to_command[mcp_name] = command_name

    def remove_owner(self, owner: str) -> None:
        for name in [name for name, command in self._commands.items() if command.owner == owner]:
            del self._commands[name]
        for name in [name for name, tool in self._tools.items() if tool.owner == owner]:
            tool = self._tools.pop(name)
            self._mcp_to_command.pop(tool.mcp_name, None)

    def has_command(self, name: str) -> bool:
        return name in self._commands

    def get_command(self, name: str) -> CommandSpec:
        command = self._commands.get(name)
        if command is None:
            raise WorkbenchError(ErrorCode.COMMAND_UNKNOWN, "Unknown command.")
        return command

    def get_tool_for_command(self, command_name: str) -> ToolSpec | None:
        return self._tools.get(command_name)

    def get_tool_for_mcp(self, mcp_name: str) -> ToolSpec:
        command_name = self._mcp_to_command.get(mcp_name)
        if command_name is None:
            raise WorkbenchError(ErrorCode.TOOL_NOT_EXPOSED, "Tool is not exposed by the current configuration.")
        return self._tools[command_name]

    def commands(self) -> list[CommandSpec]:
        return sorted(self._commands.values(), key=lambda item: item.name)

    def tools(self) -> list[ToolSpec]:
        return sorted(self._tools.values(), key=lambda item: item.command_name)

    def validate_arguments(self, command_name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        tool = self.get_tool_for_command(command_name)
        if tool is None:
            return dict(arguments or {})
        return normalize_arguments(tool.declaration, arguments)
