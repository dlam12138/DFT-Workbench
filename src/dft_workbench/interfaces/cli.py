"""``dftw`` command-line adapter.

The CLI never implements scientific logic. It configures the runtime and calls
the same command registry as the Python API and MCP server.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..core.config import Config, require_windows_platform
from ..core.errors import ErrorCode, WorkbenchError
from ..core.models import ResultEnvelope
from ..core.runtime import Runtime
from ..core.workspace import WorkspaceRegistry
from ..setup_admin import configure_sumo_backend, run_setup_check
from ..workspace_layout import (
    collect_slurm_run,
    collect_sumo_deliverable,
    get_user_workspace_paths,
    init_user_workspace,
)

_WATCH_INTERVAL_SECONDS = 300
_WATCH_TIMEOUT_MINUTES = 1440


def _add_watch_timing_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--interval-seconds", type=int, help=f"Refresh interval (default: {_WATCH_INTERVAL_SECONDS})")
    parser.add_argument("--timeout-minutes", type=int, help=f"Watch window (default: {_WATCH_TIMEOUT_MINUTES})")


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

    compute = groups.add_parser("compute", help="Trusted local Slurm job administration")
    compute_commands = compute.add_subparsers(dest="compute_command", required=True)
    compute_init = compute_commands.add_parser("init", help="Create an exclusive compute.toml template")
    compute_init.set_defaults(func=_cmd_compute_init)
    compute_settings = compute_commands.add_parser("settings", help="Open the local server settings window")
    compute_settings.set_defaults(func=_cmd_compute_settings)
    compute_check = compute_commands.add_parser("check", help="Check a configured Slurm site without submitting")
    compute_check.add_argument("profile_id")
    compute_check.add_argument("input_set_id")
    compute_check.set_defaults(func=_cmd_compute_check)
    compute_approve = compute_commands.add_parser("approve", help="Review and approve one prepared run")
    compute_approve.add_argument("run_id")
    compute_approve.set_defaults(func=_cmd_compute_approve)
    compute_submit = compute_commands.add_parser("submit", help="Submit one approved run over SSH")
    compute_submit.add_argument("run_id")
    compute_submit.set_defaults(func=_cmd_compute_submit)
    compute_sync = compute_commands.add_parser("sync", help="Recover and query scheduler state")
    compute_sync.add_argument("run_id")
    compute_sync.set_defaults(func=_cmd_compute_sync)
    compute_watch = compute_commands.add_parser("watch", help="Follow submitted runs and optionally fetch results")
    compute_watch.add_argument("run_ids", nargs="+", metavar="RUN_ID", help="One to 20 distinct Workbench run IDs")
    _add_watch_timing_options(compute_watch)
    compute_watch.add_argument("--fetch", action="store_true", help="Fetch results after a confirmed terminal state")
    compute_watch.set_defaults(func=_cmd_compute_watch)
    compute_fetch = compute_commands.add_parser("fetch", help="Fetch result files for a terminal run")
    compute_fetch.add_argument("run_id")
    compute_fetch.set_defaults(func=_cmd_compute_fetch)
    compute_scan = compute_commands.add_parser("analyze-scan", help="Analyze a scan from verified local job results")
    compute_scan.add_argument("run_ids", nargs="+", metavar="RUN_ID", help="Two to 20 distinct Workbench run IDs")
    compute_scan.add_argument("--scan-type", required=True, help="Scan axis: encut, kmesh, or lattice")
    compute_scan.add_argument(
        "--energy-tolerance-mev-per-atom", required=True, type=float, help="Energy tolerance in meV/atom"
    )
    compute_scan.add_argument("--energy-quantity", help="VASP energy definition (default: free_energy_TOTEN_eV)")
    compute_scan.add_argument("--fit-lattice", action="store_true", help="Request a five-point local lattice fit")
    compute_scan.add_argument("--watch", action="store_true", help="Follow and fetch submitted runs before analysis")
    compute_scan.add_argument("--report", metavar="NAME", help="Save a new scan report directory with CSV, JSON and hashes")
    _add_watch_timing_options(compute_scan)
    compute_scan.set_defaults(func=_cmd_compute_analyze_scan)

    list_reports = compute_commands.add_parser("list-scan-reports", help="List saved local scan reports")
    list_reports.add_argument("--after", metavar="NAME", help="Continue after a report name")
    list_reports.set_defaults(func=_cmd_compute_list_scan_reports)
    verify = compute_commands.add_parser("verify-scan-report", help="Verify a saved local scan report")
    verify.add_argument("name", metavar="NAME")
    verify.add_argument("--verify-inputs", action="store_true", help="Also verify all local input archives")
    verify.set_defaults(func=_cmd_compute_verify_scan_report)

    knowledge = groups.add_parser("knowledge", help="Local cited research corpus")
    knowledge_commands = knowledge.add_subparsers(dest="knowledge_command", required=True)

    knowledge_status = knowledge_commands.add_parser("status", help="Report catalog, ingestion and index state")
    knowledge_status.set_defaults(func=_cmd_knowledge_status)

    knowledge_sources = knowledge_commands.add_parser("sources", help="List catalogued sources")
    knowledge_sources.set_defaults(func=_cmd_knowledge_sources)

    knowledge_fetch = knowledge_commands.add_parser("fetch", help="Fetch catalogued sources and rebuild")
    knowledge_fetch.add_argument("--document", action="append", dest="documents")
    knowledge_fetch.add_argument("--source", dest="source_id")
    knowledge_fetch.add_argument("--topic")
    knowledge_fetch.add_argument("--collection", dest="collection_id")
    knowledge_fetch.add_argument("--limit", type=int)
    knowledge_fetch.add_argument("--force", action="store_true")
    knowledge_fetch.add_argument("--no-rebuild", action="store_true", dest="no_rebuild")
    knowledge_fetch.set_defaults(func=_cmd_knowledge_fetch)

    knowledge_rebuild = knowledge_commands.add_parser("rebuild", help="Build and publish a new index generation")
    knowledge_rebuild.add_argument("--incremental", action="store_true")
    knowledge_rebuild.set_defaults(func=_cmd_knowledge_rebuild)

    knowledge_tombstone = knowledge_commands.add_parser("tombstone", help="Withdraw or restore a document")
    knowledge_tombstone.add_argument("--document", required=True, dest="document_id")
    knowledge_tombstone.add_argument("--reason", required=True)
    knowledge_tombstone.add_argument("--restore", action="store_true")
    knowledge_tombstone.set_defaults(func=_cmd_knowledge_tombstone)

    knowledge_verify = knowledge_commands.add_parser("verify", help="Verify index, snapshots and locations")
    knowledge_verify.set_defaults(func=_cmd_knowledge_verify)

    knowledge_unlock = knowledge_commands.add_parser(
        "unlock", help="Explicitly release a stale maintenance lock (never automatic)"
    )
    knowledge_unlock.add_argument("--reason", required=True)
    knowledge_unlock.add_argument("--older-than", type=int, default=3600, dest="older_than")
    knowledge_unlock.set_defaults(func=_cmd_knowledge_unlock)

    knowledge_bench = knowledge_commands.add_parser("bench", help="Measure quality and search latency")
    knowledge_bench.add_argument("--queries", required=True, help="Annotated query file relative to the workspace")
    knowledge_bench.add_argument("--repeats", type=int, default=5)
    knowledge_bench.add_argument("--synthetic", default="", help="Comma-separated synthetic chunk tiers")
    knowledge_bench.add_argument("--limit", type=int, default=5)
    knowledge_bench.set_defaults(func=_cmd_knowledge_bench)

    knowledge_search = knowledge_commands.add_parser("search", help="Search the local corpus")
    knowledge_search.add_argument("query")
    knowledge_search.add_argument("--collection", dest="collection_id")
    knowledge_search.add_argument("--topic")
    knowledge_search.add_argument("--source-type", dest="source_type")
    knowledge_search.add_argument("--target-version", dest="target_version")
    knowledge_search.add_argument("--limit", type=int, default=5)
    knowledge_search.add_argument("--cursor")
    knowledge_search.set_defaults(func=_cmd_knowledge_search)

    knowledge_read = knowledge_commands.add_parser("read", help="Read one passage")
    knowledge_read.add_argument("--collection", required=True, dest="collection_id")
    knowledge_read.add_argument("--chunk", required=True, dest="chunk_id")
    knowledge_read.add_argument("--offset", type=int, default=0)
    knowledge_read.add_argument("--max-chars", type=int, default=6000, dest="max_chars")
    knowledge_read.set_defaults(func=_cmd_knowledge_read)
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


def _cmd_compute_init(args: argparse.Namespace) -> int:
    from ..compute_admin.config import create_compute_template

    path = create_compute_template(_config(args).home)
    payload = {"ok": True, "path": str(path)}
    if args.as_json:
        print(_json_dump(payload))
    else:
        print(f"Created compute template: {path}")
    return 0


def _cmd_compute_settings(args: argparse.Namespace) -> int:
    try:
        from .compute_settings import open_compute_settings
    except ImportError as exc:
        if exc.name not in {"tkinter", "_tkinter"}:
            raise
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The settings window needs Python with Tk support.") from None

    open_compute_settings(_config(args))
    return 0


def _cmd_compute_check(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService

    result = ComputeService(_config(args)).check(args.profile_id, args.input_set_id)
    if args.as_json:
        print(_json_dump(result))
    else:
        print(f"Slurm site {result['profile_id']} / {result['input_set_id']}")
        for name, outcome in result["checks"].items():
            print(f"  {name}: {outcome}")
    return 0 if result["ok"] else 1


def _print_approval_preview(preview: dict[str, Any]) -> None:
    resources = preview["resources"]
    print("Compute approval preview", file=sys.stderr)
    print(f"  run_id: {preview['run_id']}", file=sys.stderr)
    print(f"  profile_id: {preview['profile_id']}", file=sys.stderr)
    print(f"  input_set_id: {preview['input_set_id']}", file=sys.stderr)
    print(f"  result_files: {', '.join(preview['result_files'])}", file=sys.stderr)
    print(f"  job_name: {preview['job_name']}", file=sys.stderr)
    print(
        "  resources: "
        f"nodes={resources['nodes']} mpi_ranks={resources['mpi_ranks']} "
        f"threads_per_rank={resources['threads_per_rank']} "
        f"memory_mib_per_node={resources['memory_mib_per_node']} "
        f"walltime_min={resources['walltime_min']}",
        file=sys.stderr,
    )
    print(f"  plan_sha256: {preview['plan_sha256']}", file=sys.stderr)
    print(f"  script_sha256: {preview['script_sha256']}", file=sys.stderr)
    print(f"  config_digest: {preview['config_digest']}", file=sys.stderr)
    print("  script:", file=sys.stderr)
    for line in preview["script"].splitlines():
        print(f"    {line}", file=sys.stderr)


def _require_interactive_stdin() -> None:
    """Refuse piped confirmation; the TTY is an affordance, not a sandbox."""
    try:
        interactive = bool(sys.stdin is not None and sys.stdin.isatty())
    except (AttributeError, OSError):
        interactive = False
    if not interactive:
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID,
            "Approval requires an interactive terminal; run this command directly, not through a pipe.",
        )


def _cmd_compute_approve(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService

    _require_interactive_stdin()
    service = ComputeService(_config(args))
    preview = service.approval_preview(args.run_id)
    _print_approval_preview(preview)
    print(f"Type the run id ({args.run_id}) to approve: ", end="", file=sys.stderr, flush=True)
    answer = sys.stdin.readline()
    if not answer or answer.strip() != args.run_id:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Approval cancelled: confirmation did not match the run id.")
    result = service.approve(
        args.run_id,
        expected_plan_sha256=preview["plan_sha256"],
        expected_script_sha256=preview["script_sha256"],
    )
    if args.as_json:
        print(_json_dump(result))
    else:
        print(f"Approved {result['run_id']} at {result['approved_at']}")
        print(f"  script_sha256: {result['script_sha256']}")
    return 0


def _cmd_compute_submit(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService

    result = ComputeService(_config(args)).submit(args.run_id)
    if args.as_json:
        print(_json_dump(result))
    else:
        print(
            f"Submitted {result['run_id']} as job {result['job_id']} "
            f"(cluster: {result['cluster'] or 'default'})"
        )
    return 0


def _cmd_compute_sync(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService

    result = ComputeService(_config(args)).sync(args.run_id)
    if args.as_json:
        print(_json_dump(result))
    else:
        _print_compute_status(result)
    return 0


def _print_compute_status(result: dict[str, Any]) -> None:
    exit_code = result["exit_code"]
    exit_detail = f", exit {exit_code}" if exit_code is not None else ""
    suffix = f" ({result['slurm_state']}{exit_detail})" if result["slurm_state"] else ""
    print(f"{result['run_id']}: {result['state']}{suffix} observed at {result['observed_at']}", flush=True)
    queue = result.get("queue")
    if queue is not None:
        print(f"  Queue reason: {queue['reason'] or 'unavailable'}")
        for label, key in (("since submission", "wait_seconds"), ("since eligible", "eligible_wait_seconds")):
            seconds = queue[key]
            duration = timedelta(seconds=seconds) if seconds is not None else "unavailable"
            print(f"  Time {label}: {duration}")
        print(f"  Estimated start (Slurm): {queue['estimated_start_at'] or 'unavailable'}", flush=True)
    if result["state"] == "unknown":
        print("The submission is not verified yet; check the cluster directly before any manual retry.", file=sys.stderr)


def _watch_options(args: argparse.Namespace) -> dict[str, Any]:
    batch = len(args.run_ids) > 1

    def report(observation: dict[str, Any], reminder: dict[str, Any] | None) -> None:
        if not args.as_json:
            _print_compute_status(observation)
        if reminder is not None:
            message = {
                "check_queue": "Eligible for 2 hours. Check the queue reason and requested resources.",
                "review_queue": "Eligible for 24 hours. Review whether to keep waiting.",
            }[reminder["action"]]
            prefix = f"{observation['run_id']}: " if batch else ""
            print(f"{prefix}Queue reminder: {message}", file=sys.stderr, flush=True)

    def report_retry(run_id: str, stage: str) -> None:
        prefix = f"{run_id}: " if batch else ""
        operation = "query" if stage == "query" else "result transfer"
        print(f"{prefix}SSH {operation} failed. Retrying at the next scheduled interval.", file=sys.stderr, flush=True)

    return {
        "interval_seconds": _WATCH_INTERVAL_SECONDS if args.interval_seconds is None else args.interval_seconds,
        "timeout_minutes": _WATCH_TIMEOUT_MINUTES if args.timeout_minutes is None else args.timeout_minutes,
        "on_observation": report,
        "on_retry": report_retry,
    }


def _print_watched_runs(summary: dict[str, Any]) -> None:
    for run in summary["runs"]:
        run_id = run["run_id"]
        error = run["error"]
        if error is not None:
            print(f"{run_id}: {error['code']}: {error['message']}", file=sys.stderr)
        elif run["outcome"] == "timeout":
            print(f"{run_id}: Watch window ended.")
        elif run["result"] is not None:
            _print_compute_results(run["result"])


def _cmd_compute_watch(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService

    service = ComputeService(_config(args))
    options = _watch_options(args)
    if len(args.run_ids) > 1:
        summary = service.watch_many(args.run_ids, fetch_results=args.fetch, **options)
        if args.as_json:
            print(_json_dump(summary))
        else:
            _print_watched_runs(summary)
        return 2 if summary["outcome"] == "error" else 0

    run_id = args.run_ids[0]
    report_retry = options.pop("on_retry")
    result = service.watch(
        run_id,
        fetch_results=args.fetch,
        **options,
        on_retry=lambda: report_retry(run_id, "query"),
        on_fetch_retry=lambda: report_retry(run_id, "fetch"),
    )
    if args.as_json:
        print(_json_dump(result))
    elif result["outcome"] == "timeout":
        print("Watch window ended. Run watch again to resume following this job.")
    elif result["result"] is not None:
        _print_compute_results(result["result"])
    return 0


def _cmd_compute_fetch(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService

    result = ComputeService(_config(args)).fetch(args.run_id)
    if args.as_json:
        print(_json_dump(result))
    else:
        _print_compute_results(result)
    return 0



def _cmd_compute_list_scan_reports(args: argparse.Namespace) -> int:
    from ..compute_admin.scan_report import list_scan_reports

    result = list_scan_reports(_config(args), after=args.after)
    if args.as_json:
        _print(result, as_json=True)
    else:
        if not result["reports"] and not result["issues"] and result["next_after"] is None:
            print("No saved scan reports found.")
        for report in result["reports"]:
            print(f"{report['name']}  {report['created_at']}  {report['scan_type']}  "
                  f"{report['analysis_status']}  {report['run_count']} runs")
        for issue in result["issues"]:
            print(f"{issue['name']}  {issue['code']}")
        if result["next_after"] is not None:
            print(f"More reports available after {result['next_after']}.")
        if result["reports"] or result["issues"] or result["next_after"] is not None:
            print("Verify a report with dftw compute verify-scan-report NAME.")
    return 0

def _cmd_compute_verify_scan_report(args: argparse.Namespace) -> int:
    from ..compute_admin.scan_report import verify_scan_report

    result = verify_scan_report(_config(args), args.name, verify_inputs=args.verify_inputs)
    if args.as_json:
        _print(result, as_json=True)
    else:
        archive_status = (f"Verified all {result['run_count']} input archives."
                          if args.verify_inputs else "Input archives not checked.")
        print(f"Scan report {result['report_path']} has {result['run_count']} runs with analysis "
              f"status {result['analysis_status']}. Verification covers report files. {archive_status}")
    return 0



def _cmd_compute_analyze_scan(args: argparse.Namespace) -> int:
    from ..compute_admin.scan import analyze_scan, watch_and_analyze_scan

    if not args.watch and (args.interval_seconds is not None or args.timeout_minutes is not None):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Watch timing options require --watch.")
    params: dict[str, Any] = {
        "scan_type": args.scan_type,
        "energy_tolerance_mev_per_atom": args.energy_tolerance_mev_per_atom,
        "fit_lattice": args.fit_lattice,
    }
    if args.energy_quantity is not None:
        params["energy_quantity"] = args.energy_quantity
    config = _config(args)
    if not args.watch:
        analysis = analyze_scan(config, args.run_ids, params, report_name=args.report)
        return _print_scan_analysis(analysis, as_json=args.as_json, report_name=args.report)

    result = watch_and_analyze_scan(config, args.run_ids, params, report_name=args.report, **_watch_options(args))
    analysis = result.analysis
    if args.as_json:
        print(_json_dump({
            "watch": result.watch,
            "analysis": analysis.to_jsonable() if analysis is not None else None,
            "error": result.error.as_public_dict() if result.error is not None else None,
        }))
        return 0 if analysis is not None and analysis.status.value in {"ok", "partial", "unknown"} else 2

    _print_watched_runs(result.watch)
    if analysis is not None:
        return _print_scan_analysis(analysis, as_json=False, report_name=args.report)
    if result.error is not None:
        error = result.error
        run_id = error.details.get("run_id")
        prefix = f"{run_id}: " if run_id is not None else ""
        print(f"{prefix}{error.code}: {error.message}", file=sys.stderr)
    else:
        print("Scan analysis needs verified results for every run. Use the same run IDs to resume.", file=sys.stderr)
    return 2


def _print_scan_analysis(analysis: ResultEnvelope, *, as_json: bool, report_name: str | None) -> int:
    from ..compute_admin.paths import scan_report_relative_path

    exit_code = _print_call_result(analysis, as_json=as_json)
    if exit_code == 0 and not as_json and report_name is not None:
        print(f"Scan report: {scan_report_relative_path(report_name)}", file=sys.stderr)
    return exit_code


def _print_compute_results(result: dict[str, Any]) -> None:
    print(f"Results: {result['result_path']} ({result['status']})")
    for item in result["files"]:
        print(f"  {item['name']:<12} {item['size_bytes']:>10} bytes  {item['sha256']}")
    for name in result["missing_files"]:
        print(f"  missing: {name}", file=sys.stderr)
    for name in result["unfetched_files"]:
        print(f"  unfetched: {name} (not checked: result quota exhausted)", file=sys.stderr)


def _knowledge(args: argparse.Namespace, command: str, params: dict[str, Any]) -> int:
    result = _runtime(args).call(command, params)
    payload = result.to_jsonable()
    success_statuses = {"ok", "partial", "unknown"}
    if args.as_json:
        print(_json_dump(payload))
    elif result.status.value in success_statuses:
        print(_json_dump(payload["data"]))
        for warning in payload["warnings"]:
            print(f"warning: {warning}", file=sys.stderr)
    else:
        error = payload["errors"][0]
        print(f"{error['code']}: {error['message']}", file=sys.stderr)
    return 0 if result.status.value in success_statuses else 2


def _cmd_knowledge_status(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.status", {})


def _cmd_knowledge_sources(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.sources", {})


def _cmd_knowledge_fetch(args: argparse.Namespace) -> int:
    params: dict[str, Any] = {
        "rebuild": not args.no_rebuild,
        "force": args.force,
    }
    if args.documents:
        params["document_ids"] = args.documents
    if args.source_id:
        params["source_id"] = args.source_id
    if args.topic:
        params["topic"] = args.topic
    if args.collection_id:
        params["collection_id"] = args.collection_id
    if args.limit is not None:
        params["limit"] = args.limit
    return _knowledge(args, "knowledge.fetch", params)


def _cmd_knowledge_rebuild(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.rebuild", {"incremental": bool(args.incremental)})


def _cmd_knowledge_tombstone(args: argparse.Namespace) -> int:
    return _knowledge(
        args,
        "knowledge.tombstone",
        {
            "document_id": args.document_id,
            "reason": args.reason,
            "restore": bool(args.restore),
        },
    )


def _cmd_knowledge_verify(args: argparse.Namespace) -> int:
    return _knowledge(args, "knowledge.verify", {})


def _cmd_knowledge_unlock(args: argparse.Namespace) -> int:
    return _knowledge(
        args,
        "knowledge.unlock",
        {"reason": args.reason, "older_than_seconds": args.older_than},
    )


def _cmd_knowledge_bench(args: argparse.Namespace) -> int:
    sizes = []
    for value in args.synthetic.split(","):
        value = value.strip()
        if value:
            sizes.append(int(value))
    return _knowledge(
        args,
        "knowledge.bench",
        {
            "queries_path": args.queries,
            "repeats": args.repeats,
            "limit": args.limit,
            "synthetic_sizes": sizes,
        },
    )


def _cmd_knowledge_search(args: argparse.Namespace) -> int:
    params: dict[str, Any] = {"query": args.query, "limit": args.limit}
    if args.collection_id:
        params["collection_id"] = args.collection_id
    if args.topic:
        params["topic"] = args.topic
    if args.source_type:
        params["source_type"] = args.source_type
    if args.target_version:
        params["target_version"] = args.target_version
    if args.cursor:
        params["cursor"] = args.cursor
    return _knowledge(args, "knowledge.search", params)


def _cmd_knowledge_read(args: argparse.Namespace) -> int:
    return _knowledge(
        args,
        "knowledge.read",
        {
            "collection_id": args.collection_id,
            "chunk_id": args.chunk_id,
            "offset": args.offset,
            "max_chars": args.max_chars,
        },
    )


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        require_windows_platform()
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
