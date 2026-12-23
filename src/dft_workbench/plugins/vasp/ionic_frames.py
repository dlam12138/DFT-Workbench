"""Bounded read-only OUTCAR ionic-frame reader for MLIP audit and curation workflows."""

from __future__ import annotations

import math
import re
from array import array
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import paged_result
from .comparison_evidence import SUPPORTED_VASP_VERSIONS
from .elements import _ELEMENT_SYMBOLS
from .parser.electronic_common import MAX_IONS, BoundedLineReader, invalid, positive_integer
from .parser.outcar import (
    _EDIFF_RE,
    _ENERGY_RE,
    _FORCE_STRESS_INVALID,
    _FREE_ENERGY_SECTION_RE,
    _IONIC_REPORT_RE,
    _IONS_PER_TYPE_RE,
    _ITERATION_STEP_RE,
    _MAGNETIC_NUMBER_RE,
    _NELM_RE,
    _NONFINITE_TOKEN_RE,
    _POTCAR_VRHFIN_LINE_RE,
    _POTCAR_VRHFIN_RE,
    _SIGMA_ZERO_ONLY_RE,
    _STRESS_LINE_RE,
    _STRESS_RE,
    _WITHOUT_ENTROPY_ONLY_RE,
    _WITHOUT_ENTROPY_RE,
    OutcarMagnetization,
    _version_headers,
)
from .table_reader import read_table

COMMAND = "vasp.read_ionic_frames"
_MAX_BYTES = 128 * 1024 * 1024
_MAX_FRAMES = 16_384
_MAX_SITE_RECORDS = 512_000
_BLOCK_SIZE = 128

_NIONS_RE = re.compile(r"\bNIONS\s*=\s*(\S+)", re.ASCII)
_ISPIN_RE = re.compile(r"^[ \t]*ISPIN[ \t]*=[ \t]*([12])(?=[ \t;]|$)", re.IGNORECASE | re.ASCII)
_LATTICE_HEADER_RE = re.compile(r"direct\s+lattice\s+vectors\s+reciprocal\s+lattice\s+vectors", re.IGNORECASE)
_TOTEN_LABEL_RE = re.compile(r"free\s+energy\s+TOTEN\s*=", re.IGNORECASE)
_WITHOUT_LABEL_RE = re.compile(r"energy\s+without\s+entropy\s*=", re.IGNORECASE)
_SIGMA_LABEL_RE = re.compile(r"energy\s*\(sigma->0\)\s*=", re.IGNORECASE)
_TIMING_RE = re.compile(r"^[ \t-]*general\s+timing\s+and\s+accounting\b", re.IGNORECASE)
_ACCURACY_RE = re.compile(r"^[ \t-]*reached\s+required\s+accuracy\b", re.IGNORECASE)


@dataclass(frozen=True)
class IonicFrame:
    frame_index: int
    ionic_step: int | None
    scf_steps: int
    electronic_converged: bool | None
    lattice_A: list[list[float]] | None
    volume_A3: float | None
    free_energy_TOTEN_eV: float | None
    energy_without_entropy_eV: float | None
    energy_sigma_to_zero_eV: float | None
    stress_kbar: list[float] | None
    total_magnetization_muB: float | None
    total_magnetization_vector_muB: list[float] | None
    number_of_electron: float | None
    positions: array | None
    forces: array | None
    max_force_eV_per_A: float | None
    rms_force_eV_per_A: float | None
    force_valid: bool
    stress_valid: bool
    dirty_reasons: tuple[str, ...]


@dataclass
class _StepAccumulator:
    ionic_step: int | None = None
    scf_steps: int = 0
    electronic_converged: bool | None = None
    lattice_A: list[list[float]] | None = None
    volume_A3: float | None = None
    free_energy_TOTEN_eV: float | None = None
    energy_without_entropy_eV: float | None = None
    energy_sigma_to_zero_eV: float | None = None
    energy_overflow: bool = False
    stress_kbar: list[float] | None = None
    stress_overflow: bool = False
    positions: array | None = None
    forces: array | None = None
    max_force_eV_per_A: float | None = None
    rms_force_eV_per_A: float | None = None
    force_block_seen: bool = False
    force_block_ok: bool = False
    force_overflow: bool = False
    force_count_mismatch: bool = False
    free_energy_seen: bool = False
    mag_result: dict[str, Any] | None = None
    has_payload: bool = field(default=False)


def _finite_float(token: str) -> float | None:
    if len(token) > 64 or "*" in token or _NONFINITE_TOKEN_RE.search(token) is not None:
        return None
    try:
        value = float(token)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _parse_lattice_block(reader: BoundedLineReader) -> tuple[list[list[float]] | None, float | None]:
    rows: list[list[float]] = []
    for _ in range(3):
        item = reader.readline()
        if item is None:
            return None, None
        line = item[2]
        if "*" in line or _NONFINITE_TOKEN_RE.search(line) is not None:
            return None, None
        tokens = _MAGNETIC_NUMBER_RE.findall(line)
        if len(tokens) < 3:
            return None, None
        vals = [_finite_float(tokens[i]) for i in range(3)]
        if any(v is None for v in vals):
            return None, None
        rows.append([float(v) for v in vals if v is not None])
    reader.count_numbers(9)
    a, b, c = rows
    norms = [math.hypot(*v) for v in rows]
    if any(n < 1e-6 or n > 1e6 for n in norms):
        return None, None
    det = math.fsum(
        a[i] * (b[(i + 1) % 3] * c[(i + 2) % 3] - b[(i + 2) % 3] * c[(i + 1) % 3])
        for i in range(3)
    )
    if not math.isfinite(det) or abs(det) <= max(1e-24, 1e-9 * math.prod(norms)):
        return None, None
    return rows, abs(det)


def _compute_dirty_reasons(
    *,
    force_stress_valid: bool,
    force_block_seen: bool,
    force_overflow: bool,
    force_count_mismatch: bool,
    stress_overflow: bool,
    energy_overflow: bool,
    toten: float | None,
    without: float | None,
    sigma0: float | None,
    electronic_converged: bool | None,
    lattice_A: list[list[float]] | None,
    species_verified: bool,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if not force_stress_valid:
        reasons.append("force_stress_invalidated")
    if force_overflow:
        reasons.append("force_block_overflow")
    if force_count_mismatch:
        reasons.append("force_atom_count_mismatch")
    if not force_block_seen:
        reasons.append("force_block_missing")
    if stress_overflow:
        reasons.append("stress_overflow")
    if energy_overflow or any(val is None for val in (toten, without, sigma0)):
        reasons.append("energy_missing_or_overflow")
    if electronic_converged is False:
        reasons.append("electronic_not_converged")
    elif electronic_converged is None:
        reasons.append("electronic_convergence_unknown")
    if lattice_A is None:
        reasons.append("lattice_missing_or_invalid")
    if not species_verified:
        reasons.append("species_unverified")
    return tuple(reasons)


def _finalize_frame(
    step: _StepAccumulator,
    *,
    frame_index: int,
    fallback_lattice: list[list[float]] | None,
    fallback_volume: float | None,
    force_stress_valid: bool,
    species_verified: bool,
    mag_result: dict[str, Any] | None,
) -> IonicFrame:
    lattice = step.lattice_A if step.lattice_A is not None else fallback_lattice
    volume = step.volume_A3 if step.lattice_A is not None else fallback_volume
    force_valid = (
        force_stress_valid
        and step.force_block_ok
        and not step.force_overflow
        and not step.force_count_mismatch
    )
    stress_valid = force_stress_valid and step.stress_kbar is not None and not step.stress_overflow
    mag = step.mag_result if step.mag_result is not None else mag_result
    reasons = _compute_dirty_reasons(
        force_stress_valid=force_stress_valid,
        force_block_seen=step.force_block_seen,
        force_overflow=step.force_overflow,
        force_count_mismatch=step.force_count_mismatch,
        stress_overflow=step.stress_overflow,
        energy_overflow=step.energy_overflow,
        toten=step.free_energy_TOTEN_eV,
        without=step.energy_without_entropy_eV,
        sigma0=step.energy_sigma_to_zero_eV,
        electronic_converged=step.electronic_converged,
        lattice_A=lattice,
        species_verified=species_verified,
    )
    return IonicFrame(
        frame_index=frame_index,
        ionic_step=step.ionic_step,
        scf_steps=step.scf_steps,
        electronic_converged=step.electronic_converged,
        lattice_A=lattice,
        volume_A3=volume,
        free_energy_TOTEN_eV=step.free_energy_TOTEN_eV,
        energy_without_entropy_eV=step.energy_without_entropy_eV,
        energy_sigma_to_zero_eV=step.energy_sigma_to_zero_eV,
        stress_kbar=list(step.stress_kbar) if stress_valid and step.stress_kbar is not None else None,
        total_magnetization_muB=mag.get("total_magnetization_muB") if mag else None,
        total_magnetization_vector_muB=(
            list(mag["total_magnetization_vector_muB"])
            if mag and mag.get("total_magnetization_vector_muB") is not None
            else None
        ),
        number_of_electron=mag.get("number_of_electron") if mag else None,
        positions=step.positions if force_valid else None,
        forces=step.forces if force_valid else None,
        max_force_eV_per_A=step.max_force_eV_per_A if force_valid else None,
        rms_force_eV_per_A=step.rms_force_eV_per_A if force_valid else None,
        force_valid=force_valid,
        stress_valid=stress_valid,
        dirty_reasons=reasons,
    )


def _parse(reader: BoundedLineReader, relative: str) -> tuple[dict[str, Any], tuple[str, ...] | None, list[IonicFrame]]:
    header_count = 0
    vasp_version: str | None = None
    vasp_version_status = "missing"
    nions: int | None = None
    nsw: int | None = None
    ibrion: int | None = None
    ispin: int | None = None
    in_preamble = True
    vrhfin_elements: list[str] = []
    vrhfin_malformed = False
    ions_per_type: list[int] | None = None
    ions_per_type_conflict = False

    last_valid_lattice: list[list[float]] | None = None
    last_valid_volume: float | None = None
    force_stress_valid = True
    reached_accuracy = False
    run_completed = False

    magnetization = OutcarMagnetization()
    active_step: _StepAccumulator | None = None
    frames: list[IonicFrame] = []

    force_state = 0  # 0=idle, 1=awaiting opening dashes, 2=reading atom rows
    force_atom_count = 0
    force_max_sq = 0.0
    force_sum_sq = 0.0
    force_corrupted = False
    pos_buf = array("d")
    frc_buf = array("d")

    in_free_energy = False

    def ensure_step() -> _StepAccumulator:
        nonlocal active_step
        if active_step is None:
            active_step = _StepAccumulator()
        return active_step

    def close_force_block() -> None:
        nonlocal force_state, force_atom_count, force_max_sq, force_sum_sq, force_corrupted, pos_buf, frc_buf
        step = ensure_step()
        step.force_block_seen = True
        step.has_payload = True
        if force_corrupted:
            step.force_overflow = True
            step.force_block_ok = False
        elif nions is not None and force_atom_count != nions:
            step.force_count_mismatch = True
            step.force_block_ok = False
        elif force_atom_count == 0:
            step.force_overflow = True
            step.force_block_ok = False
        else:
            step.positions = pos_buf
            step.forces = frc_buf
            step.max_force_eV_per_A = math.sqrt(force_max_sq)
            step.rms_force_eV_per_A = math.sqrt(force_sum_sq / force_atom_count)
            step.force_block_ok = True
        force_state = 0
        force_atom_count = 0
        force_max_sq = 0.0
        force_sum_sq = 0.0
        force_corrupted = False
        pos_buf = array("d")
        frc_buf = array("d")

    def finalize_active() -> None:
        nonlocal active_step, in_free_energy
        if force_state == 2:
            close_force_block()
        if active_step is None or not active_step.has_payload:
            active_step = None
            in_free_energy = False
            return
        if len(frames) >= _MAX_FRAMES:
            raise invalid("record_limit", "OUTCAR exceeds the ionic frame limit.")
        if nions is not None and (len(frames) + 1) * nions > _MAX_SITE_RECORDS:
            raise invalid("record_limit", "OUTCAR exceeds the total atom-step record limit.")
        frames.append(
            _finalize_frame(
                active_step,
                frame_index=len(frames) + 1,
                fallback_lattice=last_valid_lattice,
                fallback_volume=last_valid_volume,
                force_stress_valid=force_stress_valid,
                species_verified=True,  # resolved uniformly in post-pass once preamble completes
                mag_result=magnetization.result(),
            )
        )
        active_step = None
        in_free_energy = False

    while (item := reader.readline()) is not None:
        _lineno, raw_bytes, line = item
        low = line.lower()

        # Run-header check (concatenate guard)
        if "vasp." in low:
            for _off, token in _version_headers(raw_bytes):
                header_count += 1
                if header_count > 1:
                    raise invalid(
                        "frames_multiple_runs",
                        "Separate concatenated VASP runs before reading ionic frames.",
                    )
                if token is None:
                    vasp_version = None
                    vasp_version_status = "unrecognized"
                else:
                    vasp_version = token
                    vasp_version_status = "observed_supported" if token in SUPPORTED_VASP_VERSIONS else "unsupported"

        # Active force-table row handling takes priority until closing dashes.
        if force_state == 1:
            if line.lstrip().startswith("---"):
                force_state = 2
            continue
        if force_state == 2:
            stripped = line.strip()
            if stripped.startswith("---"):
                close_force_block()
                continue
            if not stripped:
                continue
            if "*" in stripped or _NONFINITE_TOKEN_RE.search(stripped) is not None:
                force_corrupted = True
                continue
            numbers = _MAGNETIC_NUMBER_RE.findall(stripped)
            if len(numbers) < 6:
                force_corrupted = True
                continue
            try:
                px, py, pz, fx, fy, fz = (float(numbers[i]) for i in range(6))
            except (ValueError, OverflowError):
                force_corrupted = True
                continue
            sq = fx * fx + fy * fy + fz * fz
            new_sum_sq = force_sum_sq + sq
            if not all(math.isfinite(val) for val in (px, py, pz, fx, fy, fz, sq, new_sum_sq)):
                force_corrupted = True
                continue
            reader.count_numbers(6)
            if not force_corrupted and (nions is None or force_atom_count < MAX_IONS):
                pos_buf.extend((px, py, pz))
                frc_buf.extend((fx, fy, fz))
            force_atom_count += 1
            if sq > force_max_sq:
                force_max_sq = sq
            force_sum_sq = new_sum_sq
            continue

        if force_stress_valid and _FORCE_STRESS_INVALID in low:
            force_stress_valid = False

        if "reached required accuracy" in low and _ACCURACY_RE.match(line) is not None:
            reached_accuracy = True

        if "general timing" in low and _TIMING_RE.match(line) is not None:
            run_completed = True
            in_free_energy = False

        # Preamble metadata extraction
        if nions is None and "NIONS" in line:
            m_nions = _NIONS_RE.search(line)
            if m_nions is not None:
                nions = positive_integer(m_nions.group(1), MAX_IONS)
        elif "NIONS" in line:
            m_nions = _NIONS_RE.search(line)
            if m_nions is not None:
                other = positive_integer(m_nions.group(1), MAX_IONS)
                if other != nions:
                    raise invalid("frames_nions_conflict", "OUTCAR contains conflicting NIONS declarations.")

        if "nsw" in low or "ibrion" in low:
            m_ionic = _IONIC_REPORT_RE.match(line)
            if m_ionic is not None:
                if m_ionic.group(1) is not None and nsw is None:
                    nsw = int(m_ionic.group(1))
                elif m_ionic.group(2) is not None and ibrion is None:
                    ibrion = int(m_ionic.group(2))

        if ispin is None and "ispin" in low:
            m_ispin = _ISPIN_RE.match(line)
            if m_ispin is not None:
                ispin = int(m_ispin.group(1))

        if in_preamble:
            if "vrhfin" in low and _POTCAR_VRHFIN_LINE_RE.match(line) is not None:
                m_vrh = _POTCAR_VRHFIN_RE.match(line)
                if m_vrh is None or m_vrh.group(1) not in _ELEMENT_SYMBOLS:
                    vrhfin_malformed = True
                else:
                    vrhfin_elements.append(m_vrh.group(1))
            if "ions" in low and _IONS_PER_TYPE_RE.match(line) is not None:
                m_ipt = _IONS_PER_TYPE_RE.match(line)
                if m_ipt is not None:
                    tokens = m_ipt.group(1).split()
                    try:
                        parsed_counts = [positive_integer(tok, MAX_IONS) for tok in tokens]
                    except WorkbenchError:
                        ions_per_type_conflict = True
                    else:
                        if not parsed_counts:
                            ions_per_type_conflict = True
                        elif ions_per_type is None:
                            ions_per_type = parsed_counts
                        elif ions_per_type != parsed_counts:
                            ions_per_type_conflict = True

        # Iteration header: start/advance ionic step
        if "iteration" in low:
            m_iter = _ITERATION_STEP_RE.match(line)
            if m_iter is not None:
                in_preamble = False
                in_free_energy = False
                try:
                    iter_num = int(m_iter.group(1))
                except ValueError:
                    iter_num = None
                if active_step is not None and (
                    active_step.ionic_step is not None and iter_num is not None and iter_num != active_step.ionic_step
                ):
                    finalize_active()
                # Clear per-iteration magnetization only after finalizing the prior ionic step.
                magnetization.observe(line)
                step = ensure_step()
                if step.ionic_step is None:
                    step.ionic_step = iter_num
                step.scf_steps += 1
                step.has_payload = True
                continue

        # Track magnetization (collinear scalar or spinor 3-vector) continuously.
        magnetization.observe(line)

        if "ediff" in low and _EDIFF_RE.match(line) is not None:
            step = ensure_step()
            step.electronic_converged = True
            step.has_payload = True
            continue

        if "nelm" in low and _NELM_RE.match(line) is not None:
            step = ensure_step()
            step.electronic_converged = False
            step.has_payload = True
            continue

        # Direct lattice vectors (preamble and per-step)
        if "direct" in low and _LATTICE_HEADER_RE.search(line) is not None:
            lat, vol = _parse_lattice_block(reader)
            if lat is not None and vol is not None:
                last_valid_lattice = lat
                last_valid_volume = vol
                if active_step is not None and not in_preamble:
                    active_step.lattice_A = lat
                    active_step.volume_A3 = vol
            elif active_step is not None and not in_preamble:
                active_step.lattice_A = None
                active_step.volume_A3 = None
            continue

        # Stress tensor ("in kB ...")
        if "kb" in low and _STRESS_LINE_RE.match(line) is not None:
            step = ensure_step()
            step.has_payload = True
            stress_match = _STRESS_RE.search(line)
            valid_stress = False
            parsed_stress: list[float] = []
            if stress_match is not None and "*" not in line and _NONFINITE_TOKEN_RE.search(line) is None:
                try:
                    parsed_stress = [float(value) for value in stress_match.group(1).split()]
                except (ValueError, OverflowError):
                    parsed_stress = []
                valid_stress = len(parsed_stress) == 6 and all(math.isfinite(val) for val in parsed_stress)
            if valid_stress:
                reader.count_numbers(6)
                step.stress_kbar = parsed_stress
                step.stress_overflow = False
            else:
                step.stress_kbar = None
                step.stress_overflow = True
            continue

        # Force block header ("POSITION ... TOTAL-FORCE")
        if "POSITION" in line and "TOTAL-FORCE" in line:
            in_preamble = False
            in_free_energy = False
            if active_step is not None and (active_step.force_block_seen or active_step.free_energy_seen):
                finalize_active()
            ensure_step().has_payload = True
            force_state = 1
            force_atom_count = 0
            force_max_sq = 0.0
            force_sum_sq = 0.0
            force_corrupted = False
            pos_buf = array("d")
            frc_buf = array("d")
            continue

        # Free energy summary block for the current ionic step
        if "free energie" in low and _FREE_ENERGY_SECTION_RE.match(line) is not None:
            in_preamble = False
            step = ensure_step()
            step.free_energy_seen = True
            step.has_payload = True
            in_free_energy = True
            continue

        if in_free_energy:
            step = ensure_step()
            if "toten" in low and _TOTEN_LABEL_RE.search(line) is not None:
                m_toten = _ENERGY_RE.search(line)
                if m_toten is None or (val := _finite_float(m_toten.group(1))) is None:
                    step.free_energy_TOTEN_eV = None
                    step.energy_overflow = True
                else:
                    reader.count_numbers(1)
                    step.free_energy_TOTEN_eV = val
            if "entropy" in low or "sigma->0" in low:
                m_both = _WITHOUT_ENTROPY_RE.search(line)
                if m_both is not None:
                    v_wo = _finite_float(m_both.group(1))
                    v_s0 = _finite_float(m_both.group(2))
                    if v_wo is None or v_s0 is None:
                        step.energy_without_entropy_eV = None if v_wo is None else v_wo
                        step.energy_sigma_to_zero_eV = None if v_s0 is None else v_s0
                        step.energy_overflow = True
                    else:
                        reader.count_numbers(2)
                        step.energy_without_entropy_eV = v_wo
                        step.energy_sigma_to_zero_eV = v_s0
                else:
                    if _WITHOUT_LABEL_RE.search(line) is not None:
                        m_wo = _WITHOUT_ENTROPY_ONLY_RE.search(line)
                        if m_wo is None or (v_wo := _finite_float(m_wo.group(1))) is None:
                            step.energy_without_entropy_eV = None
                            step.energy_overflow = True
                        else:
                            reader.count_numbers(1)
                            step.energy_without_entropy_eV = v_wo
                    if _SIGMA_LABEL_RE.search(line) is not None:
                        m_s0 = _SIGMA_ZERO_ONLY_RE.search(line)
                        if m_s0 is None or (v_s0 := _finite_float(m_s0.group(1))) is None:
                            step.energy_sigma_to_zero_eV = None
                            step.energy_overflow = True
                        else:
                            reader.count_numbers(1)
                            step.energy_sigma_to_zero_eV = v_s0
            if (
                step.free_energy_TOTEN_eV is not None
                and step.energy_without_entropy_eV is not None
                and step.energy_sigma_to_zero_eV is not None
            ):
                in_free_energy = False

    # Flush trailing step
    if active_step is not None:
        finalize_active()

    if nions is None:
        raise invalid("frames_nions_missing", "OUTCAR is missing a valid NIONS declaration.")
    if not frames:
        raise invalid("frames_missing", "No ionic frames were found in OUTCAR.")

    species_verified = (
        not vrhfin_malformed
        and not ions_per_type_conflict
        and ions_per_type is not None
        and len(vrhfin_elements) == len(ions_per_type)
        and len(vrhfin_elements) >= 1
        and sum(ions_per_type) == nions
    )
    symbols: tuple[str, ...] | None = None
    if species_verified and ions_per_type is not None:
        symbols = tuple(el for el, count in zip(vrhfin_elements, ions_per_type, strict=True) for _ in range(count))

    # Post-pass: apply run-wide force_stress_valid and species_verified consistently to every frame.
    final_frames: list[IonicFrame] = []
    for frame in frames:
        force_valid = frame.force_valid and force_stress_valid
        stress_valid = frame.stress_valid and force_stress_valid
        reasons = list(frame.dirty_reasons)
        if not force_stress_valid and "force_stress_invalidated" not in reasons:
            reasons.insert(0, "force_stress_invalidated")
        if not species_verified and "species_unverified" not in reasons:
            reasons.append("species_unverified")
        final_frames.append(
            IonicFrame(
                frame_index=frame.frame_index,
                ionic_step=frame.ionic_step,
                scf_steps=frame.scf_steps,
                electronic_converged=frame.electronic_converged,
                lattice_A=frame.lattice_A,
                volume_A3=frame.volume_A3,
                free_energy_TOTEN_eV=frame.free_energy_TOTEN_eV,
                energy_without_entropy_eV=frame.energy_without_entropy_eV,
                energy_sigma_to_zero_eV=frame.energy_sigma_to_zero_eV,
                stress_kbar=frame.stress_kbar if stress_valid else None,
                total_magnetization_muB=frame.total_magnetization_muB,
                total_magnetization_vector_muB=frame.total_magnetization_vector_muB,
                number_of_electron=frame.number_of_electron,
                positions=frame.positions if force_valid else None,
                forces=frame.forces if force_valid else None,
                max_force_eV_per_A=frame.max_force_eV_per_A if force_valid else None,
                rms_force_eV_per_A=frame.rms_force_eV_per_A if force_valid else None,
                force_valid=force_valid,
                stress_valid=stress_valid,
                dirty_reasons=tuple(reasons),
            )
        )

    truncated_final_step = not run_completed and bool(final_frames) and (
        not final_frames[-1].force_valid or final_frames[-1].free_energy_TOTEN_eV is None
    )
    dirty_frame_count = sum(1 for f in final_frames if f.dirty_reasons)
    metadata: dict[str, Any] = {
        "layout_version": "ionic-frames-1",
        "source_files": [reader.source_identity("OUTCAR", relative)],
        "vasp_version": vasp_version,
        "vasp_version_status": vasp_version_status,
        "atom_count": nions,
        "nsw": nsw,
        "ibrion": ibrion,
        "ispin": ispin,
        "species_verified": species_verified,
        "species_elements": list(vrhfin_elements) if species_verified else None,
        "species_counts": list(ions_per_type) if species_verified and ions_per_type is not None else None,
        "frame_count": len(final_frames),
        "dirty_frame_count": dirty_frame_count,
        "variable_cell": any(
            f.lattice_A != final_frames[0].lattice_A for f in final_frames if f.lattice_A is not None
        ),
        "force_stress_valid": force_stress_valid,
        "reached_required_accuracy": reached_accuracy,
        "run_completed": run_completed,
        "truncated_final_step": truncated_final_step,
        "stress_unit": "kbar",
        "stress_convention": "vasp_outcar_raw_in_kB_xx_yy_zz_xy_yz_zx",
    }
    return metadata, symbols, final_frames


class IonicFrameRows(Sequence[dict[str, Any]]):
    """Materialize either compact per-frame audit rows or 128-site geometry/force blocks."""

    def __init__(
        self,
        symbols: tuple[str, ...] | None,
        frames: list[IonicFrame],
        atom_count: int,
        params: dict[str, Any],
    ) -> None:
        self.symbols = symbols
        self.frames = frames
        start = params.get("start_frame", 1)
        end = params.get("end_frame")
        if end is None:
            end = len(frames)
        if not 1 <= start <= end <= len(frames):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Choose an ordered frame range within OUTCAR.")
        stride = params.get("stride", 1)
        self.frame_ids = range(start, end + 1, stride)
        self.include_sites = bool(params.get("include_sites", False))
        requested_sites = params.get("site_indices")
        if not self.include_sites:
            if requested_sites is not None:
                raise WorkbenchError(
                    ErrorCode.ARGUMENT_INVALID,
                    "site_indices requires include_sites=true.",
                )
            self.sites: list[int] = []
            self.blocks = 1
        else:
            sites = requested_sites if requested_sites is not None else range(1, atom_count + 1)
            site_list = list(sites)
            if not site_list or len(site_list) != len(set(site_list)) or min(site_list) < 1 or max(site_list) > atom_count:
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Choose distinct site indices within NIONS.")
            self.sites = site_list
            self.blocks = (len(site_list) + _BLOCK_SIZE - 1) // _BLOCK_SIZE

    def __len__(self) -> int:
        return len(self.frame_ids) * self.blocks

    def __getitem__(self, index: int | slice) -> dict[str, Any] | list[dict[str, Any]]:
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError
        frame_pos, block = divmod(index, self.blocks)
        frame = self.frames[self.frame_ids[frame_pos] - 1]
        base: dict[str, Any] = {
            "frame_index": frame.frame_index,
            "ionic_step": frame.ionic_step,
            "scf_steps": frame.scf_steps,
            "electronic_converged": frame.electronic_converged,
            "lattice_A": frame.lattice_A,
            "volume_A3": frame.volume_A3,
            "free_energy_TOTEN_eV": frame.free_energy_TOTEN_eV,
            "energy_without_entropy_eV": frame.energy_without_entropy_eV,
            "energy_sigma_to_zero_eV": frame.energy_sigma_to_zero_eV,
            "stress_kbar": frame.stress_kbar,
            "total_magnetization_muB": frame.total_magnetization_muB,
            "total_magnetization_vector_muB": frame.total_magnetization_vector_muB,
            "number_of_electron": frame.number_of_electron,
            "max_force_eV_per_A": frame.max_force_eV_per_A,
            "rms_force_eV_per_A": frame.rms_force_eV_per_A,
            "force_valid": frame.force_valid,
            "stress_valid": frame.stress_valid,
            "dirty_reasons": list(frame.dirty_reasons),
        }
        if not self.include_sites:
            return base
        offset = block * _BLOCK_SIZE
        indices = self.sites[offset:offset + _BLOCK_SIZE]
        base.update(
            {
                "site_offset": offset,
                "site_indices": indices,
                "elements": [self.symbols[i - 1] for i in indices] if self.symbols is not None else None,
                "positions_cartesian_A": (
                    [frame.positions[3 * (i - 1):3 * i].tolist() for i in indices]
                    if frame.positions is not None
                    else None
                ),
                "forces_eV_per_A": (
                    [frame.forces[3 * (i - 1):3 * i].tolist() for i in indices]
                    if frame.forces is not None
                    else None
                ),
            }
        )
        return base


def read_ionic_frames(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    metadata, symbols, frames = read_table(context, params, "ionic_frames", _MAX_BYTES, _parse)
    rows = IonicFrameRows(symbols, frames, metadata["atom_count"], params)
    selected = {
        **metadata,
        "include_sites": rows.include_sites,
        "selected_frame_count": len(rows.frame_ids),
        "selected_site_count": len(rows.sites) if rows.include_sites else 0,
        "blocks_per_frame": rows.blocks,
        "start_frame": rows.frame_ids[0],
        "last_selected_frame": rows.frame_ids[-1],
        "stride": rows.frame_ids.step,
    }
    warnings: list[str] = []
    if not metadata["force_stress_valid"]:
        warnings.append("OUTCAR reports that stress and forces are not correct; force and stress values were withheld.")
    if metadata["dirty_frame_count"]:
        warnings.append(f"{metadata['dirty_frame_count']} frame(s) carry dirty_reasons flags and require review before curation.")
    if not metadata["run_completed"]:
        warnings.append("OUTCAR is missing the general timing/accounting block.")
    if metadata["truncated_final_step"]:
        warnings.append("The final ionic step appears truncated or incomplete.")
    if not metadata["species_verified"]:
        warnings.append("Species order could not be verified from OUTCAR VRHFIN and ions per type.")
    if rows.include_sites:
        safe_limit = min(params["limit"], max(1, 1024 // min(len(rows.sites), _BLOCK_SIZE)))
        page = {**params, "limit": safe_limit}
    else:
        page = params
    return paged_result(
        COMMAND, page, selected, rows, status=Status.PARTIAL if warnings else Status.OK, warnings=warnings,
    )
