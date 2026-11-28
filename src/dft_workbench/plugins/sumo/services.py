"""Guarded inputs, fixed subprocess, manifests, and independent readback."""

from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope
from ...core.runtime import WORKBENCH_VERSION
from ...core.security import is_within, resolve_within, sha256_file


def _json(path, data):
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)


def _identity(path):
    stat = path.stat()
    parent = path.parent.stat()
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, parent.st_dev, parent.st_ino)


class SumoService:
    def __init__(self, context):
        self.ctx = context

    def _output(self, relative):
        return resolve_within(
            self.ctx.output_root,
            relative,
            must_be_file=True,
            max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
        )

    def plot(self, params):
        p = dict(params)
        kinds = p["plot_types"]
        for key in ("plot_types", "formats"):
            if len(p[key]) != len(set(p[key])):
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Figure types and formats must be unique.")
        for key in ("energy_min_ev", "energy_max_ev", "energy_zero_ev"):
            if key in p and not math.isfinite(p[key]):
                raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Energy values must be finite.")
        if p["energy_min_ev"] >= p["energy_max_ev"]:
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Energy window must have increasing bounds.")
        use_scf = p["energy_reference"] == "scf_fermi"
        if use_scf and ("scf_path" not in p or "energy_zero_ev" in p):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "scf_fermi requires scf_path and no explicit energy zero.")
        if not use_scf and ("energy_zero_ev" not in p or "scf_path" in p):
            raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "explicit requires energy_zero_ev and no scf_path.")
        required = {}
        if set(kinds) & {"band", "band_dos"}:
            required["band"] = ("vasprun.xml", "KPOINTS")
        if set(kinds) & {"dos", "element_pdos", "orbital_pdos", "band_dos"}:
            required["dos"] = ("vasprun.xml",)
        if use_scf:
            required["scf"] = ("OUTCAR", "vasprun.xml")
        if any(role + "_path" not in p for role in required):
            raise WorkbenchError(
                ErrorCode.ARGUMENT_INVALID, "Requested figures require the corresponding calculation paths."
            )

        sources = []
        for role, names in required.items():
            directory = p[role + "_path"]
            self.ctx.workspaces.resolve(p["workspace_id"], directory, must_be_dir=True, allow_root=True)
            for name in names:
                relative = name if directory == "." else directory + "/" + name
                path = self.ctx.resolve_workspace_file(p["workspace_id"], relative)
                sources.append((role, name, relative, path, sha256_file(path), _identity(path)))

        options = self.ctx.config.plugin_options("sumo")
        python = options.get("python_executable", sys.executable)
        timeout = options.get("timeout_seconds", 100)
        if not isinstance(python, str) or not Path(python).is_absolute() or not Path(python).is_file():
            raise WorkbenchError(
                ErrorCode.CONFIG_INVALID, "Configure an existing absolute Sumo Python executable locally."
            )
        if type(timeout) is not int or not 1 <= timeout < self.ctx.config.mcp.request_timeout_seconds:
            raise WorkbenchError(
                ErrorCode.CONFIG_INVALID, "Sumo timeout must be positive and below the MCP request timeout."
            )

        run_id = p.get("run_id") or datetime.now(UTC).strftime("%Y%m%dT%H%M%S-") + uuid.uuid4().hex[:8]
        base = f"plots/{run_id}"
        # Reject both an existing run and an output root nested inside any input calculation.
        if any(is_within(path.parent, self.ctx.output_root) for _, _, _, path, _, _ in sources):
            raise WorkbenchError(
                ErrorCode.PATH_OUTSIDE_WORKSPACE, "Plot output must be separate from calculation directories."
            )
        self.ctx.output_root.mkdir(parents=True, exist_ok=True)
        run = resolve_within(self.ctx.output_root, base, must_exist=False)
        try:
            run.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Plot run already exists; choose a new run_id.") from None
        marker = run / "manifest.json"
        inputs = run / ".inputs"
        inputs.mkdir()
        staged = []
        try:
            for role, name, _, path, digest, identity in sources:
                if _identity(path) != identity or sha256_file(path) != digest:
                    raise WorkbenchError(
                        ErrorCode.PLOT_VERIFICATION_FAILED, "Input or its parent changed before snapshot preparation."
                    )
                target = inputs / role / name
                target.parent.mkdir(exist_ok=True)
                staged.append(target)
                shutil.copyfile(path, target)
                if sha256_file(target) != digest or _identity(path) != identity or sha256_file(path) != digest:
                    raise WorkbenchError(
                        ErrorCode.PLOT_VERIFICATION_FAILED, "Input changed during snapshot preparation."
                    )
            request = {"parameters": p, "input_root": str(inputs), "output_root": str(run)}
            request_path = run / ".request.json"
            _json(request_path, request)
            env = os.environ.copy()
            for name in ("MPLCONFIGDIR", "TMP", "TEMP", "TMPDIR"):
                local = run / (".mpl" if name == "MPLCONFIGDIR" else ".tmp")
                local.mkdir(exist_ok=True)
                env[name] = str(local)
            env["MPLBACKEND"] = "Agg"
            try:
                completed = subprocess.run(
                    [python, "-I", str(Path(__file__).with_name("worker.py")), str(request_path)],
                    cwd=run,
                    env=env,
                    capture_output=True,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise WorkbenchError(
                    ErrorCode.PLOT_TIMEOUT, "Sumo exceeded its configured time limit; no success was recorded."
                ) from None
            except OSError:
                raise WorkbenchError(
                    ErrorCode.PLOT_BACKEND_UNAVAILABLE, "Could not start the configured Sumo Python worker."
                ) from None
            if not (run / ".result.json").is_file():
                raise WorkbenchError(ErrorCode.PLOT_BACKEND_FAILED, "Sumo worker exited without a valid result.")
            result_path = self._output(base + "/.result.json")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if completed.returncode == 0 and result.get("ok") and result.get("route_to_typed_operations"):
                return self._plot_with_typed_operations(p, kinds, result["route_to_typed_operations"], run_id, base, run, sources)
            if not result.get("ok") or completed.returncode:
                code = result.get("error", "PLOT_BACKEND_FAILED")
                if code not in {"PLOT_BACKEND_UNAVAILABLE", "CALCULATION_INVALID", "PLOT_VERIFICATION_FAILED"}:
                    code = "PLOT_BACKEND_FAILED"
                raise WorkbenchError(
                    code,
                    "Sumo could not complete this plot; check dependencies, XML data and calculation compatibility.",
                )
            if any(_identity(path) != identity or sha256_file(path) != digest for _, _, _, path, digest, identity in sources):
                raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Input or its parent changed during plotting.")
            _json(run / "plot.json", p)
            files = []
            for name in result["files"] + ["plot.json", "validation.json"]:
                path = self._output(base + "/" + name)
                files.append(
                    {"relative_path": base + "/" + name, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}
                )
            manifest = {
                "schema_version": "1.0",
                "kind": "sumo.plot",
                "workbench_version": WORKBENCH_VERSION,
                "plugin_name": "sumo",
                "plugin_version": "0.1.0",
                "run_id": run_id,
                "created_at": datetime.now(UTC).isoformat(),
                "workspace_id": p["workspace_id"],
                "status": "partial" if result["warnings"] else "ok",
                "warnings": result["warnings"],
                "backend_versions": result["versions"],
                "science": result["science"],
                "source_files": [
                    {"relative_path": relative, "role": role, "size_bytes": path.stat().st_size, "sha256": digest}
                    for role, _, relative, path, digest, _ in sources
                ],
                "source_hashes_unchanged": True,
                "output_files": files,
                "validation_path": base + "/validation.json",
            }
            _json(marker, manifest)
            checked = self.validate(base + "/manifest.json")
            if not checked.data["verified"]:
                raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Plot output readback did not verify.")
            return ResultEnvelope(
                command="sumo.plot",
                status=manifest["status"],
                warnings=result["warnings"],
                data={
                    "run_id": run_id,
                    "manifest_path": base + "/manifest.json",
                    "files": [item["relative_path"] for item in files],
                    "verified": True,
                    "science": result["science"],
                    "visual_reviewed": False,
                },
            )
        finally:
            # Only remove our small, explicitly staged snapshots, never source directories.
            for path in staged:
                path.unlink(missing_ok=True)
            for role in required:
                folder = inputs / role
                if folder.is_dir():
                    folder.rmdir()
            inputs.rmdir()
            for name in (".request.json", ".result.json", ".lock"):
                (run / name).unlink(missing_ok=True)

    def _plot_with_typed_operations(self, p, kinds, route, run_id, base, run, sources):
        """Route spin/SOC/hybrid inputs through the typed Sumo API adapter."""
        from .operation_services import SumoOperationService

        def relative_xml(role):
            directory = p[f"{role}_path"].replace("\\", "/")
            return "vasprun.xml" if directory == "." else f"{directory.rstrip('/')}/vasprun.xml"

        for _, _, _, path, digest, identity in sources:
            if _identity(path) != identity or sha256_file(path) != digest:
                raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Input or its parent changed before Sumo routing.")

        service = SumoOperationService(self.ctx)
        component_manifests = []
        copied_outputs = []
        components = []
        formats = list(p["formats"])
        zero = route["energy_zero_ev"]
        for index, kind in enumerate(kinds):
            if kind in {"band", "band_dos"}:
                operation = "bandplot"
                parameters = {
                    "filenames": [relative_xml("band")],
                    "code": "vasp",
                    "zero_energy": zero,
                    "zero_line": True,
                    "ymin": p["energy_min_ev"],
                    "ymax": p["energy_max_ev"],
                    "width": 10 if kind == "band_dos" else 7.4,
                    "height": 4.8,
                }
                if kind == "band_dos":
                    parameters["dos_file"] = relative_xml("dos")
            else:
                operation = "dosplot"
                parameters = {
                    "filename": relative_xml("dos"),
                    "code": "vasp",
                    "shift": False,
                    "zero_energy": zero,
                    "zero_line": True,
                    "xmin": p["energy_min_ev"],
                    "xmax": p["energy_max_ev"],
                    "width": 7.4,
                    "height": 4.8,
                    "total_only": kind == "dos",
                    "plot_total": kind == "dos",
                }
            component_run_id = f"legacy-{uuid.uuid4().hex[:20]}-{index + 1}"
            parameters.update(
                {
                    "workspace_id": p["workspace_id"],
                    "run_id": component_run_id,
                    "image_format": formats[0],
                    "_server_image_formats": formats,
                    "dpi": 600,
                }
            )
            result = service.run(operation, parameters)
            component_manifests.append(result.data["manifest_path"])
            components.append(
                {
                    "plot_type": kind,
                    "operation": operation,
                    "manifest_path": result.data["manifest_path"],
                    "numeric_readback": result.data["numeric_readback"],
                }
            )
            operation_run = self._output(result.data["manifest_path"]).parent
            if not is_within(self.ctx.output_root / "sumo", operation_run):
                raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "A routed Sumo run escaped its output root.")
            for source_relative in result.data["files"]:
                source = self._output(source_relative)
                if not is_within(operation_run, source) or source.is_symlink():
                    raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "A routed Sumo artifact escaped its run.")
                if source.name == "plot_data.json":
                    target_relative = f"{base}/data/{kind}.plot_data.json"
                elif source.suffix.casefold().lstrip(".") in formats:
                    target_relative = f"{base}/figures/{kind}.{source.suffix.lstrip('.').casefold()}"
                else:
                    continue
                target = resolve_within(self.ctx.output_root, target_relative, must_exist=False)
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                copied_outputs.append(target_relative)

        for _, _, _, path, digest, identity in sources:
            if _identity(path) != identity or sha256_file(path) != digest:
                raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Input or its parent changed during Sumo routing.")

        warnings = list(route.get("warnings", [])) + [
            "Spin-polarized, SOC or hybrid input was routed to the fixed Sumo operations API.",
            "Routed figures use Sumo operation defaults; presentation and projected-channel semantics may differ from the legacy renderer.",
            "File integrity and plot-data readback passed; scientific validity and visual acceptance remain unassessed.",
        ]
        science = {
            "energy_reference": route["science"]["energy_reference"],
            "units": route["science"]["units"],
            "formula": route["science"]["formula"],
            "vasp_versions": route["science"]["vasp_versions"],
            "routed_features": route["features"],
            "assumptions": [
                "The legacy common-structure and Hamiltonian checks passed before routing.",
                "Operation-specific scientific interpretation was not assessed.",
            ],
        }
        _json(run / "plot.json", p)
        validation_path = f"{base}/validation.json"
        _json(
            run / "validation.json",
            {
                "numeric_readback": all(item["numeric_readback"] for item in components),
                "scientific_status": "not_assessed",
                "visual_reviewed": False,
                "components": components,
            },
        )
        output_files = []
        for relative in [*copied_outputs, f"{base}/plot.json", validation_path]:
            path = self._output(relative)
            output_files.append(
                {"relative_path": relative, "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}
            )
        if len(output_files) < 3:
            raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Routed Sumo operations produced no verifiable figures.")
        versions = {}
        if component_manifests:
            component = json.loads(self._output(component_manifests[0]).read_text(encoding="utf-8"))
            versions = component.get("backend_versions", {})
        manifest = {
            "schema_version": "1.0",
            "kind": "sumo.plot",
            "workbench_version": WORKBENCH_VERSION,
            "plugin_name": "sumo",
            "plugin_version": "0.1.0",
            "run_id": run_id,
            "created_at": datetime.now(UTC).isoformat(),
            "workspace_id": p["workspace_id"],
            "status": "partial",
            "scientific_status": "not_assessed",
            "warnings": warnings,
            "backend_versions": versions,
            "science": science,
            "source_files": [
                {"relative_path": relative, "role": role, "size_bytes": path.stat().st_size, "sha256": digest}
                for role, _, relative, path, digest, _ in sources
            ],
            "source_hashes_unchanged": True,
            "output_files": output_files,
            "component_manifests": component_manifests,
            "validation_path": validation_path,
        }
        _json(run / "manifest.json", manifest)
        checked = self.validate(f"{base}/manifest.json")
        if not checked.data["verified"]:
            raise WorkbenchError(ErrorCode.PLOT_VERIFICATION_FAILED, "Routed Sumo output readback did not verify.")
        return ResultEnvelope(
            command="sumo.plot",
            status="partial",
            warnings=warnings,
            data={
                "run_id": run_id,
                "manifest_path": f"{base}/manifest.json",
                "files": [item["relative_path"] for item in output_files],
                "verified": True,
                "science": science,
                "scientific_status": "not_assessed",
                "visual_reviewed": False,
                "component_manifests": component_manifests,
            },
        )

    def validate(self, manifest_path):
        try:
            candidate = self._output(manifest_path)
            header = json.loads(candidate.read_text(encoding="utf-8"))
            if not isinstance(header, dict):
                raise ValueError
            if header.get("kind") == "sumo.operation":
                from .operation_services import SumoOperationService

                return SumoOperationService(self.ctx).validate_manifest(manifest_path)
            path = self._output(manifest_path)
            manifest = json.loads(path.read_text(encoding="utf-8"))
            files = manifest["output_files"]
            if (
                manifest["schema_version"] != "1.0"
                or manifest["kind"] != "sumo.plot"
                or not isinstance(files, list)
                or not 3 <= len(files) <= 32
            ):
                raise ValueError
            paths = [item["relative_path"] for item in files]
            if len(paths) != len(set(paths)) or manifest["validation_path"] not in paths:
                raise ValueError
            checks = []
            for item in files:
                if (
                    not isinstance(item["size_bytes"], int)
                    or item["size_bytes"] <= 0
                    or re.fullmatch(r"[0-9a-f]{64}", item["sha256"]) is None
                ):
                    raise ValueError
                # Each declared output belongs to this run, not just to the global output root.
                try:
                    output = self._output(item["relative_path"])
                    if not is_within(path.parent, output):
                        raise ValueError
                    valid = output.stat().st_size == item["size_bytes"] and sha256_file(output) == item["sha256"]
                    if valid and output.suffix == ".csv":
                        with output.open(encoding="utf-8", newline="") as handle:
                            rows = csv.reader(handle)
                            header = next(rows)
                            count = 0
                            for row in rows:
                                valid = valid and len(row) == len(header) and all(math.isfinite(float(v)) for v in row)
                                count += 1
                            valid = valid and count > 0
                except WorkbenchError as exc:
                    if exc.code in {"FILE_UNREADABLE"}:
                        valid = False
                    else:
                        raise
                checks.append({"relative_path": item["relative_path"], "verified": valid})
            readback = False
            if any(item["relative_path"] == manifest["validation_path"] and item["verified"] for item in checks):
                validation = json.loads(self._output(manifest["validation_path"]).read_text(encoding="utf-8"))
                if not isinstance(validation, dict):
                    raise ValueError
                readback = validation.get("numeric_readback") is True
            verified = all(item["verified"] for item in checks) and readback
            component_checks = []
            if "component_manifests" in manifest:
                from .operation_services import SumoOperationService

                component_service = SumoOperationService(self.ctx)
                component_checks = [
                    component_service.validate_manifest(path).data["verified"]
                    for path in manifest["component_manifests"]
                ]
                verified = verified and bool(component_checks) and all(component_checks)
                readback = readback and bool(component_checks) and all(component_checks)
        except (KeyError, TypeError, ValueError, StopIteration, OSError):
            raise WorkbenchError(
                ErrorCode.PLOT_MANIFEST_INVALID, "Plot manifest or numerical evidence is malformed."
            ) from None
        return ResultEnvelope(
            command="sumo.validate",
            status="ok" if verified else "partial",
            data={
                "verified": verified,
                "files": checks,
                "numeric_readback": readback,
                "scientific_status": manifest.get("scientific_status", manifest["status"]),
                "visual_reviewed": False,
            },
        )
