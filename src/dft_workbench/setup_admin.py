"""Trusted local setup checks and configuration helpers.

The check path is read-only for the configured Workbench home. Optional backend
probes use a separate system temporary home and never include local values in
their returned diagnostics.
"""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import tomli_w

from .compute_admin.config import (
    ComputeProfile,
    compute_config_path,
    load_compute_config_snapshot,
    load_compute_profile_local_paths,
)
from .core.config import Config, default_config, require_supported_platform
from .core.errors import ErrorCode, WorkbenchError
from .core.runtime import Runtime
from .core.security import is_os_root_alias

SetupComponent = Literal["all", "sumo", "compute"]
CheckStatus = Literal["ok", "warn", "error", "skipped"]
ProbeRunner = Callable[[Config], Any]
_SSH_KEYGEN_TIMEOUT_SECONDS = 10


def _check(
    check_id: str,
    component: Literal["sumo", "compute"],
    status: CheckStatus,
    reason: str,
    action: str,
) -> dict[str, str]:
    return {
        "id": check_id,
        "component": component,
        "status": status,
        "reason": reason,
        "action": action,
    }


def _result(component: str, checks: list[dict[str, str]], *, exit_code: int | None = None) -> dict[str, Any]:
    if exit_code is None:
        exit_code = 1 if any(item["status"] in {"warn", "error"} for item in checks) else 0
    return {
        "schema_version": "1.0",
        "ok": exit_code == 0,
        "exit_code": exit_code,
        "component": component,
        "checks": checks,
    }


def _is_link_like(path: Path) -> bool:
    """Detect symlinks, junctions, and Windows reparse points in a path chain."""
    chain = (*reversed(path.parents), path)
    for item in chain:
        if item != path and is_os_root_alias(item):
            continue
        try:
            item_stat = item.lstat()
            junction = getattr(item, "is_junction", lambda: False)()
        except (OSError, RuntimeError, TypeError, ValueError):
            return False
        if stat.S_ISLNK(item_stat.st_mode) or junction:
            return True
        attributes = getattr(item_stat, "st_file_attributes", 0)
        if attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
            return True
    return False


def _file_metadata(path: Path, *, require_absolute: bool = True) -> str:
    if require_absolute and not path.is_absolute():
        return "not_absolute"
    try:
        if _is_link_like(path):
            return "linked"
        file_stat = path.lstat()
    except (OSError, RuntimeError, TypeError, ValueError):
        return "unavailable"
    if stat.S_ISLNK(file_stat.st_mode):
        return "linked"
    if not stat.S_ISREG(file_stat.st_mode):
        return "not_regular"
    return "ok"


def _valid_interpreter(value: Any) -> tuple[Path | None, str]:
    if not isinstance(value, (Path, str)) or (isinstance(value, str) and not value.strip()):
        return None, "not_configured"
    try:
        candidate = Path(value)
        path = candidate.expanduser()
        if os.name == "nt":
            status = _file_metadata(path)
            if status != "ok":
                return None, status
            resolved = path.resolve(strict=True)
            return resolved, "ok"
        if not path.is_absolute():
            return None, "not_absolute"
        if _is_link_like(path.parent):
            return None, "linked"
        parent_stat = path.parent.lstat()
        if not stat.S_ISDIR(parent_stat.st_mode):
            return None, "unavailable"
        target_stat = path.stat(follow_symlinks=True)
        if not stat.S_ISREG(target_stat.st_mode):
            return None, "not_regular"
        if not path.resolve(strict=True).is_file():
            return None, "not_regular"
        return path.parent.resolve(strict=True) / path.name, "ok"
    except (OSError, RuntimeError, TypeError, ValueError):
        return None, "unavailable"


def _capabilities_available(result: Any) -> bool:
    if type(result) is bool:
        return result
    if isinstance(result, dict):
        status = result.get("status")
        data = result.get("data")
    else:
        status = getattr(result, "status", None)
        data = getattr(result, "data", None)
    if isinstance(status, str) and status not in {"ok", "partial"}:
        return False
    return isinstance(data, dict) and data.get("backend_available") is True


def _probe_sumo_capabilities(
    python_executable: Path,
    worker_timeout: Any,
    request_timeout: int,
    *,
    runner: ProbeRunner | None = None,
) -> bool:
    """Call the public capabilities command from an isolated temporary Runtime."""
    try:
        with tempfile.TemporaryDirectory(prefix="dftw-setup-sumo-") as temporary:
            root = Path(temporary)
            isolated_home = root / "home"
            isolated_config = root / "config.toml"
            raw = default_config()
            raw["core"]["enabled_plugins"] = ["sumo"]
            raw["mcp"]["request_timeout_seconds"] = request_timeout
            raw["plugins"]["sumo"] = {
                "python_executable": str(python_executable),
                "timeout_seconds": worker_timeout,
            }
            isolated_config.write_text(tomli_w.dumps(raw), encoding="utf-8", newline="\n")
            config = Config.load(home=isolated_home, config_path=isolated_config)
            result = runner(config) if runner is not None else Runtime(config).call("sumo.capabilities", {})
            return _capabilities_available(result)
    except Exception:
        # Backend diagnostics are deliberately reduced to a fixed public result.
        return False


def _sumo_checks(config: Config, component: Literal["sumo", "all"]) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    raw_plugins = config.raw.get("plugins", {})
    if not isinstance(raw_plugins, dict):
        sumo_options: Any = None
    else:
        sumo_options = raw_plugins.get("sumo", {})
    options_valid = isinstance(sumo_options, dict)
    if not options_valid:
        sumo_options = {}

    enabled = "sumo" in config.enabled_plugins
    executable_value = sumo_options.get("python_executable")
    interpreter_setting_present = (
        "python_executable" in sumo_options and executable_value is not None and executable_value != ""
    )
    optional_missing = component == "all" and not enabled and not interpreter_setting_present and options_valid

    if optional_missing:
        for check_id in (
            "sumo.enabled",
            "sumo.python_executable",
            "sumo.timeout",
            "sumo.capabilities",
        ):
            checks.append(
                _check(check_id, "sumo", "skipped", "sumo_not_configured", "configure_sumo")
            )
        return checks

    if not options_valid:
        checks.append(_check("sumo.options", "sumo", "error", "sumo_options_invalid", "repair_config"))
    checks.append(
        _check(
            "sumo.enabled",
            "sumo",
            "ok" if enabled else "error",
            "plugin_enabled" if enabled else "plugin_not_enabled",
            "none" if enabled else "enable_sumo_plugin",
        )
    )

    executable, metadata = _valid_interpreter(executable_value)
    if metadata == "not_configured":
        checks.append(
            _check("sumo.python_executable", "sumo", "error", "python_not_configured", "configure_python_executable")
        )
    elif metadata == "ok":
        checks.append(
            _check("sumo.python_executable", "sumo", "ok", "python_file_valid", "none")
        )
    else:
        reason_actions = {
            "not_absolute": ("python_path_not_absolute", "configure_absolute_python_path"),
            "linked": ("python_path_linked", "choose_unlinked_python_file"),
            "not_regular": ("python_not_regular_file", "choose_python_file"),
            "unavailable": ("python_file_unavailable", "check_python_file"),
        }
        reason, action = reason_actions.get(metadata, ("python_file_unavailable", "check_python_file"))
        checks.append(_check("sumo.python_executable", "sumo", "error", reason, action))

    timeout = sumo_options.get("timeout_seconds", 100)
    timeout_ok = type(timeout) is int and 1 <= timeout < config.mcp.request_timeout_seconds
    checks.append(
        _check(
            "sumo.timeout",
            "sumo",
            "ok" if timeout_ok else "warn",
            "timeout_relationship_valid" if timeout_ok else "timeout_not_below_request_timeout",
            "none" if timeout_ok else "set_worker_timeout_below_request_timeout",
        )
    )

    if executable is None:
        checks.append(
            _check("sumo.capabilities", "sumo", "skipped", "python_unavailable", "repair_python_executable")
        )
    elif _probe_sumo_capabilities(executable, timeout, config.mcp.request_timeout_seconds):
        checks.append(_check("sumo.capabilities", "sumo", "ok", "backend_available", "none"))
    else:
        checks.append(
            _check("sumo.capabilities", "sumo", "error", "backend_unavailable", "install_or_repair_sumo_backend")
        )
    return checks


def _identity_check(check_id: str, path: Path) -> dict[str, str]:
    status = _file_metadata(path)
    if status == "ok":
        return _check(check_id, "compute", "ok", "identity_file_metadata_valid", "none")
    reason_action = {
        "not_absolute": ("identity_file_path_invalid", "configure_absolute_identity_path"),
        "linked": ("identity_file_linked", "choose_unlinked_identity_file"),
        "not_regular": ("identity_file_not_regular", "choose_identity_file"),
        "unavailable": ("identity_file_unavailable", "check_identity_file"),
    }
    reason, action = reason_action.get(status, ("identity_file_unavailable", "check_identity_file"))
    return _check(check_id, "compute", "error", reason, action)


def _known_hosts_checks(
    check_id: str,
    profile: ComputeProfile,
    path: Path,
) -> dict[str, str]:
    metadata = _file_metadata(path)
    if metadata != "ok":
        reason_action = {
            "not_absolute": ("known_hosts_path_invalid", "configure_absolute_known_hosts_path"),
            "linked": ("known_hosts_linked", "choose_unlinked_known_hosts_file"),
            "not_regular": ("known_hosts_not_regular", "choose_known_hosts_file"),
            "unavailable": ("known_hosts_unavailable", "check_known_hosts_file"),
        }
        reason, action = reason_action.get(metadata, ("known_hosts_unavailable", "check_known_hosts_file"))
        return _check(check_id, "compute", "error", reason, action)
    try:
        if not os.access(path, os.R_OK):
            return _check(check_id, "compute", "error", "known_hosts_not_readable", "grant_read_access")
    except (OSError, RuntimeError, TypeError, ValueError):
        return _check(check_id, "compute", "error", "known_hosts_unavailable", "check_known_hosts_file")

    target = profile.host if profile.port == 22 else f"[{profile.host}]:{profile.port}"
    try:
        completed = subprocess.run(
            ["ssh-keygen", "-F", target, "-f", str(path)],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_SSH_KEYGEN_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return _check(check_id, "compute", "error", "ssh_keygen_unavailable", "install_openssh_client")
    except subprocess.TimeoutExpired:
        return _check(check_id, "compute", "warn", "known_hosts_check_timed_out", "retry_local_check")
    except (OSError, RuntimeError, TypeError, ValueError):
        return _check(check_id, "compute", "error", "known_hosts_check_failed", "check_local_openssh")

    if completed.returncode == 0:
        return _check(check_id, "compute", "ok", "known_host_record_found", "none")
    if completed.returncode == 1:
        return _check(
            check_id,
            "compute",
            "warn",
            "known_host_record_missing",
            "verify_host_key_then_register_locally",
        )
    return _check(check_id, "compute", "error", "known_hosts_check_failed", "check_local_openssh")


def _compute_checks(home: Path, profile_id: str | None) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []
    config_path = compute_config_path(home)
    if not os.path.lexists(config_path):
        checks.append(_check("compute.config", "compute", "warn", "compute_config_missing", "configure_compute"))
        if profile_id is not None:
            checks.append(
                _check("compute.profile", "compute", "error", "profile_not_found", "select_existing_profile")
            )
        return checks
    if not config_path.is_file():
        return [_check("compute.config", "compute", "error", "compute_config_invalid", "repair_compute_config")]

    try:
        snapshot = load_compute_config_snapshot(home)
        path_sources = load_compute_profile_local_paths(home, expected_revision=snapshot.revision)
    except WorkbenchError:
        return [_check("compute.config", "compute", "error", "compute_config_invalid", "repair_compute_config")]
    except Exception:
        return [_check("compute.config", "compute", "error", "compute_config_invalid", "repair_compute_config")]

    profiles = snapshot.config.profiles
    if profile_id is not None:
        selected = profiles.get(profile_id)
        if selected is None:
            return [_check("compute.profile", "compute", "error", "profile_not_found", "select_existing_profile")]
        selected_profiles = [(profile_id, selected)]
    else:
        selected_profiles = list(profiles.items())

    checks.append(_check("compute.config", "compute", "ok", "compute_config_valid", "none"))
    if not selected_profiles:
        checks.append(_check("compute.profiles", "compute", "warn", "no_profiles_configured", "configure_compute"))
        return checks

    for index, (selected_id, profile) in enumerate(selected_profiles, start=1):
        prefix = f"compute.profile.{index}"
        paths = path_sources.get(selected_id)
        known_hosts_path = paths[0] if paths is not None else profile.known_hosts
        checks.append(_known_hosts_checks(f"{prefix}.known_hosts", profile, known_hosts_path))
        identity_path = paths[1] if paths is not None else profile.identity_file
        if identity_path is None:
            checks.append(
                _check(
                    f"{prefix}.identity_file",
                    "compute",
                    "skipped",
                    "identity_file_not_configured",
                    "configure_identity_file_if_required",
                )
            )
        else:
            checks.append(_identity_check(f"{prefix}.identity_file", identity_path))
        if not profile.input_sets:
            checks.append(
                _check(f"{prefix}.input_sets", "compute", "warn", "no_input_sets_configured", "register_input_set")
            )
    return checks


def run_setup_check(
    *,
    home: Path | None = None,
    config_path: Path | None = None,
    component: SetupComponent = "all",
    profile_id: str | None = None,
) -> dict[str, Any]:
    """Run zero-write local setup diagnostics for Sumo and/or SSH compute."""
    try:
        require_supported_platform()
    except WorkbenchError:
        return _result("all", [_check("setup.platform", "sumo", "error", "platform_unsupported", "run_on_supported_platform")], exit_code=2)

    if not isinstance(component, str) or component not in {"all", "sumo", "compute"} or (
        profile_id is not None and not isinstance(profile_id, str)
    ):
        return _result("all", [_check("setup.arguments", "sumo", "error", "invalid_arguments", "check_setup_arguments")], exit_code=2)
    normalized_component = component
    if profile_id is not None and not profile_id:
        return _result(normalized_component, [_check("setup.arguments", "compute", "error", "invalid_profile_id", "select_profile_id")], exit_code=2)

    try:
        config = Config.load(home=home, config_path=config_path)
    except Exception:
        return _result(
            normalized_component,
            [_check("setup.config", "sumo", "error", "main_config_invalid", "repair_main_config")],
            exit_code=2,
        )

    checks: list[dict[str, str]] = []
    if normalized_component in {"all", "sumo"}:
        try:
            checks.extend(_sumo_checks(config, normalized_component))
        except Exception:
            checks.append(_check("sumo.diagnostics", "sumo", "error", "sumo_check_failed", "review_sumo_config"))
    if normalized_component in {"all", "compute"}:
        try:
            checks.extend(_compute_checks(config.home, profile_id))
        except Exception:
            checks.append(
                _check("compute.diagnostics", "compute", "error", "compute_check_failed", "review_compute_config")
            )
    unknown_profile = any(
        item["id"] == "compute.profile" and item["reason"] == "profile_not_found" for item in checks
    )
    return _result(normalized_component, checks, exit_code=2 if unknown_profile else None)


def configure_sumo_backend(
    *,
    python_executable: Path | str,
    home: Path | str | None = None,
    config_path: Path | str | None = None,
    output_root: Path | str | None = None,
    timeout_seconds: int | None = None,
    probe: bool = True,
    runner: ProbeRunner | None = None,
) -> dict[str, Any]:
    """Validate and atomically configure the optional Sumo backend locally."""
    require_supported_platform()
    if type(probe) is not bool or (runner is not None and not callable(runner)):
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Invalid Sumo setup options.")

    executable, metadata = _valid_interpreter(python_executable)
    if metadata != "ok" or executable is None:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "Choose an absolute, unlinked Python executable file.")

    config = Config.load(home=home, config_path=config_path)
    worker_timeout = timeout_seconds
    if worker_timeout is None:
        worker_timeout = min(100, config.mcp.request_timeout_seconds - 1)
    if type(worker_timeout) is not int or not 1 <= worker_timeout < config.mcp.request_timeout_seconds:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "Sumo timeout must be below the MCP request timeout.")

    plugins = config.raw.setdefault("plugins", {})
    if not isinstance(plugins, dict):
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The plugins configuration must be a table.")
    sumo_options = plugins.setdefault("sumo", {})
    if not isinstance(sumo_options, dict):
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The Sumo configuration must be a table.")

    if probe and not _probe_sumo_capabilities(
        executable,
        worker_timeout,
        config.mcp.request_timeout_seconds,
        runner=runner,
    ):
        raise WorkbenchError(ErrorCode.PLOT_BACKEND_UNAVAILABLE, "The configured Sumo backend is unavailable.")

    sumo_options.update(
        python_executable=str(executable),
        timeout_seconds=worker_timeout,
    )
    if output_root is not None:
        try:
            config.raw["security"]["output_root"] = str(Path(output_root).expanduser().resolve())
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The Sumo output directory setting is invalid.") from None
    config.set_enabled_plugins([*config.enabled_plugins, "sumo"])
    return {
        "ok": True,
        "saved": True,
        "component": "sumo",
        "probe_status": "ok" if probe else "skipped",
        "timeout_seconds": worker_timeout,
    }
