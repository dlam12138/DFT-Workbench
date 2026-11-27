"""Narrow context object handed to plugins."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .config import Config
from .workspace import WorkspaceRegistry

if TYPE_CHECKING:
    from .runtime import Runtime


@dataclass
class PluginContext:
    plugin_name: str
    config: Config
    workspaces: WorkspaceRegistry
    runtime: Runtime

    def call(self, name: str, **params: Any) -> Any:
        """Call another public command through the registry, never by import."""
        return self.runtime.call_native(name, params)

    @property
    def temporary_storage(self) -> dict[str, Any]:
        """Return this owner's state for the current top-level Runtime call."""
        return self.runtime._temporary_storage_for(self.plugin_name)

    def resolve_workspace_file(self, workspace_id: str, relative_path: str) -> Path:
        return self.workspaces.resolve(
            workspace_id,
            relative_path,
            must_exist=True,
            must_be_file=True,
        )

    @property
    def output_root(self) -> Path:
        return self.config.security.output_root

    def log(self, message: str) -> None:
        """Record a registered event code or omit free-text diagnostics safely."""
        self.runtime.audit.plugin_event(self.plugin_name, message)
