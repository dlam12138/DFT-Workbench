"""Configuration loading, validation, and atomic persistence."""

from __future__ import annotations

import copy
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .errors import ErrorCode, WorkbenchError

PLUGIN_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SUPPORTED_PLATFORMS = frozenset({"win32", "linux", "darwin"})
PLATFORM_MESSAGE = "DFT Workbench supports only Windows, Linux, and macOS local hosts."


def running_on_windows() -> bool:
    return sys.platform == "win32"


def running_on_supported_platform() -> bool:
    return sys.platform in SUPPORTED_PLATFORMS


def require_supported_platform() -> None:
    """Reject unsupported local hosts before reading config or creating home."""
    if not running_on_supported_platform():
        raise WorkbenchError(ErrorCode.PLATFORM_UNSUPPORTED, PLATFORM_MESSAGE)


def default_home() -> Path:
    override = os.environ.get("DFTW_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return (Path(base) / "dft-workbench").resolve()
    if sys.platform == "darwin":
        return (Path.home() / "Library" / "Application Support" / "dft-workbench").resolve()
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base_dir = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return (base_dir / "dft-workbench").resolve()


def default_config() -> dict[str, Any]:
    return {
        "core": {
            "enabled_plugins": ["vasp", "data_export"],
            "data_dir": "",
        },
        "security": {
            "allowed_roots": [],
            "output_root": "",
            "follow_symlinks": False,
            "max_file_size_mb": 512,
            "max_workspace_depth": 5,
            "max_scan_results": 500,
        },
        "mcp": {
            "transport": "stdio",
            "max_message_bytes": 2_097_152,
            "request_timeout_seconds": 120,
        },
        "plugins": {
            "vasp": {"parser_mode": "quick"},
            "data_export": {},
        },
    }


@dataclass(frozen=True)
class SecuritySettings:
    allowed_roots: tuple[Path, ...]
    output_root: Path
    follow_symlinks: bool
    max_file_size_mb: int
    max_workspace_depth: int
    max_scan_results: int

    @property
    def max_file_size_bytes(self) -> int:
        return self.max_file_size_mb * 1024 * 1024


@dataclass(frozen=True)
class MCPSettings:
    transport: str
    max_message_bytes: int
    request_timeout_seconds: int


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, f"Configuration section '{name}' must be a table.")
    return value


def _as_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise WorkbenchError(ErrorCode.CONFIG_INVALID, f"Configuration value '{name}' must be boolean.")
    return value


def _as_int(value: Any, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise WorkbenchError(
            ErrorCode.CONFIG_INVALID, f"Configuration value '{name}' must be an integer from {low} to {high}."
        )
    return value


def _resolve_path(value: str, default: Path, base: Path) -> Path:
    expanded = os.path.expandvars(os.path.expanduser(value.strip()))
    path = Path(expanded) if expanded else default
    if not path.is_absolute():
        path = base / path
    return path.resolve()


class Config:
    """Validated runtime configuration.

    ``core.enabled_plugins`` is the single authoritative enable list. Per-plugin
    sections hold plugin options only; duplicating an ``enabled`` flag in two
    places is deliberately avoided.
    """

    def __init__(
        self,
        *,
        home: Path,
        config_path: Path,
        source: Path | None,
        raw: dict[str, Any],
    ) -> None:
        self.home = home.resolve()
        self.config_path = config_path.resolve()
        self.source = source
        self.raw = raw
        self._parse()

    @classmethod
    def load(cls, *, home: Path | str | None = None, config_path: Path | str | None = None) -> Config:
        require_supported_platform()
        env_config = os.environ.get("DFTW_CONFIG")
        chosen_config = Path(config_path or env_config).expanduser() if (config_path or env_config) else None
        chosen_home = Path(home).expanduser() if home else None
        if chosen_config is None:
            chosen_home = (chosen_home or default_home()).resolve()
            chosen_config = chosen_home / "config.toml"
        else:
            chosen_config = chosen_config.resolve()
            chosen_home = chosen_home.resolve() if chosen_home else chosen_config.parent
        source = chosen_config if chosen_config.is_file() else None
        raw = copy.deepcopy(default_config())
        if source is not None:
            try:
                loaded = tomllib.loads(source.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, tomllib.TOMLDecodeError):
                raise WorkbenchError(
                    ErrorCode.CONFIG_INVALID, "The configuration file is unreadable or invalid TOML."
                ) from None
            if not isinstance(loaded, dict):
                raise WorkbenchError(ErrorCode.CONFIG_INVALID, "The configuration file must contain a table.")
            _deep_update(raw, loaded)
        return cls(home=chosen_home, config_path=chosen_config, source=source, raw=raw)

    def _parse(self) -> None:
        core = _section(self.raw, "core")
        security = _section(self.raw, "security")
        mcp = _section(self.raw, "mcp")

        enabled = core.get("enabled_plugins", [])
        if not isinstance(enabled, list) or any(
            not isinstance(item, str) or PLUGIN_NAME_RE.fullmatch(item) is None for item in enabled
        ):
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "core.enabled_plugins must be a list of plugin names.")
        if len(enabled) != len(set(enabled)):
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "core.enabled_plugins contains duplicates.")
        self.enabled_plugins: tuple[str, ...] = tuple(enabled)

        self.data_dir = _resolve_path(
            core.get("data_dir", "") if isinstance(core.get("data_dir", ""), str) else "",
            self.home / "data",
            self.home,
        )
        output_value = security.get("output_root", "")
        if not isinstance(output_value, str):
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "security.output_root must be a string.")
        output_root = _resolve_path(output_value, self.home / "output", self.home)

        roots = security.get("allowed_roots", [])
        if not isinstance(roots, list) or any(not isinstance(item, str) for item in roots):
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "security.allowed_roots must be a list of paths.")
        allowed_roots = tuple(_resolve_path(item, self.home, self.home) for item in roots)

        self.security = SecuritySettings(
            allowed_roots=allowed_roots,
            output_root=output_root,
            follow_symlinks=_as_bool(security.get("follow_symlinks", False), "security.follow_symlinks"),
            max_file_size_mb=_as_int(security.get("max_file_size_mb", 512), "security.max_file_size_mb", 1, 4096),
            max_workspace_depth=_as_int(security.get("max_workspace_depth", 5), "security.max_workspace_depth", 0, 32),
            max_scan_results=_as_int(security.get("max_scan_results", 500), "security.max_scan_results", 1, 10_000),
        )
        transport = mcp.get("transport", "stdio")
        if transport != "stdio":
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "Only the local stdio MCP transport is supported.")
        self.mcp = MCPSettings(
            transport=transport,
            max_message_bytes=_as_int(
                mcp.get("max_message_bytes", 2_097_152), "mcp.max_message_bytes", 4_096, 16_777_216
            ),
            request_timeout_seconds=_as_int(
                mcp.get("request_timeout_seconds", 120), "mcp.request_timeout_seconds", 1, 600
            ),
        )

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def plugin_options(self, name: str) -> dict[str, Any]:
        plugins = self.raw.get("plugins", {})
        if not isinstance(plugins, dict):
            return {}
        options = plugins.get(name, {})
        return dict(options) if isinstance(options, dict) else {}

    def ensure_home(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)

    def set_enabled_plugins(self, names: list[str] | tuple[str, ...]) -> None:
        ordered: list[str] = []
        for name in names:
            if PLUGIN_NAME_RE.fullmatch(name) is None:
                raise WorkbenchError(ErrorCode.CONFIG_INVALID, "Invalid plugin name.")
            if name not in ordered:
                ordered.append(name)
        self.raw.setdefault("core", {})
        core = self.raw["core"]
        if not isinstance(core, dict):
            raise WorkbenchError(ErrorCode.CONFIG_INVALID, "core must be a table.")
        core["enabled_plugins"] = ordered
        self.enabled_plugins = tuple(ordered)
        self.save()

    def save(self) -> None:
        import tomli_w

        self.ensure_home()
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            handle = tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="\n",
                prefix=".config-",
                suffix=".tmp",
                dir=self.config_path.parent,
                delete=False,
            )
            temp_path = Path(handle.name)
            with handle:
                handle.write(tomli_w.dumps(self.raw))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.config_path)
        except (OSError, TypeError, ValueError):
            try:
                if "temp_path" in locals() and temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save the configuration file.") from None
        self.source = self.config_path


def _deep_update(base: dict[str, Any], incoming: dict[str, Any]) -> None:
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_update(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
