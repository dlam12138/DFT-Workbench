"""Strict validation for the Phase 0 tool schema subset.

Tool declarations are written once in ``tools.toml``. CLI, MCP, and the Python
API all validate arguments through this module and against the same declaration.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from typing import Any

from .errors import ErrorCode, WorkbenchError

_TYPES = {"string", "integer", "number", "boolean", "array"}
_PARAM_KEYS = {
    "type",
    "description",
    "enum",
    "nullable",
    "pattern",
    "minimum",
    "maximum",
    "min_length",
    "max_length",
    "min_items",
    "max_items",
    "default",
    "items",
}
_DECLARATION_KEYS = {"description", "parameters", "required", "read_only", "title"}
_NUMERIC_BOUNDS = {"minimum", "maximum"}
_LENGTH_BOUNDS = {"min_length", "max_length"}
_ITEM_BOUNDS = {"min_items", "max_items"}
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_PARAM_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


@lru_cache(maxsize=256)
def _compiled_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def validate_command_name(name: str) -> None:
    if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
        raise WorkbenchError(
            ErrorCode.TOOL_DECLARATION_INVALID,
            "Tool names must use a lower-case namespace like 'vasp.inspect_calculation'.",
        )


def _is_int(value: Any) -> bool:
    return type(value) is int


def _validate_value(rule: dict[str, Any], value: Any, path: str) -> None:
    if value is None and rule.get("nullable", False):
        return
    expected = rule["type"]
    if expected == "string":
        if not isinstance(value, str):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' must be a string.")
        if not (rule.get("min_length", 0) <= len(value) <= rule.get("max_length", 100_000)):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' has invalid length.")
        if "pattern" in rule and _compiled_pattern(rule["pattern"]).search(value) is None:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' has invalid format.")
    elif expected == "integer":
        if not _is_int(value):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' must be an integer.")
        if value < rule.get("minimum", value) or value > rule.get("maximum", value):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' is out of range.")
    elif expected == "number":
        if type(value) not in (int, float):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' must be a number.")
        if type(value) is float and not math.isfinite(value):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' must be finite.")
        if value < rule.get("minimum", value) or value > rule.get("maximum", value):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' is out of range.")
    elif expected == "boolean":
        if type(value) is not bool:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' must be a boolean.")
    elif expected == "array":
        if not isinstance(value, list):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' must be an array.")
        if not (rule.get("min_items", 0) <= len(value) <= rule.get("max_items", 500)):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' has invalid item count.")
        items = rule.get("items")
        if not isinstance(items, dict):
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID,
                f"Array parameter '{path}' is missing an item schema.",
            )
        for index, item in enumerate(value):
            _validate_value(items, item, f"{path}[{index}]")

    if "enum" in rule and value not in rule["enum"]:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Parameter '{path}' is not an allowed value.")


def _validate_rule(rule: Any, path: str) -> None:
    if not isinstance(rule, dict):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' is not a table.")
    unknown = set(rule) - _PARAM_KEYS
    if unknown:
        raise WorkbenchError(
            ErrorCode.TOOL_DECLARATION_INVALID,
            f"Parameter '{path}' uses unsupported schema keys: {sorted(unknown)}.",
        )
    kind = rule.get("type")
    if kind not in _TYPES:
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid type.")
    if "description" in rule and (
        not isinstance(rule["description"], str) or not 1 <= len(rule["description"]) <= 1024
    ):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid description.")
    if "nullable" in rule and type(rule["nullable"]) is not bool:
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid nullable flag.")
    if "pattern" in rule:
        if kind != "string" or not isinstance(rule["pattern"], str):
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid pattern.")
        try:
            re.compile(rule["pattern"])
        except re.error:
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid pattern."
            ) from None
    for key in _NUMERIC_BOUNDS | _LENGTH_BOUNDS | _ITEM_BOUNDS:
        if key not in rule or _is_int(rule[key]):
            continue
        if key in _NUMERIC_BOUNDS and kind == "number":
            if type(rule[key]) is float and math.isfinite(rule[key]):
                continue
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' bound '{key}' must be a finite number."
            )
        raise WorkbenchError(
            ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' bound '{key}' must be an integer."
        )
    for low, high in (
        ("minimum", "maximum"),
        ("min_length", "max_length"),
        ("min_items", "max_items"),
    ):
        if low in rule and high in rule and rule[low] > rule[high]:
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has reversed bounds.")
    if "enum" in rule:
        if not isinstance(rule["enum"], list) or not rule["enum"]:
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid enum.")
        for item in rule["enum"]:
            if "type" in rule:
                try:
                    _validate_value({k: v for k, v in rule.items() if k != "enum"}, item, path)
                except WorkbenchError:
                    raise WorkbenchError(
                        ErrorCode.TOOL_DECLARATION_INVALID,
                        f"Parameter '{path}' enum contains a value of the wrong type.",
                    ) from None
    if kind == "array":
        if not isinstance(rule.get("items"), dict):
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' needs an item schema.")
        if rule["items"].get("type") in {"array", "object"}:
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID, "Nested arrays/objects are not supported in Phase 0."
            )
        _validate_rule(rule["items"], f"{path}[]")
    elif "items" in rule:
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has items but is not an array.")
    if "default" in rule:
        try:
            _validate_value(rule, rule["default"], path)
        except WorkbenchError:
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID, f"Parameter '{path}' has an invalid default."
            ) from None


def validate_declaration(name: str, declaration: Any) -> dict[str, Any]:
    """Validate one ``[tools."name"]`` table and return a normalized copy."""
    validate_command_name(name)
    if not isinstance(declaration, dict):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' declaration must be a table.")
    unknown = set(declaration) - _DECLARATION_KEYS
    if unknown:
        raise WorkbenchError(
            ErrorCode.TOOL_DECLARATION_INVALID,
            f"Tool '{name}' uses unsupported keys: {sorted(unknown)}.",
        )
    description = declaration.get("description")
    if not isinstance(description, str) or not 1 <= len(description) <= 2048:
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' needs a description.")
    parameters = declaration.get("parameters", {})
    if not isinstance(parameters, dict):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' parameters must be a table.")
    required = declaration.get("required", [])
    if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' required must be a list of names.")
    if len(required) != len(set(required)):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' has duplicate required names.")
    if not set(required) <= set(parameters):
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' requires an undeclared parameter.")
    read_only = declaration.get("read_only", True)
    if type(read_only) is not bool:
        raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, f"Tool '{name}' read_only must be boolean.")
    for parameter_name, rule in parameters.items():
        validate_command_name(f"x.{parameter_name}") if isinstance(parameter_name, str) else None
        _validate_rule(rule, parameter_name)
    # Parameters must be valid simple identifiers because MCP clients display them.
    for parameter_name in parameters:
        if _PARAM_NAME_RE.fullmatch(parameter_name) is None:
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID,
                f"Tool '{name}' has an invalid parameter name.",
            )
    normalized = dict(declaration)
    normalized["description"] = description
    normalized["parameters"] = parameters
    normalized["required"] = list(required)
    normalized["read_only"] = read_only
    return normalized


def normalize_arguments(declaration: dict[str, Any], arguments: dict[str, Any] | None) -> dict[str, Any]:
    """Validate and fill defaults without mutating the caller's dictionary."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Tool arguments must be an object.")
    declared = declaration.get("parameters", {})
    for key in arguments:
        if key not in declared:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Unknown argument(s).")
    missing = [name for name in declaration.get("required", ()) if name not in arguments]
    if missing:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, f"Missing required argument(s): {sorted(missing)}.")
    result = dict(arguments)
    for name, rule in declared.items():
        if name not in result and "default" in rule:
            default = rule["default"]
            result[name] = list(default) if isinstance(default, list) else default
        if name in result:
            _validate_value(rule, result[name], name)
    return result


def _json_rule(rule: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"type": rule["type"]}
    for key in ("description", "enum", "pattern", "minimum", "maximum", "default"):
        if key in rule:
            result[key] = rule[key]
    mapping = {
        "min_length": "minLength",
        "max_length": "maxLength",
        "min_items": "minItems",
        "max_items": "maxItems",
    }
    for old, new in mapping.items():
        if old in rule:
            result[new] = rule[old]
    if rule["type"] == "array" and "items" in rule:
        result["items"] = _json_rule(rule["items"])
    if rule.get("nullable"):
        return {"anyOf": [result, {"type": "null"}]}
    return result


def json_schema(declaration: dict[str, Any]) -> dict[str, Any]:
    """Render the declaration as the JSON Schema advertised by MCP."""
    return {
        "type": "object",
        "properties": {name: _json_rule(rule) for name, rule in declaration.get("parameters", {}).items()},
        "required": list(declaration.get("required", [])),
        "additionalProperties": False,
    }
