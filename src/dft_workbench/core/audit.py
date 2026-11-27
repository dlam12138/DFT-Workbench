"""Small JSON-lines audit log that records only fixed, validated metadata."""

from __future__ import annotations

import json
import re
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import ErrorCode

_BUILTIN_PLUGINS = frozenset({"compute_jobs", "core", "data_export", "electronic_structure", "knowledge", "sumo", "vasp"})
_UNREGISTERED = "unregistered"
_STATUSES = frozenset({"ok", "partial", "unknown", "invalid", "error"})
_ERROR_CODES = frozenset(str(item) for item in ErrorCode)
_EXCEPTION_CATEGORIES = frozenset({"unexpected", "workbench_error"})
_COMMAND_PHASE = "result"
_PLUGIN_PHASE = "registration"
_DIAGNOSTIC_EVENT = "plugin_diagnostic_omitted"
_PLUGIN_FAILURE_EVENT = "plugin_initialization_failed"
_REGISTERED_PLUGIN_EVENTS = {
    ("vasp", "vasp_plugin_loaded"): "vasp_plugin_loaded",
    ("data_export", "data_export_plugin_loaded"): "data_export_plugin_loaded",
    ("electronic_structure", "electronic_structure_plugin_loaded"): "electronic_structure_plugin_loaded",
}
_EVENT_PHASES = {
    "command": frozenset({_COMMAND_PHASE}),
    _DIAGNOSTIC_EVENT: frozenset({_PLUGIN_PHASE}),
    _PLUGIN_FAILURE_EVENT: frozenset({_PLUGIN_PHASE}),
    "vasp_plugin_loaded": frozenset({_PLUGIN_PHASE}),
    "data_export_plugin_loaded": frozenset({_PLUGIN_PHASE}),
    "electronic_structure_plugin_loaded": frozenset({_PLUGIN_PHASE}),
}
_COMMON_FIELDS = frozenset({"ts", "event", "phase", "event_id"})
_COMMAND_REQUIRED_FIELDS = _COMMON_FIELDS | frozenset({"command", "status", "duration_ms"})
_PLUGIN_EVENT_FIELDS = _COMMON_FIELDS | frozenset({"plugin", "status"})
_PLUGIN_FAILURE_FIELDS = _PLUGIN_EVENT_FIELDS | frozenset({"error_code", "exception_category"})
_EVENT_FIELDS = {
    "command": (
        _COMMAND_REQUIRED_FIELDS,
        _COMMAND_REQUIRED_FIELDS | frozenset({"plugin", "error_code", "exception_category"}),
    ),
    _DIAGNOSTIC_EVENT: (_PLUGIN_EVENT_FIELDS, _PLUGIN_EVENT_FIELDS),
    _PLUGIN_FAILURE_EVENT: (_PLUGIN_FAILURE_FIELDS, _PLUGIN_FAILURE_FIELDS),
    "vasp_plugin_loaded": (_PLUGIN_EVENT_FIELDS, _PLUGIN_EVENT_FIELDS),
    "data_export_plugin_loaded": (_PLUGIN_EVENT_FIELDS, _PLUGIN_EVENT_FIELDS),
    "electronic_structure_plugin_loaded": (_PLUGIN_EVENT_FIELDS, _PLUGIN_EVENT_FIELDS),
}
_EVENT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_TIMESTAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}\+00:00")
_MAX_DURATION_MS = (1 << 63) - 1


class AuditLogger:
    """Append safe, structured events; sink failures never change tool results."""

    def __init__(self, home: Path) -> None:
        self.path = home / "logs" / "workbench.jsonl"
        self._lock = threading.Lock()
        self._commands: frozenset[str] = frozenset()
        self._command_owners: dict[str, str] = {}

    def set_registered_commands(self, names: dict[str, str]) -> None:
        """Use names from the trusted command registry to validate audit fields."""
        owners = {
            name: owner
            for name, owner in names.items()
            if type(name) is str and type(owner) is str and self._valid_plugin(owner)
        }
        self._commands = frozenset(owners)
        self._command_owners = owners

    @staticmethod
    def new_event_id() -> str:
        """Create an unguessable correlation id without relying on log I/O."""
        return secrets.token_hex(16)

    def _valid_record(self, record: dict[str, Any]) -> bool:
        if type(record) is not dict:
            return False
        if any(type(key) is not str for key in record):
            return False
        event = record.get("event")
        phase = record.get("phase")
        if type(event) is not str or type(phase) is not str:
            return False
        required_fields, allowed_fields = _EVENT_FIELDS.get(event, (None, None))
        if required_fields is None or not required_fields <= record.keys() or not record.keys() <= allowed_fields:
            return False
        if phase not in _EVENT_PHASES[event]:
            return False
        if type(record["ts"]) is not str or type(record["event_id"]) is not str:
            return False
        if _EVENT_ID_RE.fullmatch(record["event_id"]) is None:
            return False
        if _TIMESTAMP_RE.fullmatch(record["ts"]) is None:
            return False
        try:
            timestamp = datetime.fromisoformat(record["ts"])
        except ValueError:
            return False
        if timestamp.utcoffset() != UTC.utcoffset(timestamp):
            return False

        if event == "command":
            command = record["command"]
            if type(command) is not str or (command != _UNREGISTERED and command not in self._commands):
                return False
            status = record["status"]
            if type(status) is not str or status not in _STATUSES:
                return False
            duration = record["duration_ms"]
            if type(duration) is not int or not 0 <= duration <= _MAX_DURATION_MS:
                return False
            if command == _UNREGISTERED and "plugin" in record:
                return False
            if "plugin" in record:
                if not self._valid_plugin(record["plugin"]):
                    return False
                if record["plugin"] != self._command_owners[command]:
                    return False
        else:
            if not self._valid_plugin(record["plugin"]):
                return False
            status = record["status"]
            if type(status) is not str or status not in _STATUSES:
                return False
            if event == _PLUGIN_FAILURE_EVENT:
                if status != "error" or "error_code" not in record or "exception_category" not in record:
                    return False
            else:
                if status != "ok":
                    return False
                expected_plugin = next(
                    (owner for (owner, code), event_name in _REGISTERED_PLUGIN_EVENTS.items() if event_name == event),
                    None,
                )
                if expected_plugin is not None and record["plugin"] != expected_plugin:
                    return False

        if "error_code" in record:
            value = record["error_code"]
            if type(value) is not str or value not in _ERROR_CODES:
                return False
        if "exception_category" in record:
            value = record["exception_category"]
            if type(value) is not str or value not in _EXCEPTION_CATEGORIES:
                return False
        return True

    def _write(self, record: dict[str, Any]) -> bool:
        if not self._valid_record(record):
            return False
        try:
            line = json.dumps(record, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(line + "\n")
            return True
        except (OSError, TypeError, ValueError):
            # Logging must never make a scientific tool fail or fall back to stdio.
            return False

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(UTC).isoformat(timespec="milliseconds")

    def command(
        self,
        command: str,
        *,
        status: str,
        duration_ms: int,
        event_id: str,
        plugin: str | None = None,
        error_code: str | None = None,
        exception_category: str | None = None,
    ) -> None:
        registered = command if type(command) is str and command in self._commands else _UNREGISTERED
        record: dict[str, Any] = {
            "ts": self._timestamp(),
            "event": "command",
            "phase": _COMMAND_PHASE,
            "command": registered,
            "status": status,
            "duration_ms": duration_ms,
            "event_id": event_id,
        }
        if plugin is not None:
            record["plugin"] = plugin if self._valid_plugin(plugin) else _UNREGISTERED
        if error_code is not None:
            record["error_code"] = error_code
        if exception_category is not None:
            record["exception_category"] = exception_category
        self._write(record)

    def plugin_event(self, plugin: str, message: str) -> str:
        event_id = self.new_event_id()
        safe_plugin = plugin if self._valid_plugin(plugin) else _UNREGISTERED
        event = _REGISTERED_PLUGIN_EVENTS.get((safe_plugin, message)) if type(message) is str else None
        self._write(
            {
                "ts": self._timestamp(),
                "event": event or _DIAGNOSTIC_EVENT,
                "phase": _PLUGIN_PHASE,
                "plugin": safe_plugin,
                "status": "ok",
                "event_id": event_id,
            }
        )
        return event_id

    def plugin_failure(
        self,
        plugin: str,
        *,
        error_code: str,
        exception_category: str,
    ) -> str:
        event_id = self.new_event_id()
        safe_plugin = plugin if self._valid_plugin(plugin) else _UNREGISTERED
        self._write(
            {
                "ts": self._timestamp(),
                "event": _PLUGIN_FAILURE_EVENT,
                "phase": _PLUGIN_PHASE,
                "plugin": safe_plugin,
                "status": "error",
                "error_code": error_code,
                "exception_category": exception_category,
                "event_id": event_id,
            }
        )
        return event_id

    @staticmethod
    def _valid_plugin(plugin: Any) -> bool:
        return type(plugin) is str and (plugin in _BUILTIN_PLUGINS or plugin == _UNREGISTERED)
