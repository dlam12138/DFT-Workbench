from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from dft_workbench import Workbench
from dft_workbench.core.config import Config
from dft_workbench.plugins.data_export import publication


def _wait(path: Path, timeout: float = 60.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if path.exists():
            return True
        time.sleep(0.02)
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("compete", "hold-link"), required=True)
    parser.add_argument("--home", required=True)
    parser.add_argument("--output-path", required=True)
    parser.add_argument("--barrier-dir", required=True)
    parser.add_argument("--role", required=True)
    parser.add_argument("--stop-after-link", type=int, default=0)
    args = parser.parse_args()
    home = Path(args.home)
    barrier = Path(args.barrier_dir)
    barrier.mkdir(parents=True, exist_ok=True)
    config = Config.load(home=home, config_path=home / "config.toml")

    if args.mode == "compete":
        (barrier / f"{args.role}.ready").write_text("ready", encoding="ascii")
        if not _wait(barrier / "go"):
            raise SystemExit(77)
    else:
        original = publication._link_no_replace
        count = 0

        def held_link(source: Path, target: Path) -> None:
            nonlocal count
            original(source, target)
            count += 1
            if count == args.stop_after_link:
                (barrier / "reached").write_text(str(count), encoding="ascii")
                if not _wait(barrier / "release"):
                    raise SystemExit(78)

        publication._link_no_replace = held_link

    with Workbench(config=config) as workbench:
        result = workbench.call(
            "data_export.export",
            workspace_id="project",
            calculation_path="calc-001",
            series_name="ionic_energy",
            format="json",
            output_path=args.output_path,
        )
    print(json.dumps(result.to_jsonable(), ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
