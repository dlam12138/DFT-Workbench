"""The single execution path shared by CLI, Python API, and MCP."""

from __future__ import annotations

import contextvars
import time
import tomllib
from pathlib import Path
from typing import Any

from .audit import AuditLogger
from .config import Config, require_supported_platform
from .context import PluginContext
from .errors import INVALID_ERROR_CODES, ErrorCode, WorkbenchError
from .models import ResultEnvelope, Status
from .plugin_manager import PluginManager
from .registry import CommandRegistry, ToolSpec
from .workspace import WorkspaceRegistry

WORKBENCH_VERSION = "0.5.0.dev0"


class Runtime:
    def __init__(
        self,
        config: Config,
        *,
        plugin_root: Path | None = None,
        workspace_registry: WorkspaceRegistry | None = None,
        lazy_plugins: bool = False,
        allowed_plugins: frozenset[str] | None = None,
    ) -> None:
        require_supported_platform()
        self._call_storage: contextvars.ContextVar[dict[str, dict[str, Any]] | None] = contextvars.ContextVar(
            f"dftw_call_storage_{id(self)}", default=None
        )
        self.config = config
        self.config.ensure_home()
        self.audit = AuditLogger(self.config.home)
        self.registry = CommandRegistry()
        self.workspaces = WorkspaceRegistry(config) if workspace_registry is None else workspace_registry
        self.workspaces.load()
        self._contexts: dict[str, PluginContext] = {}
        self.plugin_manager = PluginManager(
            config=config,
            registry=self.registry,
            runtime=self,
            plugin_root=plugin_root,
        )
        self._lazy_plugins = bool(lazy_plugins)
        self._allowed_lazy_plugins: frozenset[str] = (
            frozenset(allowed_plugins) if allowed_plugins is not None else frozenset(config.enabled_plugins)
        )
        self._register_core_commands()
        self._load_core_tools()
        if not self._lazy_plugins:
            self.plugin_manager.load_all()
        self.audit.set_registered_commands({command.name: command.owner for command in self.registry.commands()})

    def ensure_plugin_loaded(self, name: str) -> bool:
        """Ensure an allowed plugin (and its dependencies) is loaded in lazy mode."""
        if not self._lazy_plugins or name == "core":
            return True
        if name not in self._allowed_lazy_plugins:
            return False
        loaded = self.plugin_manager.load_plugin(name, allowed=self._allowed_lazy_plugins)
        if loaded:
            self.audit.set_registered_commands({command.name: command.owner for command in self.registry.commands()})
        return loaded

    @property
    def plugin_errors(self) -> list[WorkbenchError]:
        return list(self.plugin_manager.errors)

    def _context(self, owner: str = "core") -> PluginContext:
        context = self._contexts.get(owner)
        if context is None:
            context = PluginContext(
                plugin_name=owner,
                config=self.config,
                workspaces=self.workspaces,
                runtime=self,
            )
            self._contexts[owner] = context
        return context

    def _temporary_storage_for(self, owner: str) -> dict[str, Any]:
        storage = self._call_storage.get()
        if storage is None:
            raise RuntimeError("Temporary storage is available only during a Runtime call.")
        return storage.setdefault(owner, {})

    def _register_core_commands(self) -> None:
        def echo(_context: PluginContext, params: dict[str, Any]) -> dict[str, Any]:
            return {"message": params.get("message", "pong"), "runtime": "dft-workbench"}

        self.registry.command(
            "core.echo",
            echo,
            owner="core",
            description="Phase 0 interface parity diagnostic; returns a short text payload.",
        )

    def _load_core_tools(self) -> None:
        try:
            tools_path = Path(__file__).with_name("tools.toml")
            if tools_path.is_file():
                raw_text = tools_path.read_text(encoding="utf-8")
            else:
                from importlib import resources

                raw_text = resources.files("dft_workbench.core").joinpath("tools.toml").read_text(encoding="utf-8")
            raw = tomllib.loads(raw_text)
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, "Core tools.toml is unreadable.") from None
        if raw.get("schema_version") != "1.0" or not isinstance(raw.get("tools"), dict):
            raise WorkbenchError(ErrorCode.TOOL_DECLARATION_INVALID, "Core tools.toml is invalid.")
        for name, declaration in raw["tools"].items():
            self.registry.register_tool("core", name, declaration)

    def _ensure_command_namespace(self, name: str) -> None:
        if self._lazy_plugins and type(name) is str and "." in name:
            namespace = name.split(".", 1)[0]
            if namespace in self._allowed_lazy_plugins and not self.registry.has_command(name):
                self.ensure_plugin_loaded(namespace)

    def call_native(self, name: str, params: dict[str, Any] | None = None) -> Any:
        """Call a command and return the handler value; used by plugins and adapters."""
        token = None
        if self._call_storage.get() is None:
            token = self._call_storage.set({})
        try:
            self._ensure_command_namespace(name)
            command = self.registry.get_command(name)
            arguments = self.registry.validate_arguments(name, params)
            context = self._context(command.owner)
            return command.handler(context, arguments)
        finally:
            if token is not None:
                self._call_storage.reset(token)

    def call(self, name: str, params: dict[str, Any] | None = None) -> ResultEnvelope:
        storage_token = self._call_storage.set({})
        started = time.perf_counter()
        event_id = self.audit.new_event_id()
        command_owner = "unregistered"
        result_command = "unregistered"
        error_code: str | None = None
        exception_category: str | None = None
        try:
            if type(name) is not str:
                raise WorkbenchError(ErrorCode.COMMAND_UNKNOWN, "Unknown command.")
            self._ensure_command_namespace(name)
            command = self.registry.get_command(name)
            result_command = command.name
            command_owner = command.owner
            arguments = self.registry.validate_arguments(name, params)
            context = self._context(command.owner)
            value = command.handler(context, arguments)
            if isinstance(value, ResultEnvelope):
                result = value
                result.command = result_command
                if result.status in {Status.INVALID, Status.ERROR} and result.errors:
                    error_code = result.errors[0].code
                    result.errors[0].details = {**result.errors[0].details, "event_id": event_id}
            else:
                result = ResultEnvelope.success(result_command, value)
        except WorkbenchError as exc:
            error_code = exc.code
            exception_category = "workbench_error"
            status = Status.INVALID if exc.code in INVALID_ERROR_CODES else Status.ERROR
            details = dict(exc.details) if type(exc.details) is dict else {}
            details["event_id"] = event_id
            result = ResultEnvelope.failure(
                result_command,
                status=status,
                code=exc.code,
                message=exc.message,
                details=details,
            )
        except Exception:
            error_code = str(ErrorCode.INTERNAL_ERROR)
            exception_category = "unexpected"
            result = ResultEnvelope.failure(
                result_command,
                status=Status.ERROR,
                code=ErrorCode.INTERNAL_ERROR,
                message="Command execution failed.",
                details={"event_id": event_id},
            )
        finally:
            elapsed = int((time.perf_counter() - started) * 1000)
            self._call_storage.reset(storage_token)
        self.audit.command(
            result_command,
            status=str(result.status),
            duration_ms=elapsed,
            event_id=event_id,
            plugin=command_owner if command_owner != "unregistered" else None,
            error_code=error_code,
            exception_category=exception_category,
        )
        return result

    def call_mcp_tool(self, mcp_name: str, arguments: dict[str, Any] | None) -> ResultEnvelope:
        started = time.perf_counter()
        try:
            tool = self.registry.get_tool_for_mcp(mcp_name)
        except WorkbenchError as exc:
            event_id = self.audit.new_event_id()
            result = ResultEnvelope.failure(
                "unregistered",
                status=Status.INVALID,
                code=exc.code,
                message=exc.message,
                details={"event_id": event_id},
            )
            self.audit.command(
                "unregistered",
                status=str(result.status),
                duration_ms=int((time.perf_counter() - started) * 1000),
                event_id=event_id,
                error_code=exc.code,
                exception_category="workbench_error",
            )
            return result
        return self.call(tool.command_name, arguments)

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for tool in self.registry.tools():
            tools.append(self._tool_payload(tool))
        return tools

    def _tool_payload(self, tool: ToolSpec) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": tool.mcp_name,
            "description": tool.description,
            "inputSchema": tool.input_schema(),
            "annotations": {"readOnlyHint": tool.read_only},
        }
        title = tool.declaration.get("title")
        if isinstance(title, str):
            payload["title"] = title
        return payload

    def plugin_statuses(self) -> list[dict[str, Any]]:
        return self.plugin_manager.list_statuses()

    def doctor(self) -> dict[str, Any]:
        import importlib.metadata
        import importlib.util
        import platform
        import sqlite3
        import sys
        import tempfile

        checks: list[dict[str, Any]] = []

        def add(name: str, ok: bool, detail: str) -> None:
            checks.append({"name": name, "ok": bool(ok), "detail": detail})

        python_ok = sys.version_info[:2] == (3, 13)
        add("python", python_ok, platform.python_version())

        for package, label, required in (
            ("pydantic", "pydantic", True),
            ("pymatgen", "pymatgen", False),
            ("mcp", "mcp", False),
        ):
            try:
                spec = importlib.util.find_spec(package)
                version = importlib.metadata.version(package) if spec is not None else "missing"
                add(label, spec is not None or not required, version)
            except (ImportError, importlib.metadata.PackageNotFoundError, ValueError):
                add(label, not required, "missing")

        try:
            self.config.home.mkdir(parents=True, exist_ok=True)
            handle = tempfile.NamedTemporaryFile(dir=self.config.home, prefix=".doctor-", delete=False)
            temp_path = Path(handle.name)
            handle.close()
            temp_path.unlink(missing_ok=True)
            add("config_home", True, "writable")
        except OSError:
            add("config_home", False, "not writable")

        add("config_file", True, "loaded" if self.config.source else "defaults")
        try:
            workspace_count = len(self.workspaces.list())
            add("workspaces", True, f"{workspace_count} registered")
        except WorkbenchError:
            add("workspaces", False, "registry invalid")

        failed_plugins = [status for status in self.plugin_statuses() if status["status"] == "failed"]
        enabled_loaded = all(name in self.plugin_manager.loaded_names() for name in self.config.enabled_plugins)
        add(
            "plugins",
            enabled_loaded and not failed_plugins,
            f"{len(self.plugin_manager.loaded_names())} loaded; {len(failed_plugins)} failed",
        )

        try:
            probe = sqlite3.connect(":memory:")
            try:
                probe.execute("CREATE VIRTUAL TABLE doctor_fts USING fts5(body)")
            finally:
                probe.close()
            add("sqlite_fts5", True, f"SQLite {sqlite3.sqlite_version}")
        except sqlite3.Error:
            add("sqlite_fts5", False, "FTS5 is unavailable; knowledge retrieval cannot run")

        try:
            command_names = {command.name for command in self.registry.commands()}
        except WorkbenchError:
            command_names = set()
        if "knowledge.status" in command_names:
            try:
                status = self.call_native("knowledge.status", {"summary_only": True})
            except WorkbenchError as exc:
                add("knowledge_index", False, exc.code)
            else:
                if not status.get("configured"):
                    add("knowledge_index", True, "not configured")
                else:
                    index = status.get("index") or {}
                    detail = (
                        f"{index.get('generation_id')} rev {index.get('index_revision')} "
                        f"chunks {index.get('counts', {}).get('chunks', 0)}"
                        if index
                        else "no published index"
                    )
                    add("knowledge_index", True, detail)

        return {
            "ok": all(item["ok"] for item in checks),
            "workbench_version": WORKBENCH_VERSION,
            "python": platform.python_version(),
            "checks": checks,
            "plugins": self.plugin_statuses(),
            "errors": [error.as_public_dict() for error in self.plugin_manager.errors],
        }
