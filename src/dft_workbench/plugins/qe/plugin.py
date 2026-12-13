"""Public read-only commands for the Quantum ESPRESSO engine."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from itertools import accumulate, islice

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from ...core.registry import CommandRegistry
from .pwscf import Run, parse
from .reader import read_output
from .records import FORCE_EV_A, Forces


def _read(context: PluginContext, params: dict) -> tuple[Run, dict]:
    target = params.get("target_pressure_kbar")
    run, identity = read_output(context, params, lambda reader: parse(reader, target))
    if target is not None and (not run.limits or run.limits["cell_pressure_kbar"] is None):
        raise WorkbenchError(
            ErrorCode.ARGUMENT_INVALID, "The target pressure requires a printed variable-cell BFGS criterion.",
        )
    return run, identity


class _Rows(Sequence[dict]):
    """Only materialize selected records, even when a late page is requested."""

    def __init__(self, run: Run, view: str):
        self.run = run
        self.iterations = view == "iterations"
        self._ends = list(accumulate(len(c.iterations) for c in run.cycles)) if self.iterations else []

    def __len__(self) -> int:
        return self.run.iterations if self.iterations else len(self.run.cycles)

    def _range(self, start: int, stop: int) -> Iterator[dict]:
        if not self.iterations:
            for cycle in self.run.cycles[start:stop]:
                yield cycle.row()
            return
        if start >= stop or not self.run.cycles:
            return
        cycle_idx = bisect_right(self._ends, start)
        prev_end = self._ends[cycle_idx - 1] if cycle_idx > 0 else 0
        local_start = start - prev_end
        remaining = stop - start
        for cycle in self.run.cycles[cycle_idx:]:
            steps = cycle.iterations
            take_end = min(len(steps), local_start + remaining)
            for step in steps[local_start:take_end]:
                yield step.row(cycle.index)
            remaining -= max(0, take_end - local_start)
            if remaining <= 0:
                return
            local_start = 0

    def __getitem__(self, item: slice | int) -> list[dict] | dict:
        if isinstance(item, slice):
            start, stop, step = item.indices(len(self))
            if step < 0:
                return [self[i] for i in range(start, stop, step)]
            return list(islice(self._range(start, stop), 0, None, step))
        index = item + len(self) if item < 0 else item
        if not 0 <= index < len(self):
            raise IndexError(item)
        return next(self._range(index, index + 1))


class _ForceRows(Sequence[dict]):
    """Lazy atomic-force row adapter so only requested page items materialize."""

    def __init__(self, forces: Forces):
        self.atoms = forces.atoms

    def __len__(self) -> int:
        return len(self.atoms)

    def _row(self, index: int) -> dict:
        kind, x, y, z = self.atoms[index]
        return {
            "site_index": index + 1,
            "type_index": kind,
            "force_Ry_per_bohr": [x, y, z],
            "force_eV_per_A": [v * FORCE_EV_A for v in (x, y, z)],
            "norm_eV_per_A": math.hypot(x, y, z) * FORCE_EV_A,
        }

    def __getitem__(self, item: slice | int) -> list[dict] | dict:
        if isinstance(item, slice):
            return [self._row(i) for i in range(*item.indices(len(self.atoms)))]
        index = item + len(self.atoms) if item < 0 else item
        if not 0 <= index < len(self.atoms):
            raise IndexError(item)
        return self._row(index)


def inspect_calculation(context: PluginContext, params: dict) -> ResultEnvelope:
    run, identity = _read(context, params)
    return ResultEnvelope(
        command="qe.inspect_calculation", status=run.status(), data=run.summary(identity), warnings=run.warnings(),
    ).model_copy(deep=True)


def read_scf(context: PluginContext, params: dict) -> ResultEnvelope:
    run, identity = _read(context, params)
    data = {**run.metadata(identity), "layout_version": "qe-scf-1", "view": params["view"]}
    rows = _Rows(run, params["view"])
    return paged_result("qe.read_scf", params, data, rows, status=run.status(), warnings=run.warnings())


def read_forces(context: PluginContext, params: dict) -> ResultEnvelope:
    run, identity = _read(context, params)
    selected = params.get("cycle_index", len(run.cycles))
    if selected > len(run.cycles):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Cycle index exceeds the observed SCF cycle count.")
    cycle = run.cycles[selected - 1] if selected else None
    metadata = {
        **run.metadata(identity),
        "layout_version": "qe-forces-1",
        "cycle_index": selected or None,
        "cycle_electronic": cycle.electronic if cycle else None,
        "force_summary": None,
    }
    rows: Sequence[dict] = ()
    warnings = run.warnings()
    if cycle and cycle.electronic == "converged" and cycle.total is not None and cycle.forces:
        rows = _ForceRows(cycle.forces)
        metadata["force_summary"] = cycle.forces.summary()
    else:
        warnings.append("No complete force block with a converged electronic total for the selected cycle.")
    return paged_result(
        "qe.read_forces", params, metadata, rows, status=run.status() if rows else Status.UNKNOWN, warnings=warnings,
    )


def register(registry: CommandRegistry, context: PluginContext) -> None:
    registry.command("qe.inspect_calculation", inspect_calculation, description="Inspect a PWSCF calculation.")
    registry.command("qe.read_scf", read_scf, description="Read PWSCF cycles or electronic iterations.")
    registry.command("qe.read_forces", read_forces, description="Read a selected PWSCF force block.")
    context.log("qe_plugin_loaded")
