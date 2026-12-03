from __future__ import annotations

import pytest

from dft_workbench.core.config import Config
from dft_workbench.core.errors import ErrorCode, WorkbenchError
from dft_workbench.core.registry import CommandRegistry
from dft_workbench.core.runtime import Runtime


def test_builtin_plugins_load(runtime: Runtime) -> None:
    statuses = {item["name"]: item for item in runtime.plugin_statuses()}
    assert statuses["vasp"]["status"] == "loaded"
    assert statuses["data_export"]["status"] == "loaded"
    assert "vasp.plugin_info" in statuses["vasp"]["commands"]
    assert {
        "core_echo",
        "vasp_plugin_info",
        "vasp_scan_workspace",
        "vasp_inspect_calculation",
        "vasp_check_convergence",
        "vasp_extract_series",
        "vasp_compare_calculations",
        "vasp_check_stage_handoff",
    } <= {tool["name"] for tool in runtime.list_tools()}
    tool_names = {tool["name"] for tool in runtime.list_tools()}
    assert len(tool_names) == 15
    assert "data_export_export_electronic" in tool_names
    assert not any(name.startswith("electronic_structure_") for name in tool_names)


def test_analysis_plugins_are_optional_and_all_builtin_tools_register(config: Config) -> None:
    config.set_enabled_plugins(["vasp", "data_export", "electronic_structure"])
    runtime = Runtime(config)
    names = {tool["name"] for tool in runtime.list_tools()}
    assert len(names) == 19
    assert {
        "electronic_structure_dos",
        "electronic_structure_bands",
        "electronic_structure_band_gap",
        "electronic_structure_d_band_center",
        "data_export_export_electronic",
    } <= names

    assert "convergence_analyze" not in names
    config.set_enabled_plugins(["vasp", "data_export", "electronic_structure", "convergence", "sumo", "knowledge", "compute_jobs"])
    all_enabled = Runtime(config)
    all_names = {tool["name"] for tool in all_enabled.list_tools()}
    assert "convergence_analyze" in all_names
    assert len(all_names) == 34

    config.set_enabled_plugins(["knowledge"])
    starter = Runtime(config)
    assert len(starter.list_tools()) == 3


def test_disabling_plugin_removes_tools_and_calls(config: Config) -> None:
    config.set_enabled_plugins(["data_export"])
    runtime = Runtime(config)
    assert "vasp_plugin_info" not in {tool["name"] for tool in runtime.list_tools()}
    result = runtime.call_mcp_tool("vasp_plugin_info", {})
    assert result.status.value == "invalid"
    assert result.errors[0].code == ErrorCode.TOOL_NOT_EXPOSED


def test_missing_enabled_plugin_fails_loudly(config: Config) -> None:
    config.set_enabled_plugins(["ghost"])
    runtime = Runtime(config)
    statuses = {item["name"]: item for item in runtime.plugin_statuses()}
    assert statuses["ghost"]["status"] == "failed"
    assert statuses["ghost"]["error_code"] == ErrorCode.PLUGIN_NOT_FOUND
    doctor = runtime.doctor()
    assert doctor["ok"] is False


def test_data_export_requires_vasp(config: Config) -> None:
    config.set_enabled_plugins(["data_export"])
    runtime = Runtime(config)
    statuses = {item["name"]: item for item in runtime.plugin_statuses()}
    assert statuses["data_export"]["status"] == "failed"
    assert statuses["data_export"]["error_code"] == ErrorCode.PLUGIN_DEPENDENCY_MISSING


def test_registry_rejects_wrong_namespace() -> None:
    registry = CommandRegistry()
    with pytest.raises(WorkbenchError) as caught:
        registry.command("other.command", lambda ctx, params: None, owner="vasp")
    assert caught.value.code == ErrorCode.COMMAND_OWNERSHIP_VIOLATION


def test_registry_rejects_duplicate_command() -> None:
    registry = CommandRegistry()
    registry.command("core.one", lambda ctx, params: None)
    with pytest.raises(WorkbenchError) as caught:
        registry.command("core.one", lambda ctx, params: None)
    assert caught.value.code == ErrorCode.COMMAND_DUPLICATE


def test_registry_rejects_cross_owner_tool() -> None:
    registry = CommandRegistry()
    registry.command("alpha.ping", lambda ctx, params: {"ok": True}, owner="alpha")
    declaration = {"description": "ping", "parameters": {}, "required": []}
    with pytest.raises(WorkbenchError) as caught:
        registry.register_tool("beta", "alpha.ping", declaration)
    assert caught.value.code == ErrorCode.TOOL_OWNERSHIP_VIOLATION


def test_plugin_scope_cannot_register_foreign_command() -> None:
    registry = CommandRegistry()
    with registry.owner_scope("alpha"), pytest.raises(WorkbenchError) as caught:
        registry.command("beta.ping", lambda ctx, params: None, owner="beta")
    assert caught.value.code == ErrorCode.COMMAND_OWNERSHIP_VIOLATION


def test_plugin_scope_cannot_register_foreign_tool() -> None:
    registry = CommandRegistry()
    registry.command("alpha.ping", lambda ctx, params: {"ok": True}, owner="alpha")
    declaration = {"description": "ping", "parameters": {}, "required": []}
    with registry.owner_scope("beta"), pytest.raises(WorkbenchError) as caught:
        registry.register_tool("alpha", "alpha.ping", declaration)
    assert caught.value.code == ErrorCode.TOOL_OWNERSHIP_VIOLATION
