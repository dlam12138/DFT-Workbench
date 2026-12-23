"""Save a convergence analysis and its verified archive identities."""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from ..core.config import Config
from ..core.errors import ErrorCode, WorkbenchError
from ..core.models import ResultEnvelope, ToolError
from ..core.security import canonical_path, rename_directory_no_replace, safe_relative_path
from .config import ID_PATTERN
from .ledger import utc_now
from .paths import (
    COMPUTE_DIR,
    SCAN_REPORTS_DIR,
    is_link_like,
    output_directory,
    reject_link_chain,
    result_relative_path,
    scan_report_relative_path,
)
from .plans import RESULT_FILES, RUN_ID_PATTERN, sha256_bytes

_POINT_FIELDS = (
    "scan_unit", "atom_count", "energy_eV", "energy_per_atom_eV", "delta_meV_per_atom",
    "read_status", "error_code",
)
_CONVERGENCE_AXES = ("electronic", "ionic", "completed")


def _check_report_name(name: str) -> None:
    if re.fullmatch(ID_PATTERN, name) is None:
        raise WorkbenchError(
            ErrorCode.PATH_INVALID,
            "Report name must start with a lowercase letter or digit and contain up to 64 lowercase letters, "
            "digits, underscores or hyphens.",
        )
    safe_relative_path(name)


def check_report_destination(output_root: Path, name: str) -> Path:
    _check_report_name(name)
    try:
        target = output_directory(output_root, COMPUTE_DIR, SCAN_REPORTS_DIR, name, create=False)
        for parent in reversed(target.parents[:3]):
            if parent.exists() and not parent.is_dir():
                raise WorkbenchError(ErrorCode.PATH_INVALID, "The scan report parent must be a directory.")
        if target.exists():
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Scan report already exists. Choose a new --report name.")
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not check the scan report destination.") from None
    return target


def publish_scan_report(
    output_root: Path,
    name: str,
    staging: Path,
    analysis: ResultEnvelope,
    archives: list[dict[str, Any]],
    arguments: dict[str, Any],
) -> None:
    request = {key: arguments[key] for key in (
        "scan_type", "energy_quantity", "energy_tolerance_mev_per_atom", "fit_lattice",
    )}
    payload = analysis.to_jsonable()
    try:
        root = canonical_path(output_root)
        reject_link_chain(root, staging)
        staging.mkdir()
        files = [
            _write_verified(staging / "points.csv", _points_csv(payload, archives, request)),
            _write_verified(staging / "analysis.json", _json_bytes(payload)),
        ]
        _write_verified(staging / "manifest.json", _json_bytes({
            "schema_version": "1.0",
            "created_at": utc_now(),
            "analysis_status": payload["status"],
            "request": request,
            "runs": archives,
            "files": files,
        }))
        output_directory(output_root, COMPUTE_DIR, SCAN_REPORTS_DIR)
        destination = check_report_destination(output_root, name)
        reject_link_chain(root, staging)
        try:
            # Atomic no-replace rename fails if any file or directory already exists.
            rename_directory_no_replace(staging, destination)
        except FileExistsError:
            raise WorkbenchError(
                ErrorCode.OUTPUT_EXISTS, "Scan report already exists. Choose a new --report name."
            ) from None
    except (OSError, ValueError):
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save the scan report.") from None


def _json_bytes(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _points_csv(
    analysis: dict[str, Any], archives: list[dict[str, Any]], request: dict[str, Any],
) -> bytes:
    points = {point["requested_index"]: point for point in (analysis["data"] or {}).get("scan_points", [])}
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow((
        "requested_index", "run_id", "job_id", "scan_type", "energy_quantity", "scan_value",
        "kmesh_x", "kmesh_y", "kmesh_z", *_POINT_FIELDS, *_CONVERGENCE_AXES,
    ))
    for index, archive in enumerate(archives, start=1):
        point = points.get(index, {})
        value = point.get("scan_value")
        convergence = point.get("convergence", {})
        scalar, mesh = (None, value) if isinstance(value, list) else (value, (None, None, None))
        writer.writerow((
            index, archive["run_id"], archive["job_id"], request["scan_type"], request["energy_quantity"],
            scalar, *mesh, *(point.get(key) for key in _POINT_FIELDS),
            *(convergence.get(axis) for axis in _CONVERGENCE_AXES),
        ))
    return stream.getvalue().encode("utf-8")


def _write_verified(path: Path, content: bytes) -> dict[str, Any]:
    with path.open("xb") as stream:
        stream.write(content)
    with path.open("rb") as stream:
        if stream.read(len(content) + 1) != content:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Scan report file did not match on read-back.")
    return {"name": path.name, "size_bytes": len(content), "sha256": sha256_bytes(content)}


def _invalid(part: str) -> None:
    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, f"Invalid scan report {part}.")


def _snapshot(root: Path, directory: Path, name: str, limit: int) -> bytes:
    path = directory / name
    reject_link_chain(root, path)
    try:
        if not path.exists():
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, f"Scan report {name} is unavailable.")
        if not path.is_file():
            raise WorkbenchError(ErrorCode.PATH_NOT_FILE, f"Scan report {name} is not a regular file.")
        path_before = path.stat()
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if (path_before.st_dev, path_before.st_ino) != (before.st_dev, before.st_ino):
                _invalid(name)
            if not stat.S_ISREG(before.st_mode):
                raise WorkbenchError(ErrorCode.PATH_NOT_FILE, f"Scan report {name} is not a regular file.")
            if before.st_size > limit:
                raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, f"Scan report {name} exceeds the read limit.")
            content = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
        if len(content) > limit:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, f"Scan report {name} exceeds the read limit.")
        if len(content) != before.st_size or (before.st_size, before.st_mtime_ns, before.st_ino) != (
            after.st_size,
            after.st_mtime_ns,
            after.st_ino,
        ):
            _invalid(name)
        reject_link_chain(root, path)
        path_after = path.stat()
        if (path_after.st_dev, path_after.st_ino, path_after.st_size, path_after.st_mtime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            _invalid(name)
        return content
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, f"Could not read scan report {name}.") from None


def _parse_json(content: bytes, name: str) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def constant(_value: str) -> None:
        raise ValueError("non-finite number")

    def finite_float(value: str) -> float:
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite number")
        return number

    try:
        value = json.loads(
            content.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant, parse_float=finite_float
        )

        def check_depth(node: Any, depth: int) -> None:
            if depth > 32:
                raise ValueError("nesting limit")
            if isinstance(node, dict):
                for item in node.values():
                    check_depth(item, depth + 1)
            elif isinstance(node, list):
                for item in node:
                    check_depth(item, depth + 1)

        check_depth(value, 0)
        return value
    except (UnicodeError, ValueError, RecursionError):
        _invalid(name)


def _record(item: Any, names: tuple[str, ...]) -> bool:
    return (
        isinstance(item, dict)
        and set(item) == {"name", "size_bytes", "sha256"}
        and item["name"] in names
        and type(item["size_bytes"]) is int
        and item["size_bytes"] >= 0
        and isinstance(item["sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is not None
    )


def _manifest(value: Any) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "created_at",
        "analysis_status",
        "request",
        "runs",
        "files",
    }:
        _invalid("manifest.json structure")
    try:
        created = datetime.fromisoformat(value["created_at"])
        if created.tzinfo is None or created.utcoffset() is None:
            raise ValueError
    except (ValueError, TypeError):
        _invalid("manifest.json timestamp")
    if value["schema_version"] != "1.0" or value["analysis_status"] not in ("ok", "partial", "unknown"):
        _invalid("manifest.json version or status")
    request = value["request"]
    if not isinstance(request, dict) or set(request) != {
        "scan_type",
        "energy_quantity",
        "energy_tolerance_mev_per_atom",
        "fit_lattice",
    }:
        _invalid("manifest.json request")
    tolerance = request["energy_tolerance_mev_per_atom"]
    if (
        request["scan_type"] not in ("encut", "kmesh", "lattice")
        or request["energy_quantity"]
        not in ("free_energy_TOTEN_eV", "energy_without_entropy_eV", "energy_sigma_to_zero_eV")
        or type(tolerance) not in (int, float)
        or not 0 <= tolerance <= 1000000
        or type(request["fit_lattice"]) is not bool
        or (request["fit_lattice"] and request["scan_type"] != "lattice")
    ):
        _invalid("manifest.json request")
    files = value["files"]
    if (
        not isinstance(files, list)
        or len(files) != 2
        or not all(_record(x, ("points.csv", "analysis.json")) for x in files)
    ):
        _invalid("manifest.json files")
    records = {item["name"]: item for item in files}
    if len(records) != 2:
        _invalid("manifest.json files")
    runs = value["runs"]
    fields = {
        "run_id",
        "profile_id",
        "job_id",
        "cluster",
        "slurm_state",
        "exit_code",
        "plan_sha256",
        "config_digest",
        "manifest_relative_path",
        "files",
    }
    if not isinstance(runs, list) or not 2 <= len(runs) <= 20:
        _invalid("manifest.json runs")
    ids = set()
    for run in runs:
        if not isinstance(run, dict) or set(run) != fields:
            _invalid("manifest.json run")
        run_id = run["run_id"]
        if (
            not isinstance(run_id, str)
            or re.fullmatch(RUN_ID_PATTERN, run_id) is None
            or run_id in ids
            or not isinstance(run["profile_id"], str)
            or re.fullmatch(ID_PATTERN, run["profile_id"]) is None
            or not isinstance(run["job_id"], str)
            or re.fullmatch(r"[0-9]{1,20}", run["job_id"]) is None
            or (
                run["cluster"] is not None
                and (
                    not isinstance(run["cluster"], str)
                    or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", run["cluster"]) is None
                )
            )
            or run["slurm_state"] != "COMPLETED"
            or run["exit_code"] != "0:0"
            or any(
                not isinstance(run[k], str) or re.fullmatch(r"[0-9a-f]{64}", run[k]) is None
                for k in ("plan_sha256", "config_digest")
            )
            or run["manifest_relative_path"] != result_relative_path(run_id, "manifest.json")
        ):
            _invalid("manifest.json run identity")
        ids.add(run_id)
        if (
            not isinstance(run["files"], list)
            or not all(_record(x, RESULT_FILES) for x in run["files"])
            or len({x["name"] for x in run["files"]}) != len(run["files"])
        ):
            _invalid("manifest.json run files")
    return request, runs, records


_DATA_FIELDS = {
    "scan_type",
    "purpose",
    "energy_quantity",
    "comparability",
    "evidence_grade",
    "policy_version",
    "coverage",
    "unknowns",
    "conflicts",
    "scan_points",
    "assessment",
}
_POINT_KEYS = {
    "requested_index",
    "calculation_path",
    "read_status",
    "error_code",
    "version_evidence",
    "scan_value",
    "scan_unit",
    "scan_source",
    "atom_count",
    "energy_quantity",
    "energy_eV",
    "energy_per_atom_eV",
    "energy_source",
    "energy_alignment",
    "convergence",
    "delta_meV_per_atom",
}
_ASSESSMENT_KEYS = {
    "outcome",
    "reason",
    "sorted_input_indices",
    "reference_input_index",
    "candidate_input_index",
    "evidence_count",
    "energy_span_meV_per_atom",
    "energy_tolerance_meV_per_atom",
}
_FIT_KEYS = {
    "status",
    "reason",
    "method",
    "scope",
    "energy_quantity",
    "energy_basis",
    "sample_input_indices",
    "sampled_minimum_input_index",
    "fit_volume_A3_per_cell",
    "relative_linear_scale_to_sampled_minimum",
    "max_abs_residual_mev_per_atom",
    "residual_tolerance_mev_per_atom",
}
_UNITS = {"encut": "eV", "kmesh": "grid divisions", "lattice": "\u00c5\u00b3"}
_PURPOSES = {"encut": "encut_convergence", "kmesh": "kmesh_convergence", "lattice": "lattice_scan"}
_STATES = {"converged", "not_converged", "not_applicable", "unknown"}


def _number_or_none(value: Any) -> bool:
    return value is None or type(value) in (int, float)


def _index(value: Any, count: int) -> bool:
    return value is None or (type(value) is int and 1 <= value <= count)


def _indices(value: Any, count: int) -> bool:
    return (
        isinstance(value, list)
        and all(type(i) is int and 1 <= i <= count for i in value)
        and len(set(value)) == len(value)
    )


def _check_source(source: Any, run: dict[str, Any], roles: set[str]) -> None:
    if source is None:
        return
    if not isinstance(source, dict) or set(source) != {"role", "path", "sha256"}:
        _invalid("analysis.json source structure")
    role, path, digest = source["role"], source["path"], source["sha256"]
    if not isinstance(role, str) or role not in roles:
        _invalid("analysis.json source role")
    records = {item["name"]: item for item in run["files"]}
    if path is not None and (path != f"{run['run_id']}/{role}" or role not in records):
        _invalid("analysis.json source path")
    if digest is not None and (not isinstance(digest, str) or role not in records or digest != records[role]["sha256"]):
        _invalid("analysis.json source hash")


def _check_assessment(data: dict[str, Any], request: dict[str, Any], count: int) -> None:
    assessment = data.get("assessment")
    if not isinstance(assessment, dict) or set(assessment) != _ASSESSMENT_KEYS:
        _invalid("analysis.json assessment structure")
    tolerance = assessment["energy_tolerance_meV_per_atom"]
    if (
        type(tolerance) not in (int, float)
        or tolerance != request["energy_tolerance_mev_per_atom"]
        or not isinstance(assessment["outcome"], str)
        or not isinstance(assessment["reason"], str)
        or not _indices(assessment["sorted_input_indices"], count)
        or not _index(assessment["reference_input_index"], count)
        or not _index(assessment["candidate_input_index"], count)
        or type(assessment["evidence_count"]) is not int
        or not 0 <= assessment["evidence_count"] <= count
        or not _number_or_none(assessment["energy_span_meV_per_atom"])
    ):
        _invalid("analysis.json assessment")
    outcomes = {"not_assessed", "not_comparable"}
    if request["scan_type"] == "lattice":
        outcomes.update({"sampled_minimum_not_unique", "sampled_minimum_bracketed", "sampled_minimum_unbracketed"})
    else:
        outcomes.update({"condition_met", "condition_not_met"})
    if assessment["outcome"] not in outcomes:
        _invalid("analysis.json assessment outcome")
    if not request["fit_lattice"]:
        return
    fit = data.get("lattice_fit")
    if not isinstance(fit, dict) or set(fit) != _FIT_KEYS:
        _invalid("analysis.json lattice fit")
    if (
        fit["status"] not in ("not_assessed", "accepted")
        or not isinstance(fit["reason"], str)
        or fit["method"] != "five_point_local_quadratic"
        or fit["scope"] != "five neighboring samples within the submitted lattice scan"
        or fit["energy_quantity"] != request["energy_quantity"]
        or fit["energy_basis"] != "eV/atom"
        or not _indices(fit["sample_input_indices"], count)
        or not _index(fit["sampled_minimum_input_index"], count)
        or type(fit["residual_tolerance_mev_per_atom"]) not in (int, float)
        or fit["residual_tolerance_mev_per_atom"] != request["energy_tolerance_mev_per_atom"]
        or any(
            not _number_or_none(fit[key])
            for key in (
                "fit_volume_A3_per_cell",
                "relative_linear_scale_to_sampled_minimum",
                "max_abs_residual_mev_per_atom",
            )
        )
    ):
        _invalid("analysis.json lattice fit")
    if fit["status"] == "accepted":
        ordered = assessment["sorted_input_indices"]
        minimum = assessment["reference_input_index"]
        samples = fit["sample_input_indices"]
        if (
            assessment["outcome"] != "sampled_minimum_bracketed"
            or minimum is None
            or fit["sampled_minimum_input_index"] != minimum
            or len(samples) != 5
            or samples[2] != minimum
            or minimum not in ordered
            or ordered.index(minimum) < 2
            or ordered[ordered.index(minimum) - 2 : ordered.index(minimum) + 3] != samples
            or any(fit[key] is None for key in (
                "fit_volume_A3_per_cell", "relative_linear_scale_to_sampled_minimum",
                "max_abs_residual_mev_per_atom",
            ))
        ):
            _invalid("analysis.json accepted lattice fit")
        if (
            fit["fit_volume_A3_per_cell"] <= 0
            or fit["relative_linear_scale_to_sampled_minimum"] <= 0
            or not 0 <= fit["max_abs_residual_mev_per_atom"] <= fit["residual_tolerance_mev_per_atom"]
        ):
            _invalid("analysis.json accepted lattice fit values")


def _check_data(data: Any, request: dict[str, Any], count: int) -> None:
    keys = _DATA_FIELDS | ({"lattice_fit"} if request["fit_lattice"] else set())
    if not isinstance(data, dict) or set(data) != keys:
        _invalid("analysis.json data structure")
    if (
        data["scan_type"] != request["scan_type"]
        or data["purpose"] != _PURPOSES[request["scan_type"]]
        or data["energy_quantity"] != request["energy_quantity"]
        or data["comparability"] not in ("comparable", "partially_comparable", "not_comparable", "unknown")
        or data["evidence_grade"]
        not in ("TRUSTED_FOR_STATED_PURPOSE", "CONDITIONALLY_USABLE", "NOT_YET_TRUSTED", "INVALID_FOR_STATED_PURPOSE")
        or (data["policy_version"] is not None and not isinstance(data["policy_version"], str))
    ):
        _invalid("analysis.json data")
    coverage = data["coverage"]
    if not isinstance(coverage, dict) or set(coverage) != {
        "requested_count",
        "readable_count",
        "failed_count",
        "all_inputs_read",
        "analysis_scope",
    }:
        _invalid("analysis.json coverage")
    for key in ("requested_count", "readable_count", "failed_count"):
        if coverage[key] is not None and (type(coverage[key]) is not int or coverage[key] < 0):
            _invalid("analysis.json coverage")
    if (coverage["all_inputs_read"] is not None and type(coverage["all_inputs_read"]) is not bool) or coverage[
        "analysis_scope"
    ] not in (None, "full_request", "readable_subset_only"):
        _invalid("analysis.json coverage")
    for key in ("unknowns", "conflicts"):
        if not isinstance(data[key], list):
            _invalid("analysis.json evidence")
        for item in data[key]:
            if (
                not isinstance(item, dict)
                or set(item)
                not in (
                    {"code", "reason", "input_indices", "count"},
                    {"code", "reason", "input_indices", "count", "severity"},
                )
                or not isinstance(item["code"], str)
                or not isinstance(item["reason"], str)
                or ("severity" in item and not isinstance(item["severity"], str))
                or not _indices(item["input_indices"], count)
                or type(item["count"]) is not int
                or item["count"] < 1
            ):
                _invalid("analysis.json evidence")
    _check_assessment(data, request, count)


def _check_point(point: Any, run: dict[str, Any], request: dict[str, Any], index: int) -> None:
    if (
        not isinstance(point, dict)
        or set(point) != _POINT_KEYS
        or type(point["requested_index"]) is not int
        or point["requested_index"] != index
        or point["calculation_path"] != run["run_id"]
        or point["energy_quantity"] != request["energy_quantity"]
        or point["scan_unit"] != _UNITS[request["scan_type"]]
    ):
        _invalid("analysis.json point")
    value = point["scan_value"]
    if value is not None:
        if request["scan_type"] == "kmesh":
            if (
                not isinstance(value, list)
                or len(value) != 3
                or any(type(axis) is not int or axis <= 0 for axis in value)
            ):
                _invalid("analysis.json mesh")
        elif type(value) not in (int, float):
            _invalid("analysis.json axis")
    if (
        point["read_status"] not in (None, "read", "failed")
        or (point["error_code"] is not None and not isinstance(point["error_code"], str))
        or (point["energy_alignment"] is not None and not isinstance(point["energy_alignment"], str))
        or (point["atom_count"] is not None and (type(point["atom_count"]) is not int or point["atom_count"] <= 0))
        or any(not _number_or_none(point[key]) for key in ("energy_eV", "energy_per_atom_eV", "delta_meV_per_atom"))
    ):
        _invalid("analysis.json point values")
    version = point["version_evidence"]
    if (
        not isinstance(version, dict)
        or set(version) != {"status", "reported_versions"}
        or not isinstance(version["status"], str)
        or not isinstance(version["reported_versions"], list)
        or len(version["reported_versions"]) > 8
        or any(
            not isinstance(item, str) or re.fullmatch(r"\d+(?:\.\d+){1,3}", item) is None
            for item in version["reported_versions"]
        )
    ):
        _invalid("analysis.json version evidence")
    convergence = point["convergence"]
    if (
        not isinstance(convergence, dict)
        or set(convergence) != set(_CONVERGENCE_AXES)
        or any(
            state is not None and (not isinstance(state, str) or state not in _STATES) for state in convergence.values()
        )
    ):
        _invalid("analysis.json convergence")
    axis_roles = {
        "encut": {"INCAR", "vasprun.xml"},
        "kmesh": {"KPOINTS"},
        "lattice": {"INCAR", "vasprun.xml", "KPOINTS", "POSCAR", "CONTCAR"},
    }
    _check_source(point["scan_source"], run, axis_roles[request["scan_type"]])
    _check_source(point["energy_source"], run, {"OUTCAR", "OSZICAR", "vasprun.xml"})


def _analysis(payload: Any, manifest: dict[str, Any], request: dict[str, Any], runs: list[dict[str, Any]]) -> None:
    fields = {"schema_version", "command", "status", "data", "warnings", "errors", "provenance"}
    if not isinstance(payload, dict) or set(payload) != fields:
        _invalid("analysis.json envelope")
    warnings, errors = payload["warnings"], payload["errors"]
    if not isinstance(warnings, list) or any(not isinstance(item, str) for item in warnings):
        _invalid("analysis.json envelope")
    if not isinstance(errors, list):
        _invalid("analysis.json envelope")
    try:
        for item in errors:
            ToolError.model_validate(item)
        # Validate the other fields without building a second list of error models.
        ResultEnvelope.model_validate({**payload, "warnings": [], "errors": []})
    except ValueError:
        _invalid("analysis.json envelope")
    if (
        payload["schema_version"] != "1.0"
        or payload["command"] != "convergence.analyze"
        or payload["status"] != manifest["analysis_status"]
    ):
        _invalid("analysis.json identity")
    data = payload["data"]
    if data is None:
        if payload["status"] != "unknown" or not payload["errors"]:
            _invalid("analysis.json data")
        return
    _check_data(data, request, len(runs))
    points = data["scan_points"]
    if (
        points == []
        and payload["status"] == "unknown"
        and data["assessment"]["reason"] == "comparison_result_invalid"
        and data["assessment"]["outcome"] == "not_assessed"
    ):
        return
    if not isinstance(points, list) or len(points) != len(runs):
        _invalid("analysis.json points")
    for index, (point, run) in enumerate(zip(points, runs, strict=True), 1):
        _check_point(point, run, request, index)
    if data["assessment"]["outcome"] in (
        "condition_met",
        "condition_not_met",
        "sampled_minimum_not_unique",
        "sampled_minimum_bracketed",
        "sampled_minimum_unbracketed",
    ):
        coverage = data["coverage"]
        count = len(runs)
        if (
            coverage["requested_count"] != count
            or coverage["readable_count"] != count
            or coverage["failed_count"] != 0
            or coverage["all_inputs_read"] is not True
            or coverage["analysis_scope"] != "full_request"
        ):
            _invalid("analysis.json decision coverage")
        for point in points:
            if point["read_status"] != "read":
                _invalid("analysis.json decision source")
            for key in ("scan_source", "energy_source"):
                source = point[key]
                if not isinstance(source, dict) or source["path"] is None or source["sha256"] is None:
                    _invalid("analysis.json decision source")
        _check_decision_points(data, request)


def _check_decision_points(data: dict[str, Any], request: dict[str, Any]) -> None:
    points = data["scan_points"]
    assessment = data["assessment"]
    for point in points:
        if any(point[key] is None for key in ("scan_value", "energy_eV", "energy_per_atom_eV", "atom_count")):
            _invalid("analysis.json decision values")
    if request["scan_type"] == "kmesh":
        ordered = sorted(points, key=lambda point: (sum(point["scan_value"]), tuple(point["scan_value"])))
    else:
        ordered = sorted(points, key=lambda point: (point["scan_value"], point["requested_index"]))
    if assessment["sorted_input_indices"] != [point["requested_index"] for point in ordered]:
        _invalid("analysis.json decision order")
    if assessment["outcome"] == "sampled_minimum_bracketed" and (
        assessment["reference_input_index"] is None
        or assessment["candidate_input_index"] != assessment["reference_input_index"]
    ):
        _invalid("analysis.json decision minimum")
    if request["fit_lattice"] and data["lattice_fit"]["status"] == "accepted":
        samples = data["lattice_fit"]["sample_input_indices"]
        values = [points[index - 1]["scan_value"] for index in samples]
        if values[0] <= 0 or any(left >= right for left, right in zip(values, values[1:], strict=False)):
            _invalid("analysis.json accepted lattice fit samples")


def verify_scan_report(config: Config, name: str, *, verify_inputs: bool = False) -> dict[str, Any]:
    _check_report_name(name)
    root = canonical_path(config.security.output_root)
    directory = output_directory(root, COMPUTE_DIR, SCAN_REPORTS_DIR, name, create=False)
    for parent in (root / COMPUTE_DIR, root / COMPUTE_DIR / SCAN_REPORTS_DIR, directory):
        if parent.exists() and not parent.is_dir():
            raise WorkbenchError(ErrorCode.PATH_NOT_DIRECTORY, "Scan report location is not a directory.")
    if not directory.is_dir():
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Scan report is unavailable.")
    limit = config.security.max_file_size_bytes
    manifest = _parse_json(_snapshot(root, directory, "manifest.json", min(limit, 65536)), "manifest.json")
    request, runs, records = _manifest(manifest)
    contents = {}
    for filename, budget in (("analysis.json", 8 * 1024 * 1024), ("points.csv", 1024 * 1024)):
        content = _snapshot(root, directory, filename, min(limit, budget))
        if len(content) != records[filename]["size_bytes"] or sha256_bytes(content) != records[filename]["sha256"]:
            _invalid(f"{filename} hash or size")
        contents[filename] = content
    payload = _parse_json(contents["analysis.json"], "analysis.json")
    _analysis(payload, manifest, request, runs)
    try:
        if _points_csv(payload, runs, request) != contents["points.csv"]:
            _invalid("points.csv projection")
    except (TypeError, KeyError, ValueError):
        _invalid("points.csv projection")
    if verify_inputs:
        _verify_report_inputs(config, runs)
    return {
        "ok": True,
        "report_path": scan_report_relative_path(name),
        "schema_version": "1.0",
        "analysis_status": manifest["analysis_status"],
        "run_count": len(runs),
        "input_archives": "verified" if verify_inputs else "not_checked",
    }


def _verify_report_inputs(config: Config, runs: list[dict[str, Any]]) -> None:
    from .paths import require_allowed_result
    from .service import ComputeService, scan_archive_projection

    # Check the entire request before opening any archive.
    for run in runs:
        try:
            require_allowed_result(config, run["run_id"])
        except WorkbenchError as exc:
            raise WorkbenchError(exc.code, "Could not verify a scan input archive.",
                                 details={"run_id": run["run_id"]}) from None
    service = ComputeService(config)
    for run in runs:
        run_id = run["run_id"]
        try:
            actual = scan_archive_projection(service.verify_scan_input(run_id))
            expected_files = {item["name"]: (item["size_bytes"], item["sha256"]) for item in run["files"]}
            actual_files = {item["name"]: (item["size_bytes"], item["sha256"]) for item in actual["files"]}
            if expected_files != actual_files or any(
                actual[key] != run[key] for key in run if key != "files"
            ):
                raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Scan input does not match the report.")
        except WorkbenchError as exc:
            raise WorkbenchError(exc.code, "Could not verify a scan input archive.",
                                 details={"run_id": run_id}) from None


_LIST_ENTRY_LIMIT = 10_000
_LIST_PAGE_LIMIT = 100
_REPORT_FILES = ("manifest.json", "analysis.json", "points.csv")


def _check_list_candidate_directory(root: Path, directory: Path) -> None:
    reject_link_chain(root, directory)
    try:
        mode = directory.stat(follow_symlinks=False).st_mode
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect a scan report.") from None
    if not stat.S_ISDIR(mode):
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Scan report directory is unavailable.")


def _list_report_candidate(root: Path, directory: Path, name: str, limit: int) -> dict[str, Any] | None:
    _check_list_candidate_directory(root, directory)
    missing = 0
    for filename in _REPORT_FILES:
        path = directory / filename
        reject_link_chain(root, path)
        try:
            mode = path.stat(follow_symlinks=False).st_mode
        except FileNotFoundError:
            missing += 1
            continue
        except OSError:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect a scan report file.") from None
        if not stat.S_ISREG(mode):
            raise WorkbenchError(ErrorCode.PATH_NOT_FILE, "A scan report member is not a regular file.")
    if missing == len(_REPORT_FILES):
        _check_list_candidate_directory(root, directory)
        return None
    if missing:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "A scan report member is unavailable.")
    manifest = _parse_json(_snapshot(root, directory, "manifest.json", min(limit, 65536)), "manifest.json")
    request, runs, _records = _manifest(manifest)
    return {"name": name, "created_at": datetime.fromisoformat(manifest["created_at"]).isoformat(),
            "scan_type": request["scan_type"], "analysis_status": manifest["analysis_status"],
            "run_count": len(runs)}


def list_scan_reports(config: Config, *, after: str | None = None) -> dict[str, Any]:
    """Discover saved reports without opening their data or input archives."""
    if after is not None:
        _check_report_name(after)
    empty: dict[str, Any] = {"ok": True, "verification": "not_checked", "reports": [], "issues": [], "next_after": None}
    root = canonical_path(config.security.output_root)
    directory = output_directory(root, COMPUTE_DIR, SCAN_REPORTS_DIR, create=False)
    for parent in (root, root / COMPUTE_DIR, directory):
        try:
            mode = parent.stat().st_mode
        except FileNotFoundError:
            return empty
        except OSError:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not inspect the scan reports directory.") from None
        if not stat.S_ISDIR(mode):
            raise WorkbenchError(ErrorCode.PATH_NOT_DIRECTORY, "Scan reports location is not a directory.")
    candidates = []
    try:
        with os.scandir(directory) as entries:
            for count, entry in enumerate(entries, 1):
                if count > _LIST_ENTRY_LIMIT:
                    raise WorkbenchError(ErrorCode.COMPUTE_RESULT_INVALID, "Scan reports directory entry limit exceeded.",
                                         details={"reason": "directory_entry_limit", "limit": _LIST_ENTRY_LIMIT})
                name = entry.name
                try:
                    _check_report_name(name)
                except WorkbenchError:
                    continue
                if after is not None and name <= after:
                    continue
                path = directory / name
                if is_link_like(path):
                    candidates.append(name)
                    continue
                try:
                    if stat.S_ISDIR(entry.stat(follow_symlinks=False).st_mode):
                        candidates.append(name)
                except OSError:
                    candidates.append(name)
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not enumerate scan reports.") from None
    reject_link_chain(root, root / COMPUTE_DIR / SCAN_REPORTS_DIR)
    candidates.sort()
    page_limit = min(_LIST_PAGE_LIMIT, config.security.max_scan_results)
    page = candidates[:page_limit]
    for name in page:
        try:
            report = _list_report_candidate(root, directory / name, name, config.security.max_file_size_bytes)
            if report is not None:
                empty["reports"].append(report)
        except WorkbenchError as exc:
            empty["issues"].append({"name": name, "code": exc.code})
    if len(candidates) > page_limit:
        empty["next_after"] = page[-1]
    return empty
