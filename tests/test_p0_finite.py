from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

import pytest

from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.tool_schema import json_schema, normalize_arguments, validate_declaration


def _declaration(rule: dict[str, Any]) -> dict[str, Any]:
    return validate_declaration(
        "x.finite",
        {
            "description": "Finite number test tool.",
            "parameters": {"value": rule},
            "required": [],
        },
    )


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(0, id="zero-int"),
        pytest.param(10**400, id="unbounded-big-int"),
        pytest.param(1.25, id="finite-float"),
        pytest.param(-0.0, id="negative-zero"),
    ],
)
def test_finite_numbers_preserve_original_value_and_type(value: int | float) -> None:
    spec = _declaration({"type": "number"})
    arguments = {"value": value}

    normalized = normalize_arguments(spec, arguments)

    assert normalized["value"] is value
    assert type(normalized["value"]) is type(value)
    assert arguments == {"value": value}
    if value == 0 and type(value) is float:
        assert math.copysign(1.0, normalized["value"]) == -1.0


@pytest.mark.parametrize("value", [-1.0, 1.0], ids=["inclusive-minimum", "inclusive-maximum"])
def test_finite_float_bounds_remain_inclusive(value: float) -> None:
    spec = _declaration({"type": "number", "minimum": -1, "maximum": 1})
    assert normalize_arguments(spec, {"value": value})["value"] is value


@pytest.mark.parametrize(
    ("value", "bounds"),
    [
        pytest.param(float("nan"), {}, id="nan-bounds0"),
        pytest.param(float("inf"), {}, id="positive-infinity-bounds0"),
        pytest.param(float("-inf"), {}, id="negative-infinity-bounds0"),
        # Verify that finiteness takes precedence over either range check.
        pytest.param(float("-inf"), {"minimum": 0}, id="negative-infinity-bounds1"),
        pytest.param(float("inf"), {"maximum": 0}, id="positive-infinity-bounds2"),
        pytest.param(float("nan"), {"minimum": -1, "maximum": 1}, id="nan-bounds3"),
    ],
)
def test_non_finite_scalar_numbers_are_rejected_with_safe_error(
    value: float, bounds: dict[str, int]
) -> None:
    spec = _declaration({"type": "number", **bounds})

    with pytest.raises(WorkbenchError) as caught:
        normalize_arguments(spec, {"value": value})

    assert caught.value.code == ErrorCode.ARGUMENT_INVALID
    assert caught.value.message == "Parameter 'value' must be finite."
    assert all(marker not in caught.value.message.lower() for marker in ("nan", "inf", repr(value).lower()))


@pytest.mark.parametrize(
    "bad_value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="positive-infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
    ],
)
def test_number_arrays_validate_each_item_and_keep_index_path(bad_value: float) -> None:
    spec = validate_declaration(
        "x.finite",
        {
            "description": "Finite number test tool.",
            "parameters": {
                "values": {
                    "type": "array",
                    "items": {"type": "number"},
                    "min_items": 1,
                }
            },
            "required": [],
        },
    )

    accepted = [10**400, -0.0, 2.5]
    normalized = normalize_arguments(spec, {"values": accepted})
    assert normalized["values"] == accepted
    assert type(normalized["values"][0]) is int
    assert math.copysign(1.0, normalized["values"][1]) == -1.0

    with pytest.raises(WorkbenchError) as caught:
        normalize_arguments(spec, {"values": [1.0, bad_value]})

    assert caught.value.code == ErrorCode.ARGUMENT_INVALID
    assert caught.value.message == "Parameter 'values[1]' must be finite."
    assert all(marker not in caught.value.message.lower() for marker in ("nan", "inf", repr(bad_value).lower()))


class FloatCoercible:
    def __float__(self) -> float:
        raise AssertionError("Schema validation must not coerce this value.")


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(True, id="bool"),
        pytest.param("1.5", id="numeric-string"),
        pytest.param(Decimal("1.5"), id="decimal"),
        pytest.param(FloatCoercible(), id="custom-float"),
    ],
)
def test_number_does_not_coerce_other_python_types(value: Any) -> None:
    spec = _declaration({"type": "number"})

    with pytest.raises(WorkbenchError) as caught:
        normalize_arguments(spec, {"value": value})

    assert caught.value.code == ErrorCode.ARGUMENT_INVALID
    assert caught.value.message == "Parameter 'value' must be a number."


def test_non_nullable_number_rejects_null() -> None:
    spec = _declaration({"type": "number"})
    with pytest.raises(WorkbenchError) as caught:
        normalize_arguments(spec, {"value": None})
    assert caught.value.code == ErrorCode.ARGUMENT_INVALID


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param({"type": "number", "default": float("nan")}, id="scalar-default-nan"),
        pytest.param({"type": "number", "default": float("inf")}, id="scalar-default-inf"),
        pytest.param(
            {"type": "array", "items": {"type": "number"}, "default": [float("-inf")]},
            id="array-default-inf",
        ),
    ],
)
def test_non_finite_defaults_are_declaration_errors(rule: dict[str, Any]) -> None:
    with pytest.raises(WorkbenchError) as caught:
        _declaration(rule)

    assert caught.value.code == ErrorCode.TOOL_DECLARATION_INVALID
    assert caught.value.message == "Parameter 'value' has an invalid default."
    assert "nan" not in caught.value.message.lower()
    assert "inf" not in caught.value.message.lower()


@pytest.mark.parametrize(
    "rule",
    [
        pytest.param({"type": "number", "enum": [float("nan")]}, id="scalar-enum-nan"),
        pytest.param({"type": "number", "enum": [float("-inf")]}, id="scalar-enum-inf"),
        pytest.param(
            {"type": "array", "items": {"type": "number"}, "enum": [[float("inf")]]},
            id="array-enum-inf",
        ),
    ],
)
def test_non_finite_enum_values_are_declaration_errors(rule: dict[str, Any]) -> None:
    with pytest.raises(WorkbenchError) as caught:
        _declaration(rule)

    assert caught.value.code == ErrorCode.TOOL_DECLARATION_INVALID
    assert caught.value.message == "Parameter 'value' enum contains a value of the wrong type."
    assert "nan" not in caught.value.message.lower()
    assert "inf" not in caught.value.message.lower()


def test_finite_number_defaults_enums_nullable_and_json_schema_are_unchanged() -> None:
    spec = _declaration(
        {
            "type": "number",
            "nullable": True,
            "minimum": -1,
            "maximum": 1,
            "enum": [-0.0, 0.5],
            "default": -0.0,
        }
    )

    normalized = normalize_arguments(spec, {})
    assert type(normalized["value"]) is float
    assert math.copysign(1.0, normalized["value"]) == -1.0
    assert normalize_arguments(spec, {"value": None})["value"] is None
    assert json_schema(spec)["properties"]["value"] == {
        "anyOf": [
            {
                "type": "number",
                "enum": [-0.0, 0.5],
                "minimum": -1,
                "maximum": 1,
                "default": -0.0,
            },
            {"type": "null"},
        ]
    }
