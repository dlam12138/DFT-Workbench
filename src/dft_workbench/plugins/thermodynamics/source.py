"""Consume complete, consecutive pages from the public VASP vibration command."""

from __future__ import annotations

import math
import re

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import Status
from ...core.pagination import collect_pages

_READER = "vasp.read_vibrations"
_SHA256_RE = re.compile("[0-9a-f]{64}")


def _bad_page() -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, "VASP mode pages are incomplete or inconsistent.")


def _number(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _valid_rigid(rigid: object) -> bool:
    if rigid is None:
        return True
    if not isinstance(rigid, dict) or type(rigid.get("rotation_rank")) is not int:
        return False
    rank = rigid["rotation_rank"]
    if rank not in (0, 2, 3) or not _number(rigid.get("mass_u")) or not 0 < rigid["mass_u"] <= 1024 * 1e5:
        return False
    if any(not _number(rigid.get(k)) or rigid[k] < 0 for k in ("translation_coverage_error", "rigid_coverage_error")):
        return False
    if rank:
        moment = rigid.get("linear_moment_u_A2" if rank == 2 else "moment_product_u3_A6")
        if not _number(moment) or not 1e-50 < moment < 1e80:
            return False
    return True


def _valid_mass_evidence(page: dict, *, allow_defaults: bool) -> bool:
    evidence = page.get("mass_evidence")
    if not isinstance(evidence, dict) or set(evidence) != {
        "source", "ions_per_type", "species_masses_u", "defaults_available",
    }:
        return False
    source = evidence["source"]
    counts, masses = evidence["ions_per_type"], evidence["species_masses_u"]
    available = evidence["defaults_available"]
    if type(available) is not bool or (available and not counts):
        return False
    if counts is not None and (
        not isinstance(counts, list) or not 1 <= len(counts) <= 1024
        or any(type(n) is not int or not 1 <= n <= 1024 for n in counts)
        or sum(counts) != page["atom_count"]
    ):
        return False
    rigid = page.get("rigid_motion")
    if source == "unavailable":
        return rigid is None and masses is None and not (available and allow_defaults)
    if source != "outcar_summary" and not (source == "assumed_potential_defaults" and allow_defaults and available):
        return False
    if (
        not rigid or not counts or not isinstance(masses, list) or len(masses) != len(counts)
        or any(not _number(m) or not 0 < m <= 1e5 for m in masses)
    ):
        return False
    return math.isclose(math.sumprod(masses, counts), rigid["mass_u"], rel_tol=1e-12)


def read_modes(context: PluginContext, params: dict) -> tuple[dict, list[dict]]:
    args = {key: params[key] for key in ("workspace_id", "calculation_path")}
    args["assume_default_masses"] = params.get("assume_default_masses", False)
    modes, first = collect_pages(
        context,
        _READER,
        args,
        limit=256,
        allowed_statuses=(Status.OK, Status.PARTIAL),
        allow_warnings=True,
        max_rows=3072,
        require_non_empty=True,
        page_error=lambda _reason: _bad_page(),
        changed_error=_bad_page,
    )
    metadata = first.header
    total = first.total_rows
    atoms = metadata.get("atom_count")
    files = metadata.get("source_files")
    if (
        metadata.get("layout_version") != "vibrations-1"
        or type(atoms) is not int or not 1 <= total <= 3 * atoms <= 3072
        or not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
        or files[0].get("role") != "OUTCAR" or not _SHA256_RE.fullmatch(str(files[0].get("sha256")))
        or metadata.get("mode_scope") != ("full_3N" if total == 3 * atoms else "reported_subspace")
        or not _valid_rigid(metadata.get("rigid_motion"))
        or not _valid_mass_evidence(metadata, allow_defaults=args["assume_default_masses"])
        or not isinstance(metadata.get("diagnostics"), list)
        or any(d not in ("nelm_reached", "unreliable_forces") for d in metadata["diagnostics"])
        or type(metadata.get("completed")) is not bool
    ):
        raise _bad_page()
    for idx, row in enumerate(modes, start=1):
        if (
            not isinstance(row, dict) or type(row.get("mode_index")) is not int
            or row["mode_index"] != idx
            or row.get("kind") not in ("real", "imaginary")
            or not _number(row.get("energy_meV")) or (row["energy_meV"] != 0 and not 1e-30 <= row["energy_meV"] <= 1e8)
        ):
            raise _bad_page()
        for key in ("translation_fraction", "rigid_motion_fraction"):
            value = row.get(key)
            if (value is None) != (metadata.get("rigid_motion") is None):
                raise _bad_page()
            if value is not None and (not _number(value) or not 0 <= value <= 1):
                raise _bad_page()
    if (
        metadata.get("imaginary_count") != sum(r["kind"] == "imaginary" for r in modes)
        or metadata.get("zero_energy_count") != sum(r["energy_meV"] == 0 for r in modes)
    ):
        raise _bad_page()
    return metadata, modes
