"""Analyze verified Slurm results through a command-scoped workspace."""

from __future__ import annotations

import hashlib
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError
from ..core.models import ResultEnvelope, Status
from ..core.runtime import Runtime
from ..core.security import resolve_within
from ..core.workspace import Workspace, WorkspaceRegistry
from .ledger import utc_now
from .paths import require_allowed_result, staging_root
from .plans import RUN_ID_PATTERN
from .scan_report import check_report_destination, publish_scan_report
from .service import ComputeService, require_completed_result, scan_archive_projection

_COMMAND = "convergence.analyze"
_WORKSPACE_ID = "compute-results"
_COPY_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class WatchedScan:
    watch: dict[str, Any]
    analysis: ResultEnvelope | None = None
    error: WorkbenchError | None = None


def analyze_scan(
    config: Config, run_ids: list[str], params: dict[str, Any], *, report_name: str | None = None,
) -> ResultEnvelope:
    """Verify the requested archives locally and call the existing scientific tool."""
    with _prepare_scan(config, run_ids, params, report_name) as (runtime, arguments, root):
        return _analyze_archives(ComputeService(config), run_ids, runtime, arguments, root, report_name)


def watch_and_analyze_scan(
    config: Config,
    run_ids: list[str],
    params: dict[str, Any],
    *,
    interval_seconds: int,
    timeout_minutes: int,
    on_observation: Callable[[dict[str, Any], dict[str, Any] | None], None],
    on_retry: Callable[[str, str], None],
    report_name: str | None = None,
) -> WatchedScan:
    """Watch submitted runs, fetch their results, and analyze the full set."""
    watch = None
    try:
        with _prepare_scan(config, run_ids, params, report_name) as (runtime, arguments, root):
            if arguments.get("fit_lattice") and arguments["scan_type"] != "lattice":
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "fit_lattice is only valid for scan_type='lattice'.")
            for run_id in run_ids:
                require_allowed_result(config, run_id)
            service = ComputeService(config)
            watch = service.watch_many(
                run_ids,
                interval_seconds=interval_seconds,
                timeout_minutes=timeout_minutes,
                fetch_results=True,
                on_observation=on_observation,
                on_retry=on_retry,
            )
            if watch["outcome"] != "terminal":
                return WatchedScan(watch)
            for run in watch["runs"]:
                require_completed_result(run["result"], run["run_id"])
            return WatchedScan(watch, _analyze_archives(service, run_ids, runtime, arguments, root, report_name))
    except WorkbenchError as exc:
        if watch is None:
            raise
        return WatchedScan(watch, error=exc)


@contextmanager
def _prepare_scan(
    config: Config, run_ids: list[str], params: dict[str, Any], report_name: str | None,
) -> Iterator[tuple[Runtime, dict[str, Any], Path]]:
    if any(re.fullmatch(RUN_ID_PATTERN, run_id) is None for run_id in run_ids):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Each run ID must be 32 lowercase hexadecimal characters.")
    if len(set(run_ids)) != len(run_ids):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Run IDs must be distinct.")
    if "convergence" not in config.enabled_plugins:
        raise WorkbenchError(ErrorCode.PLUGIN_DISABLED, "Enable the convergence plugin to analyze a scan.")
    if report_name is not None:
        check_report_destination(config.security.output_root, report_name)

    try:
        with tempfile.TemporaryDirectory(prefix="scan-", dir=staging_root(config.security.output_root)) as scratch:
            root = Path(scratch)
            workspace = Workspace(_WORKSPACE_ID, "Verified Slurm results", root, utc_now())
            runtime = Runtime(config, workspace_registry=WorkspaceRegistry(config, snapshot=(workspace,)))
            runtime.registry.get_command(_COMMAND)
            arguments = runtime.registry.validate_arguments(
                _COMMAND, {**params, "workspace_id": _WORKSPACE_ID, "calculation_paths": run_ids}
            )
            yield runtime, arguments, root
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not prepare or clean up scan inputs.") from None


def _analyze_archives(
    service: ComputeService,
    run_ids: list[str],
    runtime: Runtime,
    arguments: dict[str, Any],
    root: Path,
    report_name: str | None,
) -> ResultEnvelope:
    archives = []
    for run_id in run_ids:
        try:
            archives.append(_stage_run(service, run_id, root / run_id))
        except WorkbenchError as exc:
            raise WorkbenchError(exc.code, exc.message, details={**exc.details, "run_id": run_id}) from None
        except OSError:
            raise WorkbenchError(
                ErrorCode.CONFIG_WRITE_FAILED, "Could not stage the published result for scan analysis.",
                details={"run_id": run_id},
            ) from None
    analysis = runtime.call(_COMMAND, arguments)
    if report_name is not None and analysis.status in {Status.OK, Status.PARTIAL, Status.UNKNOWN}:
        publish_scan_report(service.config.security.output_root, report_name, root / "report", analysis, archives, arguments)
    return analysis


def _stage_run(service: ComputeService, run_id: str, destination: Path) -> dict[str, Any]:
    security = service.config.security
    summary = service.verify_scan_input(run_id)
    archive = scan_archive_projection(summary)
    destination.mkdir()
    files = archive["files"]
    for item in files:
        name = item["name"]
        path = resolve_within(
            security.output_root, f"{summary['result_path']}/{name}",
            must_be_file=True, max_file_size_bytes=security.max_file_size_bytes,
        )
        _copy_verified(path, destination / name, size=item["size_bytes"], sha256=item["sha256"])
    return archive


def _copy_verified(source: Path, destination: Path, *, size: int, sha256: str) -> None:
    """Bind the staged bytes to the verified manifest without buffering a file."""
    changed = "A published result file changed during scan preparation."
    digest = hashlib.sha256()
    remaining = size
    with source.open("rb") as reader, destination.open("xb") as writer:
        while chunk := reader.read(min(_COPY_CHUNK_BYTES, remaining + 1)):
            remaining -= len(chunk)
            if remaining < 0:
                raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, changed)
            digest.update(chunk)
            writer.write(chunk)
    if remaining or digest.hexdigest() != sha256:
        raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, changed)
