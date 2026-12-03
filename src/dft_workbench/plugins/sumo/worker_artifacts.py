"""Validate output budgets and read back operation artifacts."""

from __future__ import annotations

from pathlib import Path

from .artifact_validation import validate_artifacts
from .diagnostics import is_artifact_readback_reason
from .worker_input_validation import MAX_OUTPUT_BYTES, OperationFailure

MAX_FILES = 100


def _visible_outputs(output: Path, *, reject_links: bool = False) -> list[Path]:
    files = []
    for item in output.rglob("*"):
        if item.is_symlink():
            if reject_links:
                raise OperationFailure("PLOT_VERIFICATION_FAILED", "output_symlink_denied")
            continue
        if item.name in {".request.json", ".result.json"} or any(
            part in {".inputs", ".mpl", ".tmp"} for part in item.relative_to(output).parts
        ):
            continue
        if item.is_file():
            files.append(item)
    return files


def _readback(operation: str, output: Path, parameters=None) -> dict:
    files = {path.relative_to(output).as_posix(): path for path in _visible_outputs(output, reject_links=True)}
    if len(files) > MAX_FILES or sum(path.stat().st_size for path in files.values()) > MAX_OUTPUT_BYTES:
        raise OperationFailure("PLOT_VERIFICATION_FAILED", "output_budget_exceeded")
    try:
        return validate_artifacts(operation, files, parameters, require_validation=False)
    except (ValueError, TypeError, KeyError, OSError) as exc:
        reason = "artifact_readback_failed"
        if type(exc) is ValueError and exc.args and is_artifact_readback_reason(exc.args[0]):
            reason = exc.args[0]
        raise OperationFailure("PLOT_VERIFICATION_FAILED", reason) from None
