"""Hatchling build hook for the Windows-only local workbench.

All builds are rejected on non-Windows hosts. Standard release wheels carry the
current interpreter's Windows platform tag so pip refuses them on other
operating systems. Editable installs remain available for Windows development;
Hatchling resets their tag to ``py3-none-any`` itself.
"""

from __future__ import annotations

import sys
import sysconfig

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class WindowsOnlyBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if sys.platform != "win32":
            raise RuntimeError("DFT Workbench builds are supported only on Windows.")
        if self.target_name != "wheel":
            return
        if version == "editable":
            return
        platform_tag = sysconfig.get_platform().replace("-", "_").replace(".", "_")
        build_data["tag"] = f"py3-none-{platform_tag}"
