"""Fixed-file VASP tables shared only by public pages within one top-level call."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from .parser.electronic_common import BoundedLineReader, CallBudget, invalid, verify_cached_file
from .services import VaspService

_FILES = {"vibrations": "OUTCAR", "xdatcar": "XDATCAR", "bader": "ACF.dat", "ionic_frames": "OUTCAR"}


def read_table[T](
    context: PluginContext,
    params: dict,
    view: Literal["vibrations", "xdatcar", "bader", "ionic_frames"],
    max_bytes: int,
    parse: Callable[[BoundedLineReader, str], T],
    *,
    variant: str = "default",
) -> T:
    """Resolve the fixed source on every page and consume its full bytes on the first."""
    name = _FILES[view]
    workspace = params["workspace_id"]
    root = context.workspaces.get(workspace).root
    base = context.workspaces.resolve(
        workspace, params["calculation_path"], must_exist=True, must_be_dir=True, allow_root=True,
    )
    path = VaspService(context)._calculation_file(workspace, root, base, name, report_metadata_errors=True)
    if not path:
        raise invalid("source_missing", f"A readable {name} is required.")
    relative = path.relative_to(root).as_posix()
    cache = context.temporary_storage
    key = f"table:{view}"
    cached = cache.get(key)
    if cached and cached["selection"] == (workspace, relative, variant):
        verify_cached_file(path, cached)
        return cached["table"]
    budget = CallBudget(min(max_bytes, context.config.security.max_file_size_bytes))
    try:
        with BoundedLineReader(path, budget, relative) as reader:
            result = parse(reader, relative)
            if reader.byte_count != reader.before[0]:
                raise invalid("source_changed", f"Could not verify every byte of {name}.")
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, f"Could not read {name}.") from None
    cache[key] = {"selection": (workspace, relative, variant), "stat": reader.before, "table": result}
    return result
