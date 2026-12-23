"""Hatchling build hook for supported local workbench platforms.

Builds are rejected on unsupported host platforms. Standard release wheels
remain pure-Python universal packages (``py3-none-any``).
"""

from __future__ import annotations

import sys

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

SUPPORTED_PLATFORMS = frozenset({"win32", "linux", "darwin"})


class SupportedPlatformBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if sys.platform not in SUPPORTED_PLATFORMS:
            raise RuntimeError("DFT Workbench builds are supported only on Windows, Linux, and macOS.")
