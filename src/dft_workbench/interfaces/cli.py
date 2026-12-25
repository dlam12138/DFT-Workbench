"""``dftw`` command-line adapter.

The CLI never implements scientific logic. It configures the runtime and calls
the same command registry as the Python API and MCP server.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..core.config import Config, require_supported_platform
from ..core.errors import ErrorCode, WorkbenchError
from ..core.models import ResultEnvelope
from ..core.runtime import Runtime
from ..core.workspace import WorkspaceRegistry
from .cli_compute import (
    _cmd_compute_analyze_scan as _cmd_compute_analyze_scan,
)
from .cli_compute import (
    _cmd_compute_approve as _cmd_compute_approve,
)
from .cli_compute import (
    _cmd_compute_check as _cmd_compute_check,
)
from .cli_compute import (
    _cmd_compute_fetch as _cmd_compute_fetch,
)
from .cli_compute import (
    _cmd_compute_init as _cmd_compute_init,
)
from .cli_compute import (
    _cmd_compute_list_scan_reports as _cmd_compute_list_scan_reports,
)
from .cli_compute import (
    _cmd_compute_reassign as _cmd_compute_reassign,
)
from .cli_compute import (
    _cmd_compute_settings as _cmd_compute_settings,
)
from .cli_compute import (
    _cmd_compute_submit as _cmd_compute_submit,
)
from .cli_compute import (
    _cmd_compute_sync as _cmd_compute_sync,
)
from .cli_compute import (
    _cmd_compute_verify_scan_report as _cmd_compute_verify_scan_report,
)
from .cli_compute import (
    _cmd_compute_watch as _cmd_compute_watch,
)
from .cli_compute import (
    register_compute_parser,
)
from .cli_knowledge import (
    _cmd_knowledge_bench as _cmd_knowledge_bench,
)
from .cli_knowledge import (
    _cmd_knowledge_fetch as _cmd_knowledge_fetch,
)
from .cli_knowledge import (
    _cmd_knowledge_read as _cmd_knowledge_read,
)
from .cli_knowledge import (
    _cmd_knowledge_rebuild as _cmd_knowledge_rebuild,
)
from .cli_knowledge import (
    _cmd_knowledge_search as _cmd_knowledge_search,
)
from .cli_knowledge import (
    _cmd_knowledge_sources as _cmd_knowledge_sources,
)
from .cli_knowledge import (
    _cmd_knowledge_status as _cmd_knowledge_status,
)
from .cli_knowledge import (
    _cmd_knowledge_tombstone as _cmd_knowledge_tombstone,
)
from .cli_knowledge import (
    _cmd_knowledge_unlock as _cmd_knowledge_unlock,
)
from .cli_knowledge import (
    _cmd_knowledge_verify as _cmd_knowledge_verify,
)
from .cli_knowledge import (
    register_knowledge_parser,
)
from .cli_workflow import (
    register_workflow_parser,
)


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, indent=2, allow_nan=False)


def _print(value: Any, *, as_json: bool) -> None:
    if as_json:
        print(_json_dump(value))
    else:
        print(value)


def _runtime(args: argparse.Namespace) -> Runtime:
    return Runtime(Config.load(home=args.home, config_path=args.config))


def _config(args: argparse.Namespace) -> Config:
    return Config.load(home=args.home, config_path=args.config)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dftw", description="DFT Workbench command line")
    parser.add_argument("--home", help="Override DFTW_HOME (default: platform user config directory)")
    parser.add_argument("--config", help="Explicit config.toml path")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit machine-readable JSON")
    groups = parser.add_subparsers(dest="group", required=True)

    doctor = groups.add_parser("doctor", help="Check the local environment and plugin state")
    doctor.set_defaults(func=_cmd_doctor)

    starter = groups.add_parser("starter", help="Initialize a new offline local starter home")
    starter_commands = starter.add_subparsers(dest="starter_command", required=True)
    starter_init = starter_commands.add_parser("init", help="Export authored cards to a new home; never fetches")
    starter_init.set_defaults(func=_cmd_starter_init)

    plugins = groups.add_parser("plugins", help="List and configure plugins")
    plugin_commands = plugins.add_subparsers(dest="plugin_command", required=True)
    plugin_list = plugin_commands.add_parser("list", help="List built-in plugins and status")
    plugin_list.set_defaults(func=_cmd_plugins_list)
    plugin_enable = plugin_commands.add_parser("enable", help="Enable a built-in plugin")
    plugin_enable.add_argument("name")
    plugin_enable.set_defaults(func=_cmd_plugins_enable)
    plugin_disable = plugin_commands.add_parser("disable", help="Disable a built-in plugin")
    plugin_disable.add_argument("name")
    plugin_disable.set_defaults(func=_cmd_plugins_disable)

    workspaces = groups.add_parser("workspace", help="Explicitly register local directories")
    workspace_commands = workspaces.add_subparsers(dest="workspace_command", required=True)
    workspace_add = workspace_commands.add_parser("add", help="Register a workspace")
    workspace_add.add_argument("--name", required=True)
    workspace_add.add_argument("--path", required=True)
    workspace_add.add_argument("--id", dest="workspace_id")
    workspace_add.set_defaults(func=_cmd_workspace_add)
    workspace_list = workspace_commands.add_parser("list", help="List registered workspaces")
    workspace_list.set_defaults(func=_cmd_workspace_list)
    workspace_remove = workspace_commands.add_parser("remove", help="Remove a workspace registration")
    workspace_remove.add_argument("workspace_id")
    workspace_remove.set_defaults(func=_cmd_workspace_remove)
    workspace_init = workspace_commands.add_parser("init", help="Create a three-directory user workspace")
    workspace_init.add_argument("--id", required=True, dest="workspace_id")
    workspace_init.add_argument("--name")
    workspace_init.add_argument("--inbox-root", type=Path)
    workspace_init.set_defaults(func=_cmd_workspace_init)
    workspace_paths = workspace_commands.add_parser("paths", help="Show a user workspace's directories")
    workspace_paths.add_argument("workspace_id")
    workspace_paths.set_defaults(func=_cmd_workspace_paths)
    workspace_collect = workspace_commands.add_parser("collect", help="Collect a verified run or Sumo deliverable")
    workspace_collect.add_argument("workspace_id")
    workspace_collect.add_argument("--task", required=True, dest="task_name")
    collect_source = workspace_collect.add_mutually_exclusive_group(required=True)
    collect_source.add_argument("--run-id")
    collect_source.add_argument("--sumo-manifest", type=Path)
    workspace_collect.set_defaults(func=_cmd_workspace_collect)

    setup = groups.add_parser("setup", help="Check and configure optional local components")
    setup_commands = setup.add_subparsers(dest="setup_command", required=True)
    setup_check = setup_commands.add_parser("check", help="Run zero-write local setup diagnostics")
    setup_check.add_argument("--component", choices=("all", "sumo", "compute"), default="all")
    setup_check.add_argument("--profile", dest="profile_id")
    setup_check.set_defaults(func=_cmd_setup_check)
    setup_sumo = setup_commands.add_parser("sumo", help="Configure the local Sumo Python backend")
    setup_sumo.add_argument("--python-executable", required=True, type=Path)
    setup_sumo.add_argument("--output-root", type=Path)
    setup_sumo.add_argument("--timeout-seconds", type=int)
    setup_sumo.add_argument("--no-probe", action="store_true")
    setup_sumo.set_defaults(func=_cmd_setup_sumo)

    tools = groups.add_parser("tools", help="Inspect exposed model tools")
    tool_commands = tools.add_subparsers(dest="tool_command", required=True)
    tool_list = tool_commands.add_parser("list", help="List MCP tools allowed by the current config")
    tool_list.set_defaults(func=_cmd_tools_list)

    call = groups.add_parser("call", help="Call a registered command")
    call.add_argument("command")
    call.add_argument("--params", default="{}", help="JSON object of arguments")
    call.set_defaults(func=_cmd_call)

    mcp = groups.add_parser("mcp", help="MCP server")
    mcp_commands = mcp.add_subparsers(dest="mcp_command", required=True)
    mcp_serve = mcp_commands.add_parser("serve", help="Serve MCP over local stdio")
    mcp_serve.set_defaults(func=_cmd_mcp_serve)

    register_compute_parser(groups)
    register_knowledge_parser(groups)
    register_workflow_parser(groups)
    return parser


def _cmd_starter_init(args: argparse.Namespace) -> int:
    import os

    from ..starter import initialize_starter

    if not args.home or args.config or os.environ.get("DFTW_CONFIG"):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Starter init requires --home and does not accept config overrides.")
    _print(initialize_starter(args.home), as_json=args.as_json)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    result = _runtime(args).doctor()
    if args.as_json:
        print(_json_dump(result))
    else:
        print(f"DFT Workbench {result['workbench_version']} on Python {result['python']}")
        for check in result["checks"]:
            marker = "OK" if check["ok"] else "FAIL"
            print(f"  [{marker:4}] {check['name']}: {check['detail']}")
        for status in result["plugins"]:
            print(f"  plugin {status['name']}: {status['status']}")
    return 0 if result["ok"] else 1


def _cmd_plugins_list(args: argparse.Namespace) -> int:
    statuses = _runtime(args).plugin_statuses()
    if args.as_json:
        print(_json_dump(statuses))
    else:
        for item in statuses:
            suffix = f" ({item['error_code']}: {item['error']})" if item["error"] else ""
            print(f"{item['name']:<16} {item['version']:<8} {item['status']}{suffix}")
    return 0


def _cmd_plugins_enable(args: argparse.Namespace) -> int:
    runtime = _runtime(args)
    if args.name not in runtime.plugin_manager.descriptors:
        raise WorkbenchError(ErrorCode.PLUGIN_NOT_FOUND, "Plugin is not available in the built-in plugin directory.")
    enabled = list(runtime.config.enabled_plugins)
    if args.name not in enabled:
        enabled.append(args.name)
        runtime.config.set_enabled_plugins(enabled)
    if args.as_json:
        print(_json_dump({"ok": True, "enabled_plugins": sorted(enabled)}))
    else:
        print(f"Enabled plugin: {args.name}")
    return 0


def _cmd_plugins_disable(args: argparse.Namespace) -> int:
    runtime = _runtime(args)
    enabled = [name for name in runtime.config.enabled_plugins if name != args.name]
    if len(enabled) == len(runtime.config.enabled_plugins):
        raise WorkbenchError(ErrorCode.PLUGIN_NOT_FOUND, "Plugin is not enabled.")
    runtime.config.set_enabled_plugins(enabled)
    if args.as_json:
        print(_json_dump({"ok": True, "enabled_plugins": sorted(enabled)}))
    else:
        print(f"Disabled plugin: {args.name}")
    return 0


def _cmd_workspace_add(args: argparse.Namespace) -> int:
    config = _config(args)
    registry = WorkspaceRegistry(config)
    info = registry.add(name=args.name, path=args.path, workspace_id=args.workspace_id)
    payload = info.model_dump(mode="json")
    if args.as_json:
        print(_json_dump(payload))
    else:
        print(f"Registered workspace {info.workspace_id}: {info.name}")
    return 0


def _cmd_workspace_list(args: argparse.Namespace) -> int:
    registry = WorkspaceRegistry(_config(args))
    records = [item.model_dump(mode="json") for item in registry.list(include_roots=True)]
    if args.as_json:
        print(_json_dump(records))
    else:
        for item in records:
            print(f"{item['workspace_id']:<24} {item['name']:<30} {item['root']}")
    return 0


def _cmd_workspace_remove(args: argparse.Namespace) -> int:
    registry = WorkspaceRegistry(_config(args))
    registry.remove(args.workspace_id)
    if args.as_json:
        print(_json_dump({"ok": True, "removed": args.workspace_id}))
    else:
        print(f"Removed workspace: {args.workspace_id}")
    return 0


def _cmd_workspace_init(args: argparse.Namespace) -> int:
    from ..workspace_layout import init_user_workspace

    paths = init_user_workspace(
        _config(args),
        workspace_id=args.workspace_id,
        name=args.name,
        inbox_root=args.inbox_root,
    )
    if args.as_json:
        print(_json_dump(paths))
    else:
        print(f"Initialized workspace {paths['workspace_id']}: {paths['name']}")
        print(f"  inbox: {paths['inbox_path']}")
        print(f"  runs: {paths['runs_path']}")
        print(f"  deliverables: {paths['deliverables_path']}")
    return 0


def _cmd_workspace_paths(args: argparse.Namespace) -> int:
    from ..workspace_layout import get_user_workspace_paths

    paths = get_user_workspace_paths(_config(args), args.workspace_id)
    if args.as_json:
        print(_json_dump(paths))
    else:
        print(f"Workspace {paths['workspace_id']}: {paths['name']}")
        print(f"  inbox: {paths['inbox_path']}")
        print(f"  runs: {paths['runs_path']}")
        print(f"  deliverables: {paths['deliverables_path']}")
    return 0


def _cmd_workspace_collect(args: argparse.Namespace) -> int:
    from ..workspace_layout import collect_slurm_run, collect_sumo_deliverable

    config = _config(args)
    if args.run_id is not None:
        result = collect_slurm_run(
            config,
            workspace_id=args.workspace_id,
            task_name=args.task_name,
            run_id=args.run_id,
        )
    else:
        result = collect_sumo_deliverable(
            config,
            workspace_id=args.workspace_id,
            task_name=args.task_name,
            manifest_path=str(args.sumo_manifest),
        )
    if args.as_json:
        print(_json_dump(result))
    else:
        print(f"Collected {len(result['files'])} files into {result['collection_path']}")
    return 0


def run_setup_check(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from ..setup_admin import run_setup_check as _run_setup_check

    return _run_setup_check(*args, **kwargs)


def _cmd_setup_check(args: argparse.Namespace) -> int:
    result = run_setup_check(
        home=Path(args.home) if args.home is not None else None,
        config_path=Path(args.config) if args.config is not None else None,
        component=args.component,
        profile_id=args.profile_id,
    )
    if args.as_json:
        print(_json_dump(result))
    else:
        print(f"Setup check ({result['component']}): {'OK' if result['ok'] else 'needs attention'}")
        for check in result["checks"]:
            print(f"  {check['id']}: {check['status']} ({check['reason']}; action: {check['action']})")
    return int(result["exit_code"])


def _cmd_setup_sumo(args: argparse.Namespace) -> int:
    from ..setup_admin import configure_sumo_backend

    result = configure_sumo_backend(
        python_executable=args.python_executable,
        home=args.home,
        config_path=args.config,
        output_root=args.output_root,
        timeout_seconds=args.timeout_seconds,
        probe=not args.no_probe,
    )
    if args.as_json:
        print(_json_dump(result))
    else:
        print(f"Sumo backend configured (probe: {result['probe_status']}).")
        print(f"  worker timeout: {result['timeout_seconds']} seconds")
    return 0


def _cmd_tools_list(args: argparse.Namespace) -> int:
    runtime = _runtime(args)
    if args.as_json:
        print(_json_dump(runtime.list_tools()))
    else:
        for tool in runtime.list_tools():
            print(f"{tool['name']:<32} {tool['description']}")
    return 0


def _cmd_call(args: argparse.Namespace) -> int:
    try:
        params = json.loads(args.params)
    except json.JSONDecodeError:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "--params must be valid JSON.") from None
    if not isinstance(params, dict):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "--params must be a JSON object.")
    return _print_call_result(_runtime(args).call(args.command, params), as_json=args.as_json)


def _print_call_result(result: ResultEnvelope, *, as_json: bool) -> int:
    payload = result.to_jsonable()
    success_statuses = {"ok", "partial", "unknown"}
    if as_json:
        print(_json_dump(payload))
    elif result.status.value in success_statuses:
        print(_json_dump(payload["data"]))
        if payload["warnings"]:
            for warning in payload["warnings"]:
                print(f"warning: {warning}", file=sys.stderr)
    else:
        print(f"{payload['errors'][0]['code']}: {payload['errors'][0]['message']}", file=sys.stderr)
    return 0 if result.status.value in success_statuses else 2


def _cmd_mcp_serve(args: argparse.Namespace) -> int:
    from .mcp_server import serve

    serve(_runtime(args))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        require_supported_platform()
        return int(args.func(args))
    except WorkbenchError as exc:
        # The MCP stdio entry owns stdout: even an explicit --json must not
        # turn an entry failure into a non-JSON-RPC frame on that stream.
        if getattr(args, "as_json", False) and args.func is not _cmd_mcp_serve:
            print(_json_dump({"ok": False, "error": exc.as_public_dict()}))
        else:
            run_id = exc.details.get("run_id") if args.func is _cmd_compute_verify_scan_report else None
            suffix = f" (run ID: {run_id})" if isinstance(run_id, str) else ""
            print(f"{exc.code}: {exc.message}{suffix}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
