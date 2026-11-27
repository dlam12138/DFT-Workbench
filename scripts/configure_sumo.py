"""Local setup for the built-in adapter; never installs or executes model code."""

from __future__ import annotations

import argparse
from pathlib import Path

from dft_workbench.core.config import Config
from dft_workbench.core.workspace import WorkspaceRegistry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--python-executable", required=True, type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--workspace-id", default="gaas")
    parser.add_argument("--output-root", type=Path)
    args = parser.parse_args()
    executable = args.python_executable.resolve()
    if not executable.is_file():
        parser.error("Python executable does not exist")
    config = Config.load(home=args.home)
    if args.output_root:
        config.raw["security"]["output_root"] = str(args.output_root.resolve())
    config.raw.setdefault("plugins", {}).setdefault("sumo", {}).update(
        python_executable=str(executable), timeout_seconds=min(100, config.mcp.request_timeout_seconds - 1)
    )
    config.set_enabled_plugins([*config.enabled_plugins, "sumo"])
    config = Config.load(home=config.home)
    if args.workspace:
        registry = WorkspaceRegistry(config)
        records = {item.workspace_id: item for item in registry.list()}
        if args.workspace_id in records:
            if registry.get(args.workspace_id).root != args.workspace.resolve():
                parser.error("Workspace ID is already registered for another directory")
        else:
            registry.add(name=args.workspace_id, path=args.workspace.resolve(), workspace_id=args.workspace_id)
    print(f"Configured sumo in {config.home}")
    print("Use dftw call sumo.plot; a running MCP server must be restarted to load it.")


if __name__ == "__main__":
    main()
