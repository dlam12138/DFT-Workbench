"""Local setup for the built-in adapter; never installs or executes model code."""

from __future__ import annotations

import argparse
from pathlib import Path

from dft_workbench.core.config import Config
from dft_workbench.core.errors import WorkbenchError
from dft_workbench.core.workspace import WorkspaceRegistry
from dft_workbench.setup_admin import configure_sumo_backend


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--python-executable", required=True, type=Path)
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--workspace-id", default="gaas")
    parser.add_argument("--output-root", type=Path)
    args = parser.parse_args()
    try:
        configure_sumo_backend(
            python_executable=args.python_executable.absolute(),
            home=args.home,
            output_root=args.output_root,
            probe=False,
        )
        config = Config.load(home=args.home)
        if args.workspace:
            registry = WorkspaceRegistry(config)
            records = {item.workspace_id: item for item in registry.list()}
            workspace_path = args.workspace.resolve()
            if args.workspace_id in records:
                if registry.get(args.workspace_id).root != workspace_path:
                    parser.error("Workspace ID is already registered for another directory")
            else:
                registry.add(name=args.workspace_id, path=workspace_path, workspace_id=args.workspace_id)
    except WorkbenchError as exc:
        parser.error(exc.message)
    except (OSError, RuntimeError, TypeError, ValueError):
        parser.error("Could not configure Sumo with the supplied local settings")
    print(f"Configured sumo in {config.home}")
    print("Use dftw call sumo.plot; a running MCP server must be restarted to load it.")


if __name__ == "__main__":
    main()
