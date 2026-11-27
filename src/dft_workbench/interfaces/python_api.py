"""Stable Python API over the same command registry used by CLI and MCP."""

from __future__ import annotations

from pathlib import Path

from ..core.config import Config
from ..core.models import ResultEnvelope
from ..core.runtime import Runtime


class Workbench:
    def __init__(self, config: Config | None = None, *, runtime: Runtime | None = None) -> None:
        if runtime is not None:
            self.runtime = runtime
        else:
            self.runtime = Runtime(config or Config.load())

    @classmethod
    def from_config(
        cls,
        config_path: str | Path | None = None,
        *,
        home: str | Path | None = None,
    ) -> Workbench:
        return cls(Config.load(home=home, config_path=config_path))

    @property
    def config(self) -> Config:
        return self.runtime.config

    def call(self, command: str, **params) -> ResultEnvelope:
        return self.runtime.call(command, params)

    def call_dict(self, command: str, **params) -> dict:
        return self.call(command, **params).to_jsonable()

    def list_tools(self) -> list[dict]:
        return self.runtime.list_tools()

    def plugins(self) -> list[dict]:
        return self.runtime.plugin_statuses()

    def doctor(self) -> dict:
        return self.runtime.doctor()

    def close(self) -> None:
        """Kept for context-manager parity; there is no background process."""
        return None

    def __enter__(self) -> Workbench:
        return self

    def __exit__(self, *unused) -> None:
        self.close()
