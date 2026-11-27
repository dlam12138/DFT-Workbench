from __future__ import annotations

import pytest

from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.registry import CommandRegistry
from dft_workbench.core.tool_schema import json_schema, normalize_arguments, validate_declaration


def declaration() -> dict:
    return {
        "description": "A test tool.",
        "parameters": {
            "mode": {
                "type": "string",
                "enum": ["fast", "careful"],
                "default": "fast",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
            "note": {"type": "string", "nullable": True, "max_length": 20},
            "tags": {"type": "array", "items": {"type": "string", "max_length": 10}, "max_items": 3},
        },
        "required": ["limit"],
    }


def test_declaration_and_default_fill() -> None:
    spec = validate_declaration("x.test", declaration())
    args = normalize_arguments(spec, {"limit": 3})
    assert args == {"limit": 3, "mode": "fast"}


def test_json_schema_shape() -> None:
    schema = json_schema(validate_declaration("x.test", declaration()))
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["limit"]
    assert schema["properties"]["mode"]["enum"] == ["fast", "careful"]
    assert schema["properties"]["note"]["anyOf"][1] == {"type": "null"}


@pytest.mark.parametrize(
    "args",
    [
        {"limit": 0},
        {"limit": True},
        {"limit": 1, "unknown": 4},
        {"limit": 1, "mode": "invalid"},
        {"limit": 1, "tags": ["a", "b", "c", "d"]},
    ],
)
def test_invalid_arguments(args: dict) -> None:
    spec = validate_declaration("x.test", declaration())
    with pytest.raises(WorkbenchError) as caught:
        normalize_arguments(spec, args)
    assert caught.value.code == ErrorCode.ARGUMENT_INVALID


def test_missing_required_argument() -> None:
    spec = validate_declaration("x.test", declaration())
    with pytest.raises(WorkbenchError) as caught:
        normalize_arguments(spec, {})
    assert caught.value.code == ErrorCode.ARGUMENT_INVALID


def test_mcp_name_collision() -> None:
    registry = CommandRegistry()
    registry.command("a.b_c", lambda ctx, params: None, owner="a")
    registry.command("a_b.c", lambda ctx, params: None, owner="a_b")
    spec = {"description": "x", "parameters": {}, "required": []}
    registry.register_tool("a", "a.b_c", spec)
    with pytest.raises(WorkbenchError) as caught:
        registry.register_tool("a_b", "a_b.c", spec)
    assert caught.value.code == ErrorCode.TOOL_NAME_CONFLICT
