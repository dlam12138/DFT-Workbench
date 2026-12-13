"""Built-in plugin discovery, manifest validation, dependency checks, and loading."""

from __future__ import annotations

import importlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .context import PluginContext
from .errors import ErrorCode, WorkbenchError
from .registry import CommandRegistry

PLUGIN_API_VERSION = "1"
_MANIFEST_KEYS = {
    "schema_version",
    "name",
    "version",
    "api_version",
    "kind",
    "description",
    "entrypoint",
    "depends",
    "optional_dependencies",
    "permissions",
}
_KINDS = {"engine", "analysis", "data", "integration"}
_PERMISSION_KEYS = {"workspace_read", "workspace_write", "output_write", "network"}
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


@dataclass
class PluginDescriptor:
    name: str
    version: str
    api_version: str
    kind: str
    description: str
    entrypoint: str
    depends: tuple[str, ...]
    optional_dependencies: tuple[str, ...]
    manifest_path: Path
    plugin_dir: Path


@dataclass
class PluginStatus:
    name: str
    version: str = "0.0.0"
    kind: str = "unknown"
    description: str = ""
    status: str = "disabled"
    error_code: str | None = None
    error: str | None = None
    event_id: str | None = None
    commands: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "kind": self.kind,
            "description": self.description,
            "status": self.status,
            "error_code": self.error_code,
            "error": self.error,
            "event_id": self.event_id,
            "commands": list(self.commands),
        }


class PluginManager:
    def __init__(
        self,
        *,
        config: Config,
        registry: CommandRegistry,
        runtime: Any,
        plugin_root: Path | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        self.runtime = runtime
        self.plugin_root = (plugin_root or Path(__file__).resolve().parent.parent / "plugins").resolve()
        self.descriptors: dict[str, PluginDescriptor] = {}
        self.statuses: dict[str, PluginStatus] = {}
        self.errors: list[WorkbenchError] = []

    def discover(self) -> dict[str, PluginDescriptor]:
        self.descriptors.clear()
        statuses: dict[str, PluginStatus] = {}
        if not self.plugin_root.is_dir():
            self.statuses = statuses
            return {}
        for plugin_dir in sorted(self.plugin_root.iterdir(), key=lambda item: item.name):
            if not plugin_dir.is_dir() or plugin_dir.is_symlink():
                continue
            manifest_path = plugin_dir / "plugin.toml"
            if not manifest_path.is_file():
                continue
            try:
                descriptor = self._read_manifest(plugin_dir.name, manifest_path)
                if descriptor.name in self.descriptors:
                    raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Duplicate plugin name.")
                self.descriptors[descriptor.name] = descriptor
                statuses[descriptor.name] = PluginStatus(
                    name=descriptor.name,
                    version=descriptor.version,
                    kind=descriptor.kind,
                    description=descriptor.description,
                )
            except WorkbenchError as exc:
                name = plugin_dir.name
                statuses[name] = PluginStatus(
                    name=name,
                    status="failed",
                    error_code=exc.code,
                    error=exc.message,
                )
            except (OSError, UnicodeError, tomllib.TOMLDecodeError):
                name = plugin_dir.name
                statuses[name] = PluginStatus(
                    name=name,
                    status="failed",
                    error_code=ErrorCode.PLUGIN_MANIFEST_INVALID,
                    error="Plugin manifest is unreadable.",
                )
        self.statuses = statuses
        return dict(self.descriptors)

    def _read_manifest(self, directory_name: str, path: Path) -> PluginDescriptor:
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
            raise WorkbenchError(
                ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin manifest is unreadable or invalid TOML."
            ) from None
        if not isinstance(raw, dict) or set(raw) - _MANIFEST_KEYS:
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin manifest contains unsupported fields.")
        if raw.get("schema_version") != "1.0":
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin manifest schema is unsupported.")
        name = raw.get("name")
        if not isinstance(name, str) or name != directory_name:
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin directory and manifest name must match.")
        if name == "core":
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "The 'core' namespace is reserved.")
        version = raw.get("version")
        if not isinstance(version, str) or _VERSION_RE.fullmatch(version) is None:
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin version must use SemVer.")
        api_version = raw.get("api_version")
        if api_version != PLUGIN_API_VERSION:
            raise WorkbenchError(ErrorCode.PLUGIN_API_INCOMPATIBLE, "Plugin API version is incompatible.")
        kind = raw.get("kind")
        if kind not in _KINDS:
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin kind is invalid.")
        description = raw.get("description")
        if not isinstance(description, str) or not 1 <= len(description) <= 1024:
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin description is invalid.")
        expected_entry = f"dft_workbench.plugins.{name}.plugin:register"
        entrypoint = raw.get("entrypoint", expected_entry)
        if entrypoint != expected_entry:
            raise WorkbenchError(
                ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin entrypoint is not an allowed built-in module."
            )
        depends = raw.get("depends", [])
        optional = raw.get("optional_dependencies", [])
        for values, label in ((depends, "depends"), (optional, "optional_dependencies")):
            if not isinstance(values, list) or any(
                not isinstance(item, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", item) is None for item in values
            ):
                raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, f"Plugin {label} must be a list of names.")
            if len(values) != len(set(values)):
                raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, f"Plugin {label} contains duplicates.")
        if name in depends:
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "A plugin cannot depend on itself.")
        permissions = raw.get("permissions", {})
        if not isinstance(permissions, dict):
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin permissions must be a table.")
        unknown_permissions = set(permissions) - _PERMISSION_KEYS
        if unknown_permissions:
            raise WorkbenchError(
                ErrorCode.PLUGIN_MANIFEST_INVALID,
                f"Plugin permissions contain unsupported keys: {sorted(unknown_permissions)}.",
            )
        if any(type(value) is not bool for value in permissions.values()):
            raise WorkbenchError(ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin permission values must be boolean.")
        return PluginDescriptor(
            name=name,
            version=version,
            api_version=api_version,
            kind=kind,
            description=description,
            entrypoint=entrypoint,
            depends=tuple(depends),
            optional_dependencies=tuple(optional),
            manifest_path=path,
            plugin_dir=path.parent,
        )

    def load_all(self) -> list[str]:
        self.errors.clear()
        self.discover()
        loaded: list[str] = []
        for status in self.statuses.values():
            status.status = "failed" if status.status == "failed" else "disabled"
            status.commands = []

        requested = list(self.config.enabled_plugins)
        for name in requested:
            if name not in self.descriptors:
                if name in self.statuses:
                    status = self.statuses[name]
                    self._fail(
                        name,
                        status.error_code or ErrorCode.PLUGIN_MANIFEST_INVALID,
                        status.error or "Plugin manifest is invalid.",
                    )
                else:
                    self._fail(
                        name,
                        ErrorCode.PLUGIN_NOT_FOUND,
                        "Enabled plugin was not found in the built-in plugin directory.",
                    )

        order = self._dependency_order(requested)
        for name in order:
            if self.statuses.get(name) and self.statuses[name].status == "failed":
                continue
            descriptor = self.descriptors.get(name)
            if descriptor is None:
                continue
            missing = [dep for dep in descriptor.depends if dep not in self.config.enabled_plugins]
            if missing:
                self._fail(
                    name,
                    ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                    f"Required plugin dependency is not enabled: {', '.join(missing)}.",
                )
                continue
            broken = [dep for dep in descriptor.depends if self.statuses.get(dep, PluginStatus(dep)).status != "loaded"]
            if broken:
                self._fail(
                    name,
                    ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                    f"Required plugin dependency failed to load: {', '.join(broken)}.",
                )
                continue
            if self._activate_plugin(descriptor):
                loaded.append(name)
        self._propagate_dependency_failures(requested)
        return loaded

    def _activate_plugin(self, descriptor: PluginDescriptor) -> bool:
        name = descriptor.name
        try:
            module = importlib.import_module(f"dft_workbench.plugins.{name}.plugin")
            register = getattr(module, "register", None)
            if not callable(register):
                raise WorkbenchError(ErrorCode.PLUGIN_INIT_FAILED, "Plugin has no callable register entrypoint.")
            context = PluginContext(
                plugin_name=name,
                config=self.config,
                workspaces=self.runtime.workspaces,
                runtime=self.runtime,
            )
            with self.registry.owner_scope(name):
                register(self.registry, context)
            self._load_tools(descriptor)
            commands = [command.name for command in self.registry.commands() if command.owner == name]
            plugin_status = self.statuses[name]
            plugin_status.status = "loaded"
            plugin_status.commands = commands
            return True
        except WorkbenchError as exc:
            self.registry.remove_owner(name)
            self._fail(name, exc.code, exc.message)
        except Exception:
            self.registry.remove_owner(name)
            self._fail(
                name,
                ErrorCode.PLUGIN_INIT_FAILED,
                "Plugin initialization failed.",
                exception_category="unexpected",
            )
        return False

    def load_plugin(
        self,
        name: str,
        *,
        allowed: frozenset[str] | None = None,
        _visiting: set[str] | None = None,
    ) -> bool:
        """Validate and load one allowed built-in plugin and its enabled dependencies."""
        existing = self.statuses.get(name)
        if existing is not None:
            if existing.status == "loaded":
                return True
            if existing.status == "failed":
                return False
        if not isinstance(name, str) or name == "core" or re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name) is None:
            return False
        if allowed is not None and name not in allowed:
            return False
        visiting = _visiting if _visiting is not None else set()
        if name in visiting:
            self._fail(name, ErrorCode.PLUGIN_DEPENDENCY_MISSING, "Plugin dependency cycle detected.")
            return False
        if not self.plugin_root.is_dir():
            self._fail(
                name,
                ErrorCode.PLUGIN_NOT_FOUND,
                "Enabled plugin was not found in the built-in plugin directory.",
            )
            return False
        plugin_dir = self.plugin_root / name
        manifest_path = plugin_dir / "plugin.toml"
        if not plugin_dir.is_dir() or plugin_dir.is_symlink() or not manifest_path.is_file():
            self._fail(
                name,
                ErrorCode.PLUGIN_NOT_FOUND,
                "Enabled plugin was not found in the built-in plugin directory.",
            )
            return False
        try:
            descriptor = self._read_manifest(name, manifest_path)
        except WorkbenchError as exc:
            self._fail(name, exc.code, exc.message)
            return False
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
            self._fail(name, ErrorCode.PLUGIN_MANIFEST_INVALID, "Plugin manifest is unreadable.")
            return False
        self.descriptors[name] = descriptor
        self.statuses[name] = PluginStatus(
            name=descriptor.name,
            version=descriptor.version,
            kind=descriptor.kind,
            description=descriptor.description,
        )
        visiting.add(name)
        try:
            for dep in descriptor.depends:
                if dep not in self.config.enabled_plugins or (allowed is not None and dep not in allowed):
                    self._fail(
                        name,
                        ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                        f"Required plugin dependency is not enabled: {dep}.",
                    )
                    return False
                if not self.load_plugin(dep, allowed=allowed, _visiting=visiting):
                    self._fail(
                        name,
                        ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                        f"Required plugin dependency failed to load: {dep}.",
                    )
                    return False
        finally:
            visiting.discard(name)
        return self._activate_plugin(descriptor)

    def _load_tools(self, descriptor: PluginDescriptor) -> None:
        tools_path = descriptor.plugin_dir / "tools.toml"
        if not tools_path.is_file():
            return
        try:
            raw = tomllib.loads(tools_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
            raise WorkbenchError(
                ErrorCode.TOOL_DECLARATION_INVALID, "tools.toml is unreadable or invalid TOML."
            ) from None
        if raw.get("schema_version") != "1.0":
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, "tools.toml schema is unsupported.")
        declarations = raw.get("tools")
        if not isinstance(declarations, dict):
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, "tools.toml must contain a [tools] table.")
        for name, declaration in declarations.items():
            self.registry.register_tool(descriptor.name, name, declaration)

    def _dependency_order(self, requested: list[str]) -> list[str]:
        result: list[str] = []
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(name: str) -> None:
            if name in visited:
                return
            if name in visiting:
                self._fail(name, ErrorCode.PLUGIN_DEPENDENCY_MISSING, "Plugin dependency cycle detected.")
                return
            descriptor = self.descriptors.get(name)
            if descriptor is None:
                return
            visiting.add(name)
            for dependency in descriptor.depends:
                if dependency in requested:
                    visit(dependency)
            visiting.remove(name)
            visited.add(name)
            result.append(name)

        for name in requested:
            visit(name)
        return result

    def _fail(
        self,
        name: str,
        code: str,
        message: str,
        *,
        exception_category: str = "workbench_error",
    ) -> None:
        event_id = self.runtime.audit.plugin_failure(
            name,
            error_code=str(code),
            exception_category=exception_category,
        )
        if name not in self.statuses:
            self.statuses[name] = PluginStatus(name=name)
        status = self.statuses[name]
        status.status = "failed"
        status.error_code = str(code)
        status.error = message
        status.event_id = event_id
        self.errors.append(WorkbenchError(code, message, details={"event_id": event_id}))

    def _propagate_dependency_failures(self, requested: list[str]) -> None:
        for name in requested:
            descriptor = self.descriptors.get(name)
            if descriptor is None or self.statuses.get(name, PluginStatus(name)).status != "failed":
                continue
            for other in requested:
                other_descriptor = self.descriptors.get(other)
                other_status = self.statuses.get(other)
                if (
                    other_descriptor
                    and other_status
                    and name in other_descriptor.depends
                    and other_status.status != "failed"
                ):
                    self._fail(
                        other,
                        ErrorCode.PLUGIN_DEPENDENCY_MISSING,
                        f"Required plugin dependency failed to load: {name}.",
                    )

    def list_statuses(self) -> list[dict[str, Any]]:
        return [status.as_dict() for status in sorted(self.statuses.values(), key=lambda item: item.name)]

    def loaded_names(self) -> list[str]:
        return [name for name, status in self.statuses.items() if status.status == "loaded"]
