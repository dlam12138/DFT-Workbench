#!/usr/bin/env bash
set -euo pipefail

PYTHON_BIN="${PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  if command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
  elif command -v python >/dev/null 2>&1; then
    PYTHON_BIN="python"
  else
    echo "python3 is required for DFT Workbench POSIX skill installation." >&2
    exit 1
  fi
fi

exec "$PYTHON_BIN" - "$@" <<'PY'
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
import time
import uuid
from pathlib import Path

MANIFEST_NAME = "manifest.json"
KNOWN_PUBLIC_SKILL_IDS = (
    "vasp-research-workflow",
    "vasp-sumo-plots",
    "vasp-origin-tutorial-plots",
)
WINDOWS_RESERVED_RE = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.IGNORECASE)
SKILL_DIR_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_os_root_alias(path: Path) -> bool:
    if sys.platform != "darwin":
        return False
    if path not in {Path("/tmp"), Path("/var"), Path("/etc")}:
        return False
    try:
        return path.is_symlink() and path.resolve() == Path("/private") / path.name
    except OSError:
        return False


def _assert_no_symlink_components(path: Path) -> None:
    absolute = path.absolute()
    chain = [*reversed(absolute.parents), absolute]
    for index, item in enumerate(chain):
        is_last = index == len(chain) - 1
        if not is_last and _is_os_root_alias(item):
            continue
        try:
            item_stat = item.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RuntimeError(f"Could not inspect installer path: {item}") from exc
        if stat.S_ISLNK(item_stat.st_mode):
            raise RuntimeError("Symlinks are not accepted in installer paths.")
        if not is_last and not stat.S_ISDIR(item_stat.st_mode):
            raise RuntimeError("An installer path component is not a directory.")


def _assert_safe_relative_path(relative_path: str) -> None:
    if (
        not relative_path
        or any(ch in relative_path for ch in '\\:*?"<>|')
        or relative_path.startswith("/")
        or relative_path.endswith("/")
        or os.path.isabs(relative_path)
    ):
        raise RuntimeError("Manifest contains an unsafe relative path.")
    for part in relative_path.split("/"):
        if (
            not part
            or part in {".", ".."}
            or part.endswith((".", " "))
            or WINDOWS_RESERVED_RE.match(part) is not None
        ):
            raise RuntimeError("Manifest contains an unsafe relative path.")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _candidate_skill_ids(skills_root: Path) -> list[str]:
    ids = list(KNOWN_PUBLIC_SKILL_IDS)
    for entry in sorted(skills_root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        if entry.name == "dft-vasp-research-workflow":
            continue
        if SKILL_DIR_RE.fullmatch(entry.name) is None:
            continue
        if (entry / MANIFEST_NAME).is_file() and entry.name not in ids:
            ids.append(entry.name)
    return sorted(set(ids))


def _load_manifest(skills_root: Path, skill_id: str) -> dict:
    if skill_id not in _candidate_skill_ids(skills_root):
        raise RuntimeError("Unknown public Skill ID. Use --list to see registered package candidates.")
    source_dir = skills_root / skill_id
    manifest_path = source_dir / MANIFEST_NAME
    if not source_dir.is_dir() or not manifest_path.is_file():
        raise RuntimeError(f"Skill '{skill_id}' has no manifest.json and is not registered for installation.")
    _assert_no_symlink_components(source_dir)
    _assert_no_symlink_components(manifest_path)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Skill manifest is not valid JSON.") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("package_id") != skill_id
        or manifest.get("redistribution") != "public"
        or not manifest.get("version")
        or not manifest.get("verified_at")
    ):
        raise RuntimeError("Skill manifest identity, public redistribution status, version, or verification date is invalid.")
    declared = manifest.get("files")
    if not isinstance(declared, list) or not 1 <= len(declared) <= 256:
        raise RuntimeError("Skill manifest file list is empty or exceeds the installer limit.")

    seen: set[str] = set()
    expected_hashes: dict[str, list[str]] = {}
    manifest_count = 0
    for entry in declared:
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("purpose"):
            raise RuntimeError("Each manifest file entry must have a path and purpose.")
        relative = str(entry["path"])
        _assert_safe_relative_path(relative)
        if relative in seen:
            raise RuntimeError("Skill manifest contains a duplicate file path.")
        seen.add(relative)
        if relative == MANIFEST_NAME:
            manifest_count += 1
            if entry.get("sha256"):
                raise RuntimeError("The manifest's own SHA-256 must be null; the installer verifies it against the source manifest bytes.")
        else:
            sha_lf = str(entry.get("sha256") or "")
            sha_crlf = str(entry.get("sha256_crlf") or "")
            if SHA256_RE.fullmatch(sha_lf) is None or SHA256_RE.fullmatch(sha_crlf) is None:
                raise RuntimeError("Each payload file must declare lowercase LF and CRLF SHA-256 digests.")
            source_path = source_dir.joinpath(*relative.split("/"))
            _assert_no_symlink_components(source_path)
            try:
                src_stat = source_path.lstat()
            except OSError as exc:
                raise RuntimeError("A manifest-listed source file is missing.") from exc
            if stat.S_ISLNK(src_stat.st_mode) or not stat.S_ISREG(src_stat.st_mode):
                raise RuntimeError("Manifest-listed source paths must be regular files, not directories or links.")
            actual_hash = _sha256_file(source_path)
            if actual_hash not in {sha_lf, sha_crlf}:
                raise RuntimeError("A manifest-listed source file does not match a declared SHA-256.")
            expected_hashes[relative] = [sha_lf, sha_crlf]
    if manifest_count != 1:
        raise RuntimeError("Skill manifest must list manifest.json exactly once.")
    expected_hashes[MANIFEST_NAME] = [_sha256_file(manifest_path)]
    return {
        "skill_id": skill_id,
        "source_dir": source_dir,
        "manifest_path": manifest_path,
        "manifest": manifest,
        "entries": declared,
        "expected_hashes": expected_hashes,
    }


def _tree_file_paths(directory: Path) -> list[str]:
    root = directory.resolve()
    files: list[str] = []
    stack = [root]
    while stack:
        current = stack.pop()
        for item in sorted(current.iterdir(), key=lambda p: p.name):
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise RuntimeError("Installed Skill tree contains a symlink.")
            if stat.S_ISDIR(info.st_mode):
                stack.append(item)
            elif stat.S_ISREG(info.st_mode):
                files.append(item.relative_to(root).as_posix())
            else:
                raise RuntimeError("Installed Skill tree contains a non-regular entry.")
    return sorted(files)


def _assert_install_matches_manifest(package: dict, directory: Path) -> None:
    if not directory.is_dir():
        raise RuntimeError("Skill install directory is missing.")
    _assert_no_symlink_components(directory)
    actual_files = _tree_file_paths(directory)
    expected_files = sorted(str(entry["path"]) for entry in package["entries"])
    if actual_files != expected_files:
        raise RuntimeError("Installed Skill file set does not exactly match manifest.json.")
    for relative in expected_files:
        file_path = directory.joinpath(*relative.split("/"))
        _assert_no_symlink_components(file_path)
        if not file_path.is_file():
            raise RuntimeError("A manifest-listed installed file is missing.")
        if _sha256_file(file_path) not in package["expected_hashes"][relative]:
            raise RuntimeError("An installed file does not match its expected SHA-256.")


def _remove_stage(path: Path | None) -> None:
    if path is not None and path.is_dir():
        _assert_no_symlink_components(path)
        _tree_file_paths(path)
        shutil.rmtree(path)


def _move_dir(source: Path, destination: Path) -> None:
    for attempt in range(4):
        try:
            os.rename(source, destination)
            return
        except OSError:
            if attempt == 3:
                raise
            time.sleep(0.05 * (attempt + 1))


def _check_non_overlapping(source_dir: Path, destination: Path) -> None:
    src = source_dir.resolve()
    dst = Path(os.path.abspath(os.fspath(destination)))
    if dst == src or dst.is_relative_to(src) or src.is_relative_to(dst):
        raise RuntimeError("Destination must not overlap the package source directory.")


def _install_skill(package: dict, destination: Path, *, force: bool) -> None:
    _check_non_overlapping(package["source_dir"], destination)
    dst_abs = Path(os.path.abspath(os.fspath(destination)))
    parent = dst_abs.parent
    _assert_no_symlink_components(parent)
    parent.mkdir(parents=True, exist_ok=True)
    _assert_no_symlink_components(parent)

    dst_exists = dst_abs.exists() or dst_abs.is_symlink()
    if dst_exists:
        info = dst_abs.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            if stat.S_ISLNK(info.st_mode):
                raise RuntimeError("Symlinks are not accepted in installer paths.")
            raise RuntimeError("Destination exists and is not a directory.")
        _assert_no_symlink_components(dst_abs)
        _tree_file_paths(dst_abs)
        if not force:
            raise RuntimeError("Destination already exists; refusing to overwrite. Use --force to stage a replacement.")

    token = uuid.uuid4().hex
    skill_id = package["skill_id"]
    stage = parent / f".{skill_id}.stage-{token}"
    backup = parent / f".{skill_id}.backup-{token}"
    failed = parent / f".{skill_id}.failed-{token}"
    old_moved = False
    new_moved = False

    try:
        stage.mkdir(exist_ok=False)
        for entry in package["entries"]:
            relative = str(entry["path"])
            src_file = package["source_dir"].joinpath(*relative.split("/"))
            staged_file = stage.joinpath(*relative.split("/"))
            _assert_no_symlink_components(src_file)
            if not src_file.is_file():
                raise RuntimeError("A manifest-listed source file disappeared during installation.")
            staged_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, staged_file)
        _assert_install_matches_manifest(package, stage)

        if dst_exists:
            _move_dir(dst_abs, backup)
            old_moved = True
        _move_dir(stage, dst_abs)
        new_moved = True
        _assert_install_matches_manifest(package, dst_abs)

        print(f"Installed {skill_id} -> {dst_abs}")
        if old_moved:
            print(f"Previous directory preserved at {backup}")
    except Exception:
        if new_moved and dst_abs.is_dir():
            try:
                _move_dir(dst_abs, failed)
            except OSError:
                print("Warning: Could not move the failed new copy; inspect the destination and preserved backup.", file=sys.stderr)
        if old_moved and backup.is_dir() and not dst_abs.exists():
            try:
                _move_dir(backup, dst_abs)
            except OSError:
                print(f"Warning: Original directory remains preserved at {backup} and could not be restored automatically.", file=sys.stderr)
        try:
            _remove_stage(stage)
        except Exception:
            print(f"Warning: Staging directory was preserved at {stage}.", file=sys.stderr)
        if failed.is_dir():
            print(f"Warning: Failed replacement was preserved at {failed}.", file=sys.stderr)
        raise


def _parse_args(argv: list[str]) -> dict:
    opts = {
        "target": "",
        "project_root": os.getcwd(),
        "dsh_home": os.environ.get("DSH_HOME") or str(Path.home() / ".dsh"),
        "skill": "vasp-research-workflow",
        "target_dir": "",
        "codex": False,
        "dsh": False,
        "list": False,
        "check": False,
        "force": False,
    }
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in {"--target", "--project-root", "--dsh-home", "--skill", "--target-dir"}:
            if i + 1 >= len(argv):
                raise RuntimeError(f"Missing value for {arg}.")
            key = arg.lstrip("-").replace("-", "_")
            opts[key] = argv[i + 1]
            i += 2
        elif arg == "--codex":
            opts["codex"] = True
            i += 1
        elif arg == "--dsh":
            opts["dsh"] = True
            i += 1
        elif arg == "--list":
            opts["list"] = True
            i += 1
        elif arg == "--check":
            opts["check"] = True
            i += 1
        elif arg == "--force":
            opts["force"] = True
            i += 1
        else:
            raise RuntimeError(f"Unknown argument: {arg}")
    return opts


def main(argv: list[str]) -> int:
    if sys.platform not in {"linux", "darwin"}:
        raise RuntimeError("install-skills.sh supports only Linux and macOS hosts; use install-skills.ps1 on Windows.")
    opts = _parse_args(argv)
    if opts["target"] and opts["target"] not in {"codex", "dsh", "both"}:
        raise RuntimeError(f"Invalid target: {opts['target']}")
    if opts["list"] and opts["check"]:
        raise RuntimeError("Use either --list or --check, not both.")
    if opts["force"] and (opts["list"] or opts["check"]):
        raise RuntimeError("--force applies only to installation.")
    if opts["target_dir"] and (opts["target"] or opts["codex"] or opts["dsh"]):
        raise RuntimeError("Use --target-dir by itself; do not combine it with --target, --codex, or --dsh.")
    if opts["target_dir"]:
        leaf = Path(os.path.abspath(opts["target_dir"])).name
        if leaf.casefold() != str(opts["skill"]).casefold():
            raise RuntimeError("--target-dir must name the exact directory for the selected Skill.")
    if (opts["codex"] or opts["dsh"]) and opts["target"]:
        raise RuntimeError("Use either --target or the named --codex/--dsh switches.")

    project_root = Path(os.path.abspath(opts["project_root"]))
    skills_root = project_root / "skills"
    if not skills_root.is_dir():
        raise RuntimeError("Skills directory not found under --project-root.")

    def selected_roots() -> list[Path]:
        if opts["target_dir"]:
            return [Path(os.path.abspath(opts["target_dir"]))]
        if opts["codex"] and opts["dsh"]:
            selection = "both"
        elif opts["codex"]:
            selection = "codex"
        elif opts["dsh"]:
            selection = "dsh"
        elif opts["target"]:
            selection = opts["target"]
        else:
            selection = "both"
        roots = []
        if selection in {"codex", "both"}:
            roots.append(Path(os.path.abspath(project_root / ".agents" / "skills")))
        if selection in {"dsh", "both"}:
            roots.append(Path(os.path.abspath(Path(opts["dsh_home"]) / "skills")))
        return roots

    def destinations_for(skill_id: str) -> list[Path]:
        roots = selected_roots()
        if opts["target_dir"]:
            return roots
        return [root / skill_id for root in roots]

    if opts["list"]:
        for candidate in _candidate_skill_ids(skills_root):
            manifest_path = skills_root / candidate / MANIFEST_NAME
            if manifest_path.is_file():
                try:
                    _load_manifest(skills_root, candidate)
                    state = "registered"
                except Exception:
                    state = "not installable: manifest validation failed"
            else:
                state = "not registered: manifest.json missing"
            target_text = (
                os.path.abspath(opts["target_dir"])
                if opts["target_dir"] and candidate == opts["skill"]
                else ("(use --target-dir for selected Skill)" if opts["target_dir"] else "; ".join(str(p) for p in destinations_for(candidate)))
            )
            print(f"{candidate}\t{state}\t{target_text}")
        return 0

    package = _load_manifest(skills_root, str(opts["skill"]))
    destinations = destinations_for(str(opts["skill"]))
    if opts["check"]:
        for destination in destinations:
            _assert_install_matches_manifest(package, destination)
            print(f"Check passed: {destination}")
        return 0

    for destination in destinations:
        _check_non_overlapping(package["source_dir"], destination)
        dst_abs = Path(os.path.abspath(os.fspath(destination)))
        parent = dst_abs.parent
        _assert_no_symlink_components(parent)
        if dst_abs.exists() or dst_abs.is_symlink():
            info = dst_abs.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                if stat.S_ISLNK(info.st_mode):
                    raise RuntimeError("Symlinks are not accepted in installer paths.")
                raise RuntimeError("Destination exists and is not a directory.")
            _assert_no_symlink_components(dst_abs)
            _tree_file_paths(dst_abs)
            if not opts["force"]:
                raise RuntimeError("Destination already exists; refusing to overwrite. Use --force to stage a replacement.")

    for destination in destinations:
        _install_skill(package, destination, force=bool(opts["force"]))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
PY
