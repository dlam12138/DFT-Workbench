"""Bounded read-only VASP / VTST CI-NEB path reader (never touches POTCAR/WAVECAR/CHGCAR/CHG/LOCPOT)."""

from __future__ import annotations

import math
import re
import stat
from pathlib import Path
from typing import Any

from ...core.context import PluginContext
from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from ...core.pagination import PAGE_BYTES
from ...core.provenance import source_file
from .comparison_evidence import LATTICE_TOLERANCE_ANGSTROM, SUPPORTED_VASP_VERSIONS, _finite_number, values_equal
from .parser.inputs import MissingSpeciesError, parse_incar, parse_structure
from .parser.oszicar import parse_oszicar
from .parser.outcar import _NONFINITE_TOKEN_RE, _version_headers, parse_outcar_with_identity

COMMAND = "vasp.read_neb"
_MAX_NEB_BYTES = 256 * 1024 * 1024
_MAX_IMAGES = 32
_ENERGY_TOL_EV = 1e-5

_FLOAT = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
_VTST_VERSION_RE = re.compile(r"^[ \t]*VTST:[ \t]*version[ \t]+(\S+)", re.IGNORECASE)
_VTST_PROJ_RE = re.compile(
    rf"^[ \t]*NEB:[ \t]*projections on to tangent[ \t]*\(spring,[ \t]*REAL\)[ \t]+({_FLOAT})[ \t]+({_FLOAT})",
    re.IGNORECASE,
)
_VTST_DIST_RE = re.compile(
    rf"^[ \t]*NEB:[ \t]*distance to prev,[ \t]*next image,[ \t]*angle between[ \t]+({_FLOAT})[ \t]+({_FLOAT})[ \t]+({_FLOAT})",
    re.IGNORECASE,
)
_VTST_FORCES_RE = re.compile(
    rf"^[ \t]*NEB:[ \t]*forces:[ \t]*par spring,[ \t]*perp real,[ \t]*dneb[ \t]+({_FLOAT})[ \t]+({_FLOAT})[ \t]+({_FLOAT})",
    re.IGNORECASE,
)
_VTST_TANGENT_MAX_RE = re.compile(
    rf"^[ \t]*NEB:[ \t]*tangent force,[ \t]*max\.[ \t]*force[ \t]+({_FLOAT})[ \t]+({_FLOAT})",
    re.IGNORECASE,
)
_VTST_FORCES_SUMMARY_PREFIX_RE = re.compile(r"^[ \t]*FORCES:[ \t]*max atom,[ \t]*RMS\b", re.IGNORECASE)
_VTST_FORCES_SUMMARY_RE = re.compile(
    rf"^[ \t]*FORCES:[ \t]*max atom,[ \t]*RMS[ \t]+({_FLOAT})[ \t]+({_FLOAT})",
    re.IGNORECASE,
)
_NATIVE_TANGENT_RE = re.compile(rf"^[ \t]*tangential force[ \t]*\(eV/A\)[ \t]+({_FLOAT})", re.IGNORECASE)
_NATIVE_DIST_RE = re.compile(
    rf"^[ \t]*left and right image[ \t]+({_FLOAT})[ \t]+({_FLOAT})[ \t]+Angstrom", re.IGNORECASE
)
_CHAIN_HEADER_RE = re.compile(r"CHAIN[ \t]*\+[ \t]*TOTAL[ \t]*\(eV/Angst\)", re.IGNORECASE)
_RULE_RE = re.compile(r"^[ \t]*-{3,}[ \t]*$")


def _neb_invalid(reason: str, message: str) -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, message, details={"reason": reason})


def _stat_regular(path: Path) -> tuple[int, int, int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "A NEB input file could not be inspected.") from None
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or (getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    ):
        raise _neb_invalid("neb_file_invalid", "NEB inputs require unambiguous regular files.")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _float_safe(token: str) -> float | None:
    if len(token) > 64 or "*" in token or _NONFINITE_TOKEN_RE.search(token) is not None:
        return None
    try:
        val = float(token)
    except (TypeError, ValueError, OverflowError):
        return None
    return val if math.isfinite(val) else None


def _parse_neb_outcar_extras(outcar_path: Path, nions: int | None) -> dict[str, Any]:
    raw_bytes = outcar_path.read_bytes()
    raw = raw_bytes.removeprefix(b"\xef\xbb\xbf")
    headers = list(_version_headers(raw))
    latest = raw[headers[-1][0]:] if headers else raw
    text = latest.decode("utf-8", errors="ignore").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")

    vtst_version: str | None = None
    vtst_neb_seen = False
    spring_proj: float | None = None
    real_proj: float | None = None
    dist_prev: float | None = None
    dist_next: float | None = None
    angle_deg: float | None = None
    force_par_spring: float | None = None
    force_perp_real: float | None = None
    force_dneb: float | None = None
    tangent_force: float | None = None
    neb_max_force: float | None = None
    vtst_max_atom_force: float | None = None
    vtst_rms_force: float | None = None
    chain_max_force: float | None = None
    chain_rms_force: float | None = None
    chain_corrupted = False

    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        low = line.lower()
        if "vtst:" in low:
            if m := _VTST_VERSION_RE.match(line):
                tok = m.group(1).rstrip(",;")[:64]
                if tok and all(32 <= ord(c) < 127 for c in tok):
                    vtst_version = tok
        if "neb:" in low:
            if m := _VTST_PROJ_RE.match(line):
                vtst_neb_seen = True
                spring_proj, real_proj = _float_safe(m.group(1)), _float_safe(m.group(2))
            elif m := _VTST_DIST_RE.match(line):
                vtst_neb_seen = True
                dist_prev, dist_next, angle_deg = (
                    _float_safe(m.group(1)), _float_safe(m.group(2)), _float_safe(m.group(3))
                )
            elif m := _VTST_FORCES_RE.match(line):
                vtst_neb_seen = True
                force_par_spring, force_perp_real, force_dneb = (
                    _float_safe(m.group(1)), _float_safe(m.group(2)), _float_safe(m.group(3))
                )
            elif m := _VTST_TANGENT_MAX_RE.match(line):
                vtst_neb_seen = True
                tangent_force, neb_max_force = _float_safe(m.group(1)), _float_safe(m.group(2))
        elif "forces:" in low and _VTST_FORCES_SUMMARY_PREFIX_RE.match(line):
            if m := _VTST_FORCES_SUMMARY_RE.match(line):
                vtst_max_atom_force = _float_safe(m.group(1))
                vtst_rms_force = _float_safe(m.group(2))
            else:
                vtst_max_atom_force = None
                vtst_rms_force = None
        elif "tangential force" in low:
            if m := _NATIVE_TANGENT_RE.match(line):
                tangent_force = _float_safe(m.group(1))
        elif "left and right image" in low:
            if m := _NATIVE_DIST_RE.match(line):
                dist_prev, dist_next = _float_safe(m.group(1)), _float_safe(m.group(2))
        elif "chain + total" in low and _CHAIN_HEADER_RE.search(line):
            idx += 1
            if idx < total and _RULE_RE.match(lines[idx]):
                idx += 1
            atom_count = 0
            max_sq = 0.0
            sum_sq = 0.0
            corrupted = False
            while idx < total:
                row = lines[idx].strip()
                if not row or _RULE_RE.match(row):
                    break
                if "*" in row or _NONFINITE_TOKEN_RE.search(row) is not None:
                    corrupted = True
                else:
                    parts = row.split()
                    if len(parts) < 3:
                        corrupted = True
                    else:
                        vals = [_float_safe(parts[k]) for k in range(3)]
                        if any(v is None for v in vals):
                            corrupted = True
                        else:
                            fx, fy, fz = vals  # type: ignore[misc]
                            sq = fx * fx + fy * fy + fz * fz
                            new_sum = sum_sq + sq
                            if not math.isfinite(sq) or not math.isfinite(new_sum):
                                corrupted = True
                            else:
                                atom_count += 1
                                if sq > max_sq:
                                    max_sq = sq
                                sum_sq = new_sum
                idx += 1
            if corrupted or atom_count == 0 or (nions is not None and atom_count != nions):
                chain_corrupted = True
                chain_max_force = None
                chain_rms_force = None
            else:
                chain_corrupted = False
                chain_max_force = math.sqrt(max_sq)
                chain_rms_force = math.sqrt(sum_sq / atom_count)
            continue
        idx += 1

    return {
        "vtst_version": vtst_version,
        "vtst_neb_seen": vtst_neb_seen,
        "tangent_projection_spring": spring_proj,
        "tangent_projection_real": real_proj,
        "dist_prev_A": dist_prev,
        "dist_next_A": dist_next,
        "angle_deg": angle_deg,
        "force_par_spring_eV_per_A": force_par_spring,
        "force_perp_real_eV_per_A": force_perp_real,
        "force_dneb_eV_per_A": force_dneb,
        "tangent_force_eV_per_A": tangent_force,
        "neb_max_force_eV_per_A": neb_max_force,
        "vtst_max_atom_force_eV_per_A": vtst_max_atom_force,
        "vtst_rms_force_eV_per_A": vtst_rms_force,
        "chain_max_force_eV_per_A": chain_max_force,
        "chain_rms_force_eV_per_A": chain_rms_force,
        "chain_corrupted": chain_corrupted,
    }


def _mic_path_distance(prev_frac: list[list[float]], curr_frac: list[list[float]], lattice: list[list[float]]) -> float:
    sq_terms: list[float] = []
    for a, b in zip(prev_frac, curr_frac, strict=True):
        df = [((b[d] - a[d] + 0.5) % 1.0) - 0.5 for d in range(3)]
        cart = [df[0] * lattice[0][c] + df[1] * lattice[1][c] + df[2] * lattice[2][c] for c in range(3)]
        sq_terms.append(cart[0] * cart[0] + cart[1] * cart[1] + cart[2] * cart[2])
    return math.sqrt(math.fsum(sq_terms))


def _geometries_agree(ref: dict[str, Any], other: dict[str, Any]) -> bool:
    if ref["atom_count"] != other["atom_count"] or ref["species"] != other["species"]:
        return False
    return values_equal(ref["lattice"], other["lattice"], LATTICE_TOLERANCE_ANGSTROM)


def _oszicar_energy(oszicar: dict[str, Any], quantity: str) -> tuple[float | None, float | None]:
    records = (oszicar.get("energy_records") or {}).get(quantity) or []
    if records:
        val = records[-1].get("value_eV")
        raw_res = records[-1].get("printed_resolution_eV")
        res = float(raw_res) if _finite_number(raw_res) and float(raw_res) > 0 else None
        if _finite_number(val):
            return float(val), res
    steps = oszicar.get("ionic_steps") or []
    if not steps:
        return None, None
    val = steps[-1].get(quantity)
    return (float(val), None) if _finite_number(val) else (None, None)


def read_neb(context: PluginContext, params: dict[str, Any]) -> ResultEnvelope:
    workspace = params["workspace_id"]
    calc_path = params.get("calculation_path", ".")
    quantity = params.get("energy_quantity", "energy_sigma_to_zero_eV")
    mag_threshold = float(params.get("magnetization_jump_threshold_mub", 0.5))

    root = context.workspaces.get(workspace).root
    base = context.workspaces.resolve(workspace, calc_path, must_exist=True, must_be_dir=True, allow_root=True)
    max_single = context.config.security.max_file_size_bytes

    incar_path = base / "INCAR"
    incar_stat = _stat_regular(incar_path)
    if incar_stat is None:
        raise _neb_invalid("neb_incar_missing", "A root INCAR with IMAGES is required for NEB reading.")
    if incar_stat[2] > max_single or incar_stat[2] > _MAX_NEB_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "NEB INCAR exceeds size limit.")
    try:
        incar = parse_incar(incar_path)
    except Exception:
        raise _neb_invalid("neb_incar_unreadable", "Could not parse root NEB INCAR.") from None

    raw_images = incar.get("IMAGES")
    if type(raw_images) is not int or not 1 <= raw_images <= _MAX_IMAGES:
        raise _neb_invalid("neb_images_invalid", "NEB INCAR must declare integer IMAGES between 1 and 32.")
    n_intermediate = raw_images
    total_images = n_intermediate + 2
    spring = float(incar["SPRING"]) if _finite_number(incar.get("SPRING")) else None
    lclimb = incar.get("LCLIMB") is True if type(incar.get("LCLIMB")) is bool else False
    ichain = incar["ICHAIN"] if type(incar.get("ICHAIN")) is int else None
    ediffg = float(incar["EDIFFG"]) if _finite_number(incar.get("EDIFFG")) else None
    ispin = incar["ISPIN"] if type(incar.get("ISPIN")) is int else None

    # Validate allowlisted directories and files before parsing.
    watched: dict[Path, tuple[int, int, int, int]] = {incar_path: incar_stat}
    source_records_map: dict[Path, tuple[str, dict[str, Any]]] = {
        incar_path: ("INCAR", source_file(root, incar_path, "INCAR").model_dump(mode="json"))
    }
    total_bytes = incar_stat[2]

    kpoints_path = base / "KPOINTS"
    kpoints_stat = _stat_regular(kpoints_path)
    if kpoints_stat is not None:
        if kpoints_stat[2] > max_single:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "NEB KPOINTS exceeds size limit.")
        total_bytes += kpoints_stat[2]
        watched[kpoints_path] = kpoints_stat
        source_records_map[kpoints_path] = ("KPOINTS", source_file(root, kpoints_path, "KPOINTS").model_dump(mode="json"))

    image_dirs: list[Path] = []
    image_files: list[dict[str, Path | None]] = []
    for idx in range(total_images):
        label = f"{idx:02d}"
        rel_dir = f"{calc_path.rstrip('/')}/{label}" if calc_path != "." else label
        try:
            img_dir = context.workspaces.resolve(workspace, rel_dir, must_exist=True, must_be_dir=True)
        except WorkbenchError as exc:
            if exc.code == ErrorCode.PATH_OUTSIDE_WORKSPACE:
                raise
            raise _neb_invalid("neb_image_dir_missing", f"NEB image directory '{label}' is missing or invalid.") from None
        if img_dir != base / label:
            raise _neb_invalid("neb_image_dir_invalid", f"NEB image directory '{label}' resolved unexpectedly.")
        image_dirs.append(img_dir)

        found: dict[str, Path | None] = {}
        for name in ("POSCAR", "CONTCAR", "OUTCAR", "OSZICAR"):
            candidate = img_dir / name
            info = _stat_regular(candidate)
            if info is None:
                found[name] = None
                continue
            if info[2] > max_single:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, f"NEB file {label}/{name} exceeds single-file limit.")
            total_bytes += info[2]
            if total_bytes > _MAX_NEB_BYTES:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "NEB inputs exceed the 256 MiB combined budget.")
            watched[candidate] = info
            source_records_map[candidate] = (
                f"{label}/{name}",
                source_file(root, candidate, f"{label}/{name}").model_dump(mode="json"),
            )
            found[name] = candidate
        if found["POSCAR"] is None:
            raise _neb_invalid("neb_poscar_missing", f"NEB image '{label}' is missing POSCAR.")
        if 1 <= idx <= n_intermediate and found["OUTCAR"] is None:
            raise _neb_invalid("neb_outcar_missing", f"Intermediate NEB image '{label}' is missing OUTCAR.")
        image_files.append(found)

    conflicts: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []

    def add_conflict(code: str, image_indices: list[int]) -> None:
        conflicts.append({"code": code, "image_indices": image_indices})

    def add_unknown(code: str, image_indices: list[int]) -> None:
        unknowns.append({"code": code, "image_indices": image_indices})

    structures: list[dict[str, Any]] = []
    geometry_sources: list[str] = []
    for idx in range(total_images):
        label = f"{idx:02d}"
        files = image_files[idx]
        is_endpoint = idx in {0, total_images - 1}
        contcar_path = files["CONTCAR"]
        poscar_path = files["POSCAR"]
        assert poscar_path is not None
        use_contcar = (not is_endpoint) and contcar_path is not None and watched[contcar_path][2] > 0
        chosen_path = contcar_path if use_contcar else poscar_path
        chosen_name = "CONTCAR" if use_contcar else "POSCAR"
        assert chosen_path is not None
        try:
            parsed = parse_structure(chosen_path).model_dump(mode="json")
        except (MissingSpeciesError, Exception):
            raise _neb_invalid("neb_structure_invalid", f"Could not parse {label}/{chosen_name}.") from None
        if is_endpoint and contcar_path is not None and watched[contcar_path][2] > 0:
            try:
                endpoint_contcar = parse_structure(contcar_path).model_dump(mode="json")
            except Exception:
                add_unknown("neb.endpoint_contcar_invalid", [idx])
            else:
                if not _geometries_agree(parsed, endpoint_contcar):
                    add_conflict("neb.geometry_mismatch", [idx])
        structures.append(parsed)
        geometry_sources.append(chosen_name)

    ref_struct = structures[0]
    geom_all_ok = True
    for idx in range(1, total_images):
        if not _geometries_agree(ref_struct, structures[idx]):
            add_conflict("neb.geometry_mismatch", [0, idx])
            geom_all_ok = False

    image_rows: list[dict[str, Any]] = []
    cumulative_coord = 0.0
    observed_versions: set[str] = set()
    version_conflict = False
    version_missing_images: list[int] = []
    vtst_version_seen: str | None = None

    for idx in range(total_images):
        label = f"{idx:02d}"
        files = image_files[idx]
        if idx > 0 and geom_all_ok:
            step_dist: float | None = _mic_path_distance(
                structures[idx - 1]["fractional_coordinates"],
                structures[idx]["fractional_coordinates"],
                ref_struct["lattice"],
            )
            cumulative_coord += step_dist
            coord_val: float | None = cumulative_coord
        elif idx == 0 and geom_all_ok:
            step_dist = 0.0
            coord_val = 0.0
        else:
            step_dist = None
            coord_val = None

        is_endpoint = idx in {0, total_images - 1}
        outcar_path = files["OUTCAR"]
        oszicar_path = files["OSZICAR"]
        energy_val: float | None = None
        electronic_conv: bool | None = None
        reached_acc: bool | None = None
        timing_ok: bool | None = None
        force_stress_valid: bool | None = None
        outcar_warnings: list[str] = []
        total_mag: float | None = None
        vasp_ver: str | None = None
        extras: dict[str, Any] = {}
        eff_max_force: float | None = None
        eff_force_source: str | None = None
        reported_neb_max_force: float | None = None
        force_converged: bool | None = None

        if outcar_path is not None:
            parsed_out, _, _ = parse_outcar_with_identity(outcar_path)
            if parsed_out.get("vasp_version_marker_count", 0) > 1:
                add_conflict("neb.multiple_runs", [idx])
            ver = parsed_out.get("vasp_version")
            if isinstance(ver, str) and ver:
                vasp_ver = ver
                observed_versions.add(ver)
            else:
                version_missing_images.append(idx)
            raw_e = parsed_out.get(quantity)
            energy_val = float(raw_e) if _finite_number(raw_e) else None
            electronic_conv = parsed_out.get("electronic_converged")
            comp = parsed_out.get("completion") or {}
            reached_acc = comp.get("reached_required_accuracy")
            timing_ok = comp.get("general_timing_block")
            force_stress_valid = parsed_out.get("force_stress_valid")
            outcar_warnings = list(parsed_out.get("warnings") or [])
            mag_raw = (parsed_out.get("magnetization") or {}).get("total_magnetization_muB")
            total_mag = float(mag_raw) if _finite_number(mag_raw) else None
            extras = _parse_neb_outcar_extras(outcar_path, parsed_out.get("nions"))
            reported_neb_max_force = extras.get("neb_max_force_eV_per_A")
            if extras["vtst_version"] and vtst_version_seen is None:
                vtst_version_seen = extras["vtst_version"]
            if extras["chain_corrupted"]:
                add_conflict("neb.force_corrupted", [idx])
            if _finite_number(extras["neb_max_force_eV_per_A"]):
                eff_max_force = float(extras["neb_max_force_eV_per_A"])
                eff_force_source = "vtst_neb"
            elif (
                (extras["vtst_version"] is not None or extras["vtst_neb_seen"])
                and _finite_number(extras["vtst_max_atom_force_eV_per_A"])
            ):
                eff_max_force = float(extras["vtst_max_atom_force_eV_per_A"])
                eff_force_source = "vtst_neb"
                if reported_neb_max_force is None:
                    reported_neb_max_force = eff_max_force
            elif not extras["chain_corrupted"] and _finite_number(extras["chain_max_force_eV_per_A"]):
                eff_max_force = float(extras["chain_max_force_eV_per_A"])
                eff_force_source = "chain_total"
            elif force_stress_valid and _finite_number((parsed_out.get("force_summary") or {}).get("max_force_eV_per_A")):
                eff_max_force = float(parsed_out["force_summary"]["max_force_eV_per_A"])
                eff_force_source = "total_force"
            if ediffg is not None and ediffg < 0:
                if eff_max_force is not None:
                    force_converged = eff_max_force <= abs(ediffg)
                else:
                    force_converged = None
                    if not is_endpoint:
                        add_unknown("neb.force_missing", [idx])
        if oszicar_path is not None:
            try:
                oszicar = parse_oszicar(oszicar_path)
            except Exception:
                add_unknown("neb.oszicar_unreadable", [idx])
            else:
                if quantity != "energy_without_entropy_eV":
                    osz_e, osz_res = _oszicar_energy(oszicar, quantity)
                    if osz_e is not None and energy_val is not None:
                        tol = max(_ENERGY_TOL_EV, 0.5 * osz_res + 1e-8) if osz_res is not None else _ENERGY_TOL_EV
                        if abs(osz_e - energy_val) > tol:
                            add_conflict("neb.energy_source_conflict", [idx])
                    elif energy_val is None and osz_e is not None:
                        energy_val = osz_e

        if not is_endpoint:
            if energy_val is None:
                add_unknown("neb.image_energy_missing", [idx])
            if electronic_conv is not True or timing_ok is not True or force_stress_valid is not True:
                add_unknown("neb.image_not_converged", [idx])
            if reached_acc is not True:
                add_unknown("neb.image_not_converged", [idx])
            if outcar_warnings:
                add_unknown("neb.image_diagnostics", [idx])
            if force_converged is False:
                add_unknown("neb.image_force_exceeds_ediffg", [idx])

        image_rows.append({
            "image_index": idx,
            "directory": label,
            "role": "initial" if idx == 0 else "final" if idx == total_images - 1 else "intermediate",
            "geometry_source": geometry_sources[idx],
            "reaction_coordinate_A": coord_val,
            "step_distance_A": step_dist,
            "energy_eV": energy_val,
            "vasp_version": vasp_ver,
            "electronic_converged": electronic_conv,
            "reached_required_accuracy": reached_acc,
            "timing_complete": timing_ok,
            "force_stress_valid": force_stress_valid,
            "force_converged": force_converged,
            "effective_max_force_eV_per_A": eff_max_force,
            "effective_max_force_source": eff_force_source,
            "total_magnetization_muB": total_mag,
            "has_outcar": outcar_path is not None,
            "outcar_warning_count": len(outcar_warnings),
            "neb_forces": {
                "tangent_force_eV_per_A": extras.get("tangent_force_eV_per_A"),
                "neb_max_force_eV_per_A": reported_neb_max_force,
                "chain_max_force_eV_per_A": extras.get("chain_max_force_eV_per_A"),
                "chain_rms_force_eV_per_A": extras.get("chain_rms_force_eV_per_A"),
                "par_spring_eV_per_A": extras.get("force_par_spring_eV_per_A"),
                "perp_real_eV_per_A": extras.get("force_perp_real_eV_per_A"),
                "dneb_eV_per_A": extras.get("force_dneb_eV_per_A"),
                "spring_projection": extras.get("tangent_projection_spring"),
                "real_projection": extras.get("tangent_projection_real"),
                "dist_prev_A": extras.get("dist_prev_A"),
                "dist_next_A": extras.get("dist_next_A"),
                "angle_deg": extras.get("angle_deg"),
            } if outcar_path is not None else None,
        })

    # Post-read TOCTOU identity & SHA-256 verification for every touched file.
    for path, before_stat in watched.items():
        if _stat_regular(path) != before_stat:
            raise _neb_invalid("source_changed", "A NEB input file changed during read.")
        role, before_src = source_records_map[path]
        after_src = source_file(root, path, role).model_dump(mode="json")
        if after_src != before_src:
            raise _neb_invalid("source_changed", "A NEB input file changed during read.")

    if len(observed_versions) > 1:
        version_conflict = True
        add_conflict("neb.version_mismatch", list(range(total_images)))
    if version_missing_images:
        add_unknown("neb.version_missing", version_missing_images)
    observed_version = next(iter(observed_versions)) if len(observed_versions) == 1 else None
    version_supported = bool(observed_version in SUPPORTED_VASP_VERSIONS and not version_conflict)

    intermediates = image_rows[1:-1]
    all_int_energies = all(_finite_number(row["energy_eV"]) for row in intermediates)
    highest_image: dict[str, Any] | None = None
    if all_int_energies and intermediates:
        peak = max(intermediates, key=lambda r: float(r["energy_eV"]))
        highest_image = {
            "image_index": peak["image_index"],
            "directory": peak["directory"],
            "geometry_source": peak["geometry_source"],
            "energy_eV": peak["energy_eV"],
            "reaction_coordinate_A": peak["reaction_coordinate_A"],
        }

    all_intermediate_converged = all(
        row["electronic_converged"] is True
        and row["timing_complete"] is True
        and row["force_stress_valid"] is True
        and row["outcar_warning_count"] == 0
        and row["reached_required_accuracy"] is True
        and (row["force_converged"] is True if ediffg is not None and ediffg < 0 else True)
        for row in intermediates
    ) and not any(c["code"] == "neb.force_corrupted" for c in conflicts)

    e_init = image_rows[0]["energy_eV"]
    e_final = image_rows[-1]["energy_eV"]
    endpoint_available = {"initial": _finite_number(e_init), "final": _finite_number(e_final)}

    # Deduplicate unknown/conflict entries cleanly while preserving order.
    dedup_conflicts: list[dict[str, Any]] = []
    seen_c: set[tuple[str, tuple[int, ...]]] = set()
    for item in conflicts:
        key = (item["code"], tuple(item["image_indices"]))
        if key not in seen_c:
            seen_c.add(key)
            dedup_conflicts.append(item)
    dedup_unknowns: list[dict[str, Any]] = []
    seen_u: set[tuple[str, tuple[int, ...]]] = set()
    for item in unknowns:
        key = (item["code"], tuple(item["image_indices"]))
        if key not in seen_u:
            seen_u.add(key)
            dedup_unknowns.append(item)

    forward_barrier: float | None = None
    reverse_barrier: float | None = None
    reaction_energy: float | None = None
    if (
        not dedup_conflicts
        and not dedup_unknowns
        and highest_image is not None
        and endpoint_available["initial"]
        and endpoint_available["final"]
    ):
        peak_e = float(highest_image["energy_eV"])
        init_e = float(e_init)
        final_e = float(e_final)
        if peak_e >= max(init_e, final_e):
            forward_barrier = peak_e - init_e
            reverse_barrier = peak_e - final_e
            reaction_energy = final_e - init_e
        else:
            dedup_conflicts.append({
                "code": "neb.peak_below_endpoint",
                "image_indices": [0, highest_image["image_index"], total_images - 1],
            })

    spin_jumps: list[dict[str, Any]] = []
    if ispin == 2:
        for idx in range(1, total_images):
            m_prev = image_rows[idx - 1]["total_magnetization_muB"]
            m_curr = image_rows[idx]["total_magnetization_muB"]
            if _finite_number(m_prev) and _finite_number(m_curr):
                delta = abs(float(m_curr) - float(m_prev))
                if delta > mag_threshold:
                    spin_jumps.append({
                        "from_image": idx - 1,
                        "to_image": idx,
                        "left_muB": float(m_prev),
                        "right_muB": float(m_curr),
                        "delta_muB": delta,
                    })

    status = Status.UNKNOWN if (dedup_conflicts or not all_intermediate_converged) else Status.PARTIAL
    warnings = [
        "NEB path evidence alone cannot verify a first-order saddle point. "
        "Link with a vibrational frequency calculation (unique imaginary mode) via catalysis.barrier."
    ]
    if observed_version and not version_supported:
        warnings.append(f"Observed VASP version '{observed_version}' is outside the audited 6.4.0-6.5.0 gate.")
    if spin_jumps:
        warnings.append("Adjacent NEB images show total magnetization jumps exceeding magnetization_jump_threshold_mub.")
    if dedup_conflicts or dedup_unknowns:
        warnings.append("NEB path has conflicts or incomplete convergence evidence; inspect conflicts and unknowns.")

    result = ResultEnvelope(
        command=COMMAND,
        status=status,
        data={
            "layout_version": "neb-1",
            "workspace_id": workspace,
            "calculation_path": base.relative_to(root).as_posix() or ".",
            "energy_quantity": quantity,
            "image_count": n_intermediate,
            "total_directories": total_images,
            "spring_eV_per_A2": spring,
            "climbing_image_enabled": lclimb,
            "ichain": ichain,
            "ediffg": ediffg,
            "ispin": ispin,
            "vasp_version": observed_version,
            "vasp_version_supported": version_supported,
            "vtst_version": vtst_version_seen,
            "endpoint_energies_available": endpoint_available,
            "highest_energy_image": highest_image,
            "forward_barrier_eV": forward_barrier,
            "reverse_barrier_eV": reverse_barrier,
            "reaction_energy_eV": reaction_energy,
            "all_intermediate_images_converged": all_intermediate_converged,
            "magnetization_jump_threshold_mub": mag_threshold,
            "spin_jumps": spin_jumps,
            "transition_state_verified": False,
            "images": image_rows,
            "conflicts": dedup_conflicts,
            "unknowns": dedup_unknowns,
            "source_files": [rec for _, rec in source_records_map.values()],
        },
        warnings=warnings,
    )
    if len(result.model_dump_json().encode()) > PAGE_BYTES:
        raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "NEB summary exceeds the 192 KiB response budget.")
    return result
