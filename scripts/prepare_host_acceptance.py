"""Prepare isolated real-host runs or launch the actual Workbench CLI in this PID."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import tomllib
import uuid
from pathlib import Path, PurePosixPath

import tomli_w


def contained_file(root: Path, relative: str) -> Path:
    """Admit plain relative paths only, including on Windows."""
    parts = PurePosixPath(relative).parts
    if not parts or "\\" in relative or ":" in relative or any(p in {"", ".", ".."} for p in relative.split("/")):
        raise ValueError("Unsafe acceptance input path")
    if PurePosixPath(relative).is_absolute():
        raise ValueError("Absolute acceptance input path")
    candidate = root.joinpath(*parts)
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError("Acceptance input escapes its root")
    for path in [candidate, *candidate.parents]:
        if path == root.parent:
            break
        if path.is_symlink() or path.is_junction():
            raise ValueError("Acceptance inputs must not use links or junctions")
    if not candidate.is_file():
        raise ValueError("Acceptance input is not a file")
    return candidate


def save_toml(path: Path, payload: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(tomli_w.dumps(payload))


def prepare(args: argparse.Namespace) -> None:
    project = Path(__file__).resolve().parents[1]
    source_home = Path(args.source_home).resolve(strict=True)
    from dft_workbench.core.config import Config

    validated = Config.load(home=source_home)
    source_output = validated.security.output_root
    expected_output = (project / "output").resolve(strict=True)
    if source_output != expected_output:
        raise ValueError("Source output_root must be this project's production output directory")
    active_file = contained_file(source_output, "knowledge/active.json")
    active = json.loads(active_file.read_text(encoding="utf-8"))
    generation = active.get("generation_id", "")
    if re.fullmatch(r"gen_[A-Za-z0-9_-]{1,100}", generation) is None:
        raise ValueError("Invalid generation identity")
    database_relative = f"knowledge/generations/{generation}/knowledge.sqlite"
    if active.get("db_relative_path") != database_relative or active.get("schema_version") != "1.0":
        raise ValueError("Invalid active index pointer")
    database = contained_file(source_output, database_relative)
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
        revisions = connection.execute("SELECT DISTINCT document_id, revision_id FROM revisions").fetchall()
    manifests = []
    for document_id, revision_id in revisions:
        if any(re.fullmatch(r"[A-Za-z0-9_-]{1,160}", item) is None for item in (document_id, revision_id)):
            raise ValueError("Invalid immutable revision path")
        relative = f"knowledge/normalized/{document_id}/{revision_id}/manifest.json"
        source = contained_file(source_output, relative)
        manifest = json.loads(source.read_text(encoding="utf-8"))
        if manifest.get("document_id") != document_id or manifest.get("revision_id") != revision_id:
            raise ValueError("Immutable manifest identity mismatch")
        manifests.append((relative, source))
    run = project / "output" / "stage2-20261113" / "hosts" / (
        time.strftime("%Y%m%dT%H%M%S") + "-" + args.host + "-" + uuid.uuid4().hex[:8]
    )
    run.mkdir(parents=True, exist_ok=False)
    output = run / "outputs"
    test_home = run / "workbench-home"
    test_home.mkdir()
    config = copy.deepcopy(validated.raw)
    config["security"]["output_root"] = output.as_posix()
    config["core"]["data_dir"] = (test_home / "data").as_posix()
    save_toml(test_home / "config.toml", config)
    workspace_data = tomllib.loads((source_home / "workspaces.toml").read_text(encoding="utf-8"))
    save_toml(test_home / "workspaces.toml", workspace_data)
    deadline_home = run / "deadline-home"
    deadline_home.mkdir()
    short_config = copy.deepcopy(config)
    short_config["mcp"]["request_timeout_seconds"] = 1
    save_toml(deadline_home / "config.toml", short_config)
    save_toml(deadline_home / "workspaces.toml", workspace_data)
    copies = [(database_relative, database), ("knowledge/active.json", active_file), *manifests]
    for name in ("current.json", "tombstones.json"):
        relative = "knowledge/state/" + name
        if (source_output / relative).exists():
            copies.append((relative, contained_file(source_output, relative)))
    digests = []
    for relative, source in copies:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as handle, source.open("rb") as origin:
            shutil.copyfileobj(origin, handle)
        digests.append({"relative_path": relative, "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
    plan = {
        "run_dir": run.as_posix(), "project": project.as_posix(), "host": args.host,
        "home": test_home.as_posix(), "deadline_home": deadline_home.as_posix(),
        "output_root": output.as_posix(), "python": sys.executable,
        "server_script": Path(__file__).resolve().as_posix(),
        "index_revision": active["index_revision"], "generation_id": generation,
        "copied_manifests": len(manifests), "raw_sources_copied": False,
        "normalized_text_copied": False, "index_contains_local_text": True,
        "copied_input_hashes": digests,
    }
    (run / "plan.json").write_text(json.dumps(plan, indent=2), encoding="utf-8")
    print(run / "plan.json")


def serve(args: argparse.Namespace) -> None:
    # This is the real Workbench CLI, in the exact PID recorded for this run.
    record = Path(args.record)
    home = Path(args.home).resolve(strict=True)
    if record.parent.resolve() != home.parent:
        raise ValueError("PID records must belong to this isolated run")
    disconnect_flag = record.with_name(record.stem + "-disconnect-" + uuid.uuid4().hex + ".flag")
    with record.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"pid": os.getpid(), "started_at": time.time(),
                                 "disconnect_flag": disconnect_flag.as_posix()}) + "\n")

    def disconnect_when_requested() -> None:
        while not disconnect_flag.exists():
            time.sleep(0.05)
        # Only this exact wrapper process observes its unique flag. Historical
        # PIDs are never used as authority to terminate another process.
        os._exit(86)

    threading.Thread(target=disconnect_when_requested, daemon=True).start()
    sys.argv = ["dftw", "--home", str(home), "mcp", "serve"]
    from dft_workbench.interfaces.cli import main

    raise SystemExit(main())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--source-home", required=True)
    prep.add_argument("--host", choices=("dsh", "codex"), required=True)
    server = sub.add_parser("serve")
    server.add_argument("--home", required=True)
    server.add_argument("--record", required=True)
    args = parser.parse_args()
    (prepare if args.mode == "prepare" else serve)(args)


if __name__ == "__main__":
    main()
