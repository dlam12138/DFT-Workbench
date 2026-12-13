"""DFT Workbench public package."""

from __future__ import annotations

from typing import Any

__all__ = ["Workbench", "WORKBENCH_VERSION"]


def __getattr__(name: str) -> Any:
    if name == "Workbench":
        from .interfaces.python_api import Workbench

        return Workbench
    if name in {"WORKBENCH_VERSION", "__version__"}:
        from .core.runtime import WORKBENCH_VERSION

        return WORKBENCH_VERSION
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
