"""CLI parser and handlers for ``dftw compute`` job administration."""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from typing import Any

from ..core.errors import ErrorCode, WorkbenchError
from ..core.models import ResultEnvelope

_WATCH_INTERVAL_SECONDS = 300
_WATCH_TIMEOUT_MINUTES = 1440


def _add_watch_timing_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--interval-seconds", type=int, help=f"Refresh interval (default: {_WATCH_INTERVAL_SECONDS})")
    parser.add_argument("--timeout-minutes", type=int, help=f"Watch window (default: {_WATCH_TIMEOUT_MINUTES})")


def register_compute_parser(groups: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    compute = groups.add_parser("compute", help="Trusted local Slurm job administration")
    compute_commands = compute.add_subparsers(dest="compute_command", required=True)
    compute_init = compute_commands.add_parser("init", help="Create an exclusive compute.toml template")
    compute_init.set_defaults(func=_cmd_compute_init)
    compute_settings = compute_commands.add_parser("settings", help="Open the local server settings window")
    compute_settings.set_defaults(func=_cmd_compute_settings)
    compute_check = compute_commands.add_parser("check", help="Check a configured Slurm site without submitting")
    compute_check.add_argument("profile_id")
    compute_check.add_argument("input_set_id", nargs="?", help="Registered input set to include in the check")
    compute_check.set_defaults(func=_cmd_compute_check)
    compute_check_potcar = compute_commands.add_parser(
        "check-potcar", help="Read-only check of site POTCAR library aliases (metadata and SHA-256 only)"
    )
    compute_check_potcar.add_argument("profile_id")
    compute_check_potcar.add_argument("potcar_library_id")
    compute_check_potcar.add_argument(
        "--alias", dest="aliases", action="append", required=True, help="POTCAR alias directory name (repeatable)"
    )
    compute_check_potcar.set_defaults(func=_cmd_compute_check_potcar)
    compute_prepare_derived = compute_commands.add_parser(
        "prepare-derived", help="Create schema-4.0 compute plans from an archived derived_inputs workflow"
    )
    compute_prepare_derived.add_argument("workspace_id")
    compute_prepare_derived.add_argument("--task", required=True, dest="task_name")
    compute_prepare_derived.add_argument("--profile", required=True, dest="profile_id")
    compute_prepare_derived.add_argument("--potcar-library", required=True, dest="potcar_library_id")
    compute_prepare_derived.add_argument("--nodes", required=True, type=int)
    compute_prepare_derived.add_argument("--mpi-ranks", required=True, type=int)
    compute_prepare_derived.add_argument("--threads-per-rank", required=True, type=int)
    compute_prepare_derived.add_argument("--memory-mib-per-node", required=True, type=int)
    compute_prepare_derived.add_argument("--walltime-min", required=True, type=int)
    compute_prepare_derived.add_argument("--result-set", choices=("basic", "dos", "band"), default="basic")
    compute_prepare_derived.add_argument("--case-id", dest="case_ids", action="append", help="Select specific derived case IDs (repeatable)")
    compute_prepare_derived.set_defaults(func=_cmd_compute_prepare_derived)
    compute_reassign = compute_commands.add_parser(
        "reassign", help="Create a new unapproved plan bound to another site (or updated parameters) from a source run"
    )
    compute_reassign.add_argument("source_run_id", metavar="SOURCE_RUN_ID")
    compute_reassign.add_argument("--to-profile", required=True, dest="target_profile_id")
    compute_reassign.add_argument("--input-set", dest="input_set_id")
    compute_reassign.add_argument("--potcar-library", dest="potcar_library_id")
    compute_reassign.add_argument("--nodes", type=int)
    compute_reassign.add_argument("--mpi-ranks", type=int)
    compute_reassign.add_argument("--threads-per-rank", type=int)
    compute_reassign.add_argument("--memory-mib-per-node", type=int)
    compute_reassign.add_argument("--walltime-min", type=int)
    compute_reassign.add_argument("--result-set", choices=("basic", "dos", "band"))
    compute_reassign.add_argument("--reason")
    compute_reassign.add_argument("--check-site", action="store_true", help="Run read-only site check on target profile")
    compute_reassign.add_argument(
        "--check-potcar", action="store_true", help="Run read-only POTCAR alias check for schema-4.0 plans"
    )
    compute_reassign.add_argument(
        "--allow-active-source",
        action="store_true",
        help="Allow reassigning an active or unverified source run (never auto-cancels the old job)",
    )
    compute_reassign.set_defaults(func=_cmd_compute_reassign)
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


def _cmd_compute_init(args: argparse.Namespace) -> int:
    from ..compute_admin.config import create_compute_template
    from . import cli

    path = create_compute_template(cli._config(args).home)
    payload = {"ok": True, "path": str(path)}
    if args.as_json:
        print(cli._json_dump(payload))
    else:
        print(f"Created compute template: {path}")
    return 0


def _cmd_compute_settings(args: argparse.Namespace) -> int:
    from . import cli

    try:
        from .compute_settings import open_compute_settings
    except ImportError as exc:
        if exc.name not in {"tkinter", "_tkinter"}:
            raise
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The settings window needs Python with Tk support.") from None

    open_compute_settings(cli._config(args))
    return 0


def _cmd_compute_check(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    result = ComputeService(cli._config(args)).check(args.profile_id, args.input_set_id)
    if args.as_json:
        print(cli._json_dump(result))
    else:
        scope = result["input_set_id"] or "site checks only"
        print(f"Slurm site {result['profile_id']} / {scope}")
        for name, outcome in result["checks"].items():
            print(f"  {name}: {outcome}")
    return 0 if result["ok"] else 1


def _cmd_compute_check_potcar(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    result = ComputeService(cli._config(args)).check_potcar(
        args.profile_id, args.potcar_library_id, args.aliases
    )
    if args.as_json:
        print(cli._json_dump(result))
    else:
        print(f"POTCAR library {result['profile_id']} / {result['potcar_library_id']} (lib_ok={result['library_ok']})")
        for alias, info in result["aliases"].items():
            detail = info.get("titel") or info.get("reason") or ""
            print(f"  {alias}: {info['status']} {detail}".rstrip())
    return 0 if result["ok"] else 1


def _cmd_compute_prepare_derived(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    result = ComputeService(cli._config(args)).prepare_derived_plans(
        workspace_id=args.workspace_id,
        task_name=args.task_name,
        profile_id=args.profile_id,
        potcar_library_id=args.potcar_library_id,
        resources={
            "nodes": args.nodes,
            "mpi_ranks": args.mpi_ranks,
            "threads_per_rank": args.threads_per_rank,
            "memory_mib_per_node": args.memory_mib_per_node,
            "walltime_min": args.walltime_min,
        },
        result_set=args.result_set,
        case_ids=args.case_ids,
    )
    if args.as_json:
        print(cli._json_dump(result))
    else:
        print(f"Prepared {len(result['plans'])} schema-4.0 compute plan(s) for {result['task_name']}")
        for item in result["plans"]:
            print(f"  {item['case_id']}: run_id={item['run_id']} potcar={','.join(item['ordered_potcar_sequence'])}")
    return 0


def _cmd_compute_reassign(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    raw_resources = {
        "nodes": args.nodes,
        "mpi_ranks": args.mpi_ranks,
        "threads_per_rank": args.threads_per_rank,
        "memory_mib_per_node": args.memory_mib_per_node,
        "walltime_min": args.walltime_min,
    }
    resources_override = {key: value for key, value in raw_resources.items() if value is not None} or None
    result = ComputeService(cli._config(args)).reassign(
        args.source_run_id,
        target_profile_id=args.target_profile_id,
        input_set_id=args.input_set_id,
        potcar_library_id=args.potcar_library_id,
        resources=resources_override,
        result_set=args.result_set,
        reason=args.reason,
        allow_active_source=args.allow_active_source,
        check_site=args.check_site,
        check_potcar=args.check_potcar,
    )
    if args.as_json:
        print(cli._json_dump(result))
    else:
        print(f"Reassigned {result['source_run_id']} -> {result['run_id']}")
        print(
            f"  target: profile={result['profile_id']} input={result['input_set_id']} "
            f"schema={result['schema_version']} result_set={result['result_set']}"
        )
        print(f"  plan_path: {result['plan_path']} (sha256={result['plan_sha256']})")
        print(f"  script_path: {result['script_path']} (sha256={result['script_sha256']})")
        print(f"  config_digest: {result['config_digest']}")
        potcar_check = result.get("potcar_check")
        if isinstance(potcar_check, dict):
            print("  potcar_check:")
            for alias, info in potcar_check.get("aliases", {}).items():
                titel = info.get("titel") or ""
                sha = str(info.get("sha256") or "")
                print(f"    {alias}: {titel} ({sha[:12]})")
        print(f"  next_step: dftw compute approve {result['run_id']}")
        for warning in result["warnings"]:
            print(f"Warning: {warning}", file=sys.stderr)
    return 0


def _print_approval_preview(preview: dict[str, Any]) -> None:
    resources = preview["resources"]
    print("Compute approval preview", file=sys.stderr)
    print(f"  run_id: {preview['run_id']}", file=sys.stderr)
    print(f"  profile_id: {preview['profile_id']}", file=sys.stderr)
    print(f"  input_set_id: {preview['input_set_id']}", file=sys.stderr)
    reassigned = preview.get("reassigned_from")
    if isinstance(reassigned, dict):
        print(
            f"  reassigned_from: {reassigned['source_run_id']} "
            f"(profile={reassigned['source_profile_id']} "
            f"input={reassigned['source_input_set_id']} "
            f"state={reassigned['source_state']})",
            file=sys.stderr,
        )
        reason = preview.get("reassignment_reason")
        if reason is not None:
            print(f"  reassignment_reason: {reason}", file=sys.stderr)
        if reassigned.get("allow_active_source"):
            print(
                "  WARNING: source run may still be active or unverified and was NOT auto-cancelled.",
                file=sys.stderr,
            )
    derived = preview.get("derived_input")
    if isinstance(derived, dict):
        print(f"  derived_case: {derived['workspace_id']}/{derived['task_name']}/{derived['case_id']}", file=sys.stderr)
        print(f"  potcar_sequence: {', '.join(derived['ordered_potcar_sequence'])}", file=sys.stderr)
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
    from . import cli

    _require_interactive_stdin()
    service = ComputeService(cli._config(args))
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
        print(cli._json_dump(result))
    else:
        print(f"Approved {result['run_id']} at {result['approved_at']}")
        print(f"  script_sha256: {result['script_sha256']}")
    return 0


def _cmd_compute_submit(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    result = ComputeService(cli._config(args)).submit(args.run_id)
    if args.as_json:
        print(cli._json_dump(result))
    else:
        print(
            f"Submitted {result['run_id']} as job {result['job_id']} "
            f"(cluster: {result['cluster'] or 'default'})"
        )
    return 0


def _cmd_compute_sync(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    result = ComputeService(cli._config(args)).sync(args.run_id)
    if args.as_json:
        print(cli._json_dump(result))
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
        operation = "Slurm status query" if stage == "query" else "SSH result transfer"
        print(f"{prefix}{operation} failed. Retrying at the next scheduled interval.", file=sys.stderr, flush=True)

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
    from . import cli

    service = ComputeService(cli._config(args))
    options = _watch_options(args)
    if len(args.run_ids) > 1:
        summary = service.watch_many(args.run_ids, fetch_results=args.fetch, **options)
        if args.as_json:
            print(cli._json_dump(summary))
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
        print(cli._json_dump(result))
    elif result["outcome"] == "timeout":
        print("Watch window ended. Run watch again to resume following this job.")
    elif result["result"] is not None:
        _print_compute_results(result["result"])
    return 0


def _cmd_compute_fetch(args: argparse.Namespace) -> int:
    from ..compute_admin.service import ComputeService
    from . import cli

    result = ComputeService(cli._config(args)).fetch(args.run_id)
    if args.as_json:
        print(cli._json_dump(result))
    else:
        _print_compute_results(result)
    return 0


def _cmd_compute_list_scan_reports(args: argparse.Namespace) -> int:
    from ..compute_admin.scan_report import list_scan_reports
    from . import cli

    result = list_scan_reports(cli._config(args), after=args.after)
    if args.as_json:
        cli._print(result, as_json=True)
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
    from . import cli

    result = verify_scan_report(cli._config(args), args.name, verify_inputs=args.verify_inputs)
    if args.as_json:
        cli._print(result, as_json=True)
    else:
        archive_status = (f"Verified all {result['run_count']} input archives."
                          if args.verify_inputs else "Input archives not checked.")
        print(f"Scan report {result['report_path']} has {result['run_count']} runs with analysis "
              f"status {result['analysis_status']}. Verification covers report files. {archive_status}")
    return 0


def _cmd_compute_analyze_scan(args: argparse.Namespace) -> int:
    from ..compute_admin.scan import analyze_scan, watch_and_analyze_scan
    from . import cli

    if not args.watch and (args.interval_seconds is not None or args.timeout_minutes is not None):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Watch timing options require --watch.")
    params: dict[str, Any] = {
        "scan_type": args.scan_type,
        "energy_tolerance_mev_per_atom": args.energy_tolerance_mev_per_atom,
        "fit_lattice": args.fit_lattice,
    }
    if args.energy_quantity is not None:
        params["energy_quantity"] = args.energy_quantity
    config = cli._config(args)
    if not args.watch:
        analysis = analyze_scan(config, args.run_ids, params, report_name=args.report)
        return _print_scan_analysis(analysis, as_json=args.as_json, report_name=args.report)

    result = watch_and_analyze_scan(config, args.run_ids, params, report_name=args.report, **_watch_options(args))
    analysis = result.analysis
    if args.as_json:
        print(cli._json_dump({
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
    from . import cli

    exit_code = cli._print_call_result(analysis, as_json=as_json)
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
