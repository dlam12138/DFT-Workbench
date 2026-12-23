"""Guarded input lifecycle for the six public Sumo operations."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope
from ...core.security import is_within, resolve_within, sha256_file
from .artifact_validation import validate_artifacts
from .diagnostics import safe_worker_failure, sanitize_probe_payload
from .operation_catalog import (
    _ALIASES,
    _SERVER_MANAGED,
    _STRUCTURED,
    build_capabilities_response,
    build_operation_manifest,
    build_operation_warnings,
)
from .operation_inputs import (
    _MAX_INPUT_FILE_BYTES,
    _MAX_INPUT_FILES,
    _MAX_UNCOMPRESSED_BYTES,
    _OPERATIONS,
    _raise,
    check_operation_parameters,
    collect_operation_sources,
    stage_operation_snapshots,
    verify_sources_unchanged,
)

# Keep _MAX_INPUT_TOTAL_BYTES, subprocess.run, and __file__ on this module so
# isolated worker and budget tests can patch them directly.
_MAX_INPUT_TOTAL_BYTES = 500 * 1024 * 1024
_MAX_RESULT_BYTES = 2 * 1024 * 1024
_MAX_OUTPUTS = 100
_MAX_OUTPUT_BYTES = 500 * 1024 * 1024

_PROBE_CACHE: dict[tuple[object, ...], dict] = {}
_ORIGINAL_SUBPROCESS_RUN = subprocess.run

__all__ = [
    "SumoOperationService",
    "_ALIASES",
    "_MAX_INPUT_FILES",
    "_MAX_INPUT_FILE_BYTES",
    "_MAX_INPUT_TOTAL_BYTES",
    "_MAX_OUTPUTS",
    "_MAX_OUTPUT_BYTES",
    "_MAX_RESULT_BYTES",
    "_MAX_UNCOMPRESSED_BYTES",
    "_OPERATIONS",
    "_ORIGINAL_SUBPROCESS_RUN",
    "_ORIGINAL_VALIDATE_MANIFEST",
    "_PROBE_CACHE",
    "_SERVER_MANAGED",
    "_STRUCTURED",
]


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


def _site_packages_dir(python_path: Path) -> Path:
    resolved_py = python_path.resolve()
    candidates: list[Path] = []
    for base in (python_path, resolved_py):
        candidates.append(base.parent.parent / "Lib" / "site-packages")
        candidates.append(base.parent / "Lib" / "site-packages")
        lib_dir = base.parent.parent / "lib"
        candidates.append(lib_dir / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages")
        if lib_dir.is_dir():
            candidates.extend(sorted(lib_dir.glob("python*/site-packages")))
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return resolved_py.parent.parent / "Lib" / "site-packages"


class SumoOperationService:
    """Execute isolated Sumo 3 operations and validate schema 2.0 output manifests."""

    def __init__(self, context):
        self.ctx = context

    def _backend(self):
        options = self.ctx.config.plugin_options("sumo")
        python = options.get("python_executable", sys.executable)
        timeout = options.get("timeout_seconds", 100)
        if not isinstance(python, str) or not Path(python).is_absolute() or not Path(python).is_file():
            _raise(ErrorCode.PLOT_BACKEND_UNAVAILABLE, "Configure an existing Sumo Python executable locally.")
        if type(timeout) is not int or not 1 <= timeout < self.ctx.config.mcp.request_timeout_seconds:
            _raise(ErrorCode.CONFIG_INVALID, "Sumo timeout must be positive and below the MCP request timeout.")
        return python, timeout

    def _resolve(self, workspace_id, relative, *, optional=False):
        path = self.ctx.workspaces.resolve(
            workspace_id,
            relative,
            must_exist=not optional,
            must_be_file=not optional,
        )
        if optional and not path.exists():
            return None
        if not path.is_file():
            _raise(ErrorCode.PATH_NOT_FILE, "A Sumo input path must identify a regular file.")
        return path

    def _relative(self, workspace_id, path):
        root = self.ctx.workspaces.get(workspace_id).root
        return path.relative_to(root).as_posix()

    def _candidate(self, workspace_id, parent, name):
        root = self.ctx.workspaces.get(workspace_id).root
        candidate = parent / name
        try:
            relative = candidate.relative_to(root).as_posix()
        except ValueError:
            return None
        return self._resolve(workspace_id, relative, optional=True)

    def _make_sources(self, operation, p, workspace_id):
        return collect_operation_sources(
            operation,
            p,
            workspace_id,
            resolve_fn=self._resolve,
            relative_fn=self._relative,
            candidate_fn=self._candidate,
            max_total_bytes=_MAX_INPUT_TOTAL_BYTES,
        )

    def _probe(self, python, timeout):
        worker = Path(__file__).with_name("worker.py")
        python_path = Path(python)
        cache_key: tuple[object, ...] | None = None
        if subprocess.run is _ORIGINAL_SUBPROCESS_RUN:
            python_sig = _stat_sig(python_path)
            if python_sig is not None:
                resolved_py = python_path.resolve()
                site_dir = _site_packages_dir(python_path)
                cache_key = (
                    str(python_path),
                    str(resolved_py),
                    timeout,
                    str(worker),
                    python_sig,
                    _stat_sig(worker),
                    _stat_sig(worker.with_name("operations_worker.py")),
                    _stat_sig(worker.with_name("diagnostics.py")),
                    _stat_sig(site_dir),
                    os.environ.get("PATH", ""),
                    os.environ.get("PYTHONPATH", ""),
                )
                cached = _PROBE_CACHE.get(cache_key)
                if cached is not None:
                    return sanitize_probe_payload(cached)
        with tempfile.TemporaryDirectory(prefix="dftw-sumo-probe-") as temp:
            local = Path(temp)
            mpl = local / "mpl"
            mpl.mkdir()
            env = os.environ.copy()
            env.update({"MPLCONFIGDIR": str(mpl), "TMP": str(local), "TEMP": str(local), "TMPDIR": str(local)})
            env["MPLBACKEND"] = "Agg"
            try:
                completed = subprocess.run(
                    [python, "-I", str(worker), "--probe"],
                    cwd=local,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=min(timeout, 45),
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                return {"available": False, "reason_code": "backend_probe_failed", "operations": {}}
            if completed.returncode or len(completed.stdout) > _MAX_RESULT_BYTES:
                return {"available": False, "reason_code": "backend_probe_failed", "operations": {}}
            try:
                result = json.loads(completed.stdout.decode("utf-8"))
            except (UnicodeError, ValueError, RecursionError):
                return {"available": False, "reason_code": "backend_probe_invalid", "operations": {}}
            sanitized = sanitize_probe_payload(result)
            if cache_key is not None:
                if len(_PROBE_CACHE) >= 8:
                    _PROBE_CACHE.clear()
                _PROBE_CACHE[cache_key] = sanitized
            return sanitize_probe_payload(sanitized)

    def capabilities(self, params):
        requested = params.get("operation")
        probe = {"available": False, "reason_code": "backend_not_configured", "operations": {}}
        try:
            python, timeout = self._backend()
            probe = sanitize_probe_payload(self._probe(python, timeout))
        except WorkbenchError:
            pass
        return build_capabilities_response(self.ctx.runtime.registry, probe, requested)

    def run(self, operation, params):
        if operation not in _OPERATIONS:
            _raise(ErrorCode.ARGUMENT_INVALID, "Unknown Sumo operation.")
        p = dict(params)
        workspace_id = p["workspace_id"]
        check_operation_parameters(operation, p)
        formats = p.get("image_formats")
        if formats is not None and len(formats) != len(set(formats)):
            _raise(ErrorCode.ARGUMENT_INVALID, "image_formats must be unique.")
        if operation == "bandstats" and p.get("temperature") is not None:
            _raise(ErrorCode.ARGUMENT_INVALID, "Sumo 3.0.0 does not implement the bandstats temperature option.")
        sources, _groups, mapped, completeness = self._make_sources(operation, p, workspace_id)
        if not sources:
            _raise(ErrorCode.ARGUMENT_INVALID, "At least one explicit Sumo input file is required.")
        python, timeout = self._backend()
        if any(is_within(self.ctx.output_root, item["path"]) for item in sources) or any(
            is_within(item["path"].parent, self.ctx.output_root) for item in sources
        ):
            _raise(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Sumo output must be separate from every input calculation.")
        run_id = p.get("run_id") or datetime.now(UTC).strftime("%Y%m%dT%H%M%S-") + uuid.uuid4().hex[:8]
        base = f"sumo/{run_id}"
        self.ctx.output_root.mkdir(parents=True, exist_ok=True)
        run = resolve_within(self.ctx.output_root, base, must_exist=False)
        try:
            run.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            _raise(ErrorCode.OUTPUT_EXISTS, "This Sumo run already exists; choose a new run_id.")
        inputs_root = run / ".inputs"
        inputs_root.mkdir()
        try:
            stage_operation_snapshots(sources, inputs_root, max_total_bytes=_MAX_INPUT_TOTAL_BYTES)
            path_inputs = {key: [item["snapshot_path"] for item in items] for key, items in mapped.items()}
            if operation == "optplot":
                path_inputs["band_gap_indices"] = [item["index"] for item in mapped.get("band_gap_files", [])]
            # Ordered groups are preserved for parallel filename/code arrays.
            request = {
                "kind": "sumo.operation",
                "operation": operation,
                "parameters": p,
                "inputs": path_inputs,
                "output_root": str(run),
            }
            request_path = run / ".request.json"
            request_path.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False), encoding="utf-8")
            env = os.environ.copy()
            for name, folder in (("MPLCONFIGDIR", ".mpl"), ("TMP", ".tmp"), ("TEMP", ".tmp"), ("TMPDIR", ".tmp")):
                local = run / folder
                local.mkdir(exist_ok=True)
                env[name] = str(local)
            env["MPLBACKEND"] = "Agg"
            env["HDF5_PLUGIN_PATH"] = ""
            worker = Path(__file__).with_name("worker.py")
            try:
                completed = subprocess.run(
                    [python, "-I", str(worker), str(request_path)],
                    cwd=run,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                _raise(ErrorCode.PLOT_TIMEOUT, "Sumo exceeded its configured time limit; no success was recorded.")
            except OSError:
                _raise(ErrorCode.PLOT_BACKEND_UNAVAILABLE, "Could not start the configured Sumo Python worker.")
            result_path = run / ".result.json"
            if not result_path.is_file() or result_path.stat().st_size > _MAX_RESULT_BYTES:
                _raise(ErrorCode.PLOT_BACKEND_FAILED, "Sumo worker exited without a bounded result.")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if not result.get("ok") or completed.returncode:
                code, reason_code = safe_worker_failure(result.get("error"), result.get("reason_code"))
                details = {"reason_code": reason_code} if reason_code is not None else None
                _raise(code, "Sumo could not complete this operation. Input data, API compatibility and dependencies may need review.", details)
            current_sources = verify_sources_unchanged(sources, workspace_id, resolve_fn=self._resolve)
            del path_inputs
            shutil.rmtree(inputs_root)
            for name in (".mpl", ".tmp"):
                shutil.rmtree(run / name, ignore_errors=True)
            (run / ".request.json").unlink(missing_ok=True)
            (run / ".result.json").unlink(missing_ok=True)
            output_files = []
            for name in result["files"]:
                path = resolve_within(
                    self.ctx.output_root,
                    f"{base}/{name}",
                    must_be_file=True,
                    max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
                )
                if not is_within(run, path) or path.is_symlink():
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo output escaped its isolated run.")
                output_files.append(
                    {"relative_path": f"{base}/{name}", "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}
                )
                if len(output_files) > _MAX_OUTPUTS or sum(item["size_bytes"] for item in output_files) > _MAX_OUTPUT_BYTES:
                    _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo output exceeds its declared size limit.")
            if not any(item["relative_path"] == f"{base}/validation.json" for item in output_files):
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo did not produce a numerical validation record.")
            validation_path = f"{base}/validation.json"
            try:
                readback = validate_artifacts(operation, {Path(item["relative_path"]).relative_to(base).as_posix(): self.ctx.output_root / item["relative_path"] for item in output_files}, p)
            except (ValueError, KeyError, TypeError, OSError):
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo required artifacts or numerical readback did not verify.")
            warnings, capability_warnings = build_operation_warnings(operation, p, result, completeness)
            manifest = build_operation_manifest(
                operation=operation,
                run_id=run_id,
                workspace_id=workspace_id,
                p=p,
                result=result,
                current_sources=current_sources,
                completeness=completeness,
                output_files=output_files,
                validation_path=validation_path,
                warnings=warnings,
                capability_warnings=capability_warnings,
                readback=readback,
            )
            (run / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            if SumoOperationService.validate_manifest is _ORIGINAL_VALIDATE_MANIFEST:
                checked = self._validate_manifest_impl(
                    f"{base}/manifest.json",
                    preverified=(output_files, readback),
                )
            else:
                checked = self.validate_manifest(f"{base}/manifest.json")
            if not checked.data["verified"]:
                _raise(ErrorCode.PLOT_VERIFICATION_FAILED, "Sumo manifest readback did not verify.")
            return ResultEnvelope(
                command=f"sumo.{operation}",
                status="partial",
                warnings=manifest["warnings"],
                data={
                    "run_id": run_id,
                    "manifest_path": f"{base}/manifest.json",
                    "files": [item["relative_path"] for item in output_files],
                    "verified": True,
                    "numeric_readback": True,
                    "scientific_status": "not_assessed",
                    "visual_reviewed": manifest["visual_reviewed"],
                    "resolved_parameters": result["metadata"],
                    "capability_status": manifest["capability_status"],
                    "input_completeness": completeness,
                },
            )
        finally:
            # The only recursive cleanup target is this operation's newly-created snapshot.
            if inputs_root.exists():
                shutil.rmtree(inputs_root, ignore_errors=True)
            for name in (".mpl", ".tmp"):
                shutil.rmtree(run / name, ignore_errors=True)
            for name in (".request.json", ".result.json"):
                (run / name).unlink(missing_ok=True)

    def validate_manifest(self, manifest_path):
        return self._validate_manifest_impl(manifest_path)

    def _validate_manifest_impl(self, manifest_path, *, preverified=None):
        try:
            path = resolve_within(
                self.ctx.output_root,
                manifest_path,
                must_be_file=True,
                max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
            )
            manifest = json.loads(path.read_text(encoding="utf-8"))
            files = manifest["output_files"]
            if (
                manifest["schema_version"] != "2.0"
                or manifest["kind"] != "sumo.operation"
                or manifest["operation"] not in _OPERATIONS
                or not isinstance(files, list)
                or not 1 <= len(files) <= _MAX_OUTPUTS
            ):
                raise ValueError
            names = [item["relative_path"] for item in files]
            if len(names) != len(set(names)) or manifest["validation_path"] not in names:
                raise ValueError
            checks = []
            preverified_by_rel = (
                {item["relative_path"]: item for item in preverified[0]} if preverified is not None else None
            )
            for item in files:
                if type(item["size_bytes"]) is not int or item["size_bytes"] <= 0 or len(item["sha256"]) != 64:
                    raise ValueError
                if preverified_by_rel is not None:
                    cached_item = preverified_by_rel.get(item["relative_path"])
                    valid = (
                        cached_item is not None
                        and cached_item["size_bytes"] == item["size_bytes"]
                        and cached_item["sha256"] == item["sha256"]
                    )
                    checks.append({"relative_path": item["relative_path"], "verified": valid})
                    continue
                output = resolve_within(
                    self.ctx.output_root,
                    item["relative_path"],
                    must_be_file=True,
                    max_file_size_bytes=self.ctx.config.security.max_file_size_bytes,
                )
                if not is_within(path.parent, output) or output.is_symlink():
                    raise ValueError
                valid = output.stat().st_size == item["size_bytes"] and sha256_file(output) == item["sha256"]
                checks.append({"relative_path": item["relative_path"], "verified": valid})
            if sum(item["size_bytes"] for item in files) > _MAX_OUTPUT_BYTES:
                raise ValueError
            guarded = {self.ctx.output_root.joinpath(item["relative_path"]).relative_to(path.parent).as_posix(): self.ctx.output_root / item["relative_path"] for item in files}
            validation_ok = False
            numeric = None
            if all(item["verified"] for item in checks):
                if preverified is not None:
                    numeric = preverified[1]
                    validation_ok = True
                else:
                    try:
                        numeric = validate_artifacts(
                            manifest["operation"], guarded, manifest.get("parameters", {}),
                            resolved_parameters=manifest.get("resolved_parameters") or {},
                        )
                        validation_ok = True
                    except (ValueError, KeyError, TypeError, OSError):
                        validation_ok = False
            verified = all(item["verified"] for item in checks) and validation_ok
        except (KeyError, TypeError, ValueError, OSError):
            _raise(ErrorCode.PLOT_MANIFEST_INVALID, "Sumo operation manifest is malformed or references invalid files.")
        return ResultEnvelope(
            command="sumo.validate",
            status="ok" if verified else "partial",
            data={
                "verified": verified,
                "files": checks,
                "numeric_readback": validation_ok,
                "numeric_scope": numeric["numeric_files"] if numeric else [],
                "scientific_status": manifest.get("scientific_status", "unknown"),
                "visual_reviewed": manifest.get("visual_reviewed"),
            },
        )

    @staticmethod
    def _find_manifest_output(relative, files):
        return next((item for item in files if item.get("relative_path") == relative), None)


_ORIGINAL_VALIDATE_MANIFEST = SumoOperationService.validate_manifest
