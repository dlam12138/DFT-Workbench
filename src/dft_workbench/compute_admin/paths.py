"""Path helpers for compute plans, staging, and published results.

All compute artifacts live below ``security.output_root/compute_jobs``. The
helpers here re-canonicalize every target, reject link components, and keep the
artifact directory separate from the private ledger in ``Config.home``.
"""

from __future__ import annotations

from pathlib import Path

from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError
from ..core.security import canonical_path, is_within

COMPUTE_DIR = "compute_jobs"
PLANS_DIR = "plans"
STAGING_DIR = "staging"
RESULTS_DIR = "results"
SCAN_REPORTS_DIR = "scan_reports"


def is_link_like(path: Path) -> bool:
    """True for a symbolic link or junction, including a dangling link."""
    try:
        if path.is_symlink():
            return True
        return bool(getattr(path, "is_junction", lambda: False)())
    except OSError:
        return True


def reject_link_chain(root: Path, candidate: Path) -> None:
    """Reject an existing symlink or junction below ``root``."""
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Compute output path escapes the output root.") from None
    current = root
    for part in relative.parts:
        current = current / part
        if is_link_like(current):
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Compute output paths must not use links.")


def output_directory(output_root: Path, *parts: str, create: bool = True) -> Path:
    """Return a canonical directory below ``output_root`` without link escapes.

    ``create=False`` is a read-only lookup: it creates neither the output root
    nor the target and is safe for status queries against a missing workspace.
    """
    if not parts or any(not isinstance(part, str) or not part or part in {".", ".."} for part in parts):
        raise WorkbenchError(ErrorCode.PATH_INVALID, "Invalid compute output path component.")
    root = canonical_path(output_root)
    if create:
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create the output root.") from None
    target = root.joinpath(*parts)
    reject_link_chain(root, target)
    resolved = canonical_path(target)
    if not is_within(root, resolved):
        raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Compute output path escapes the output root.")
    if create:
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not create a compute output directory.") from None
    return resolved


def plans_root(output_root: Path, *, create: bool = True) -> Path:
    return output_directory(output_root, COMPUTE_DIR, PLANS_DIR, create=create)


def staging_root(output_root: Path) -> Path:
    return output_directory(output_root, COMPUTE_DIR, STAGING_DIR)


def results_root(output_root: Path, *, create: bool = True) -> Path:
    return output_directory(output_root, COMPUTE_DIR, RESULTS_DIR, create=create)


def plan_relative_path(run_id: str, name: str) -> str:
    return f"{COMPUTE_DIR}/{PLANS_DIR}/{run_id}/{name}"


def result_relative_path(run_id: str, name: str | None = None) -> str:
    base = f"{COMPUTE_DIR}/{RESULTS_DIR}/{run_id}"
    return f"{base}/{name}" if name else base


def scan_report_relative_path(name: str) -> str:
    return f"{COMPUTE_DIR}/{SCAN_REPORTS_DIR}/{name}"


def require_allowed_result(config: Config, run_id: str) -> None:
    security = config.security
    source = security.output_root / result_relative_path(run_id)
    if security.allowed_roots and not any(is_within(root, source) for root in security.allowed_roots):
        raise WorkbenchError(
            ErrorCode.PATH_OUTSIDE_WORKSPACE, "The published result is outside allowed roots.",
            details={"run_id": run_id},
        )
