"""Trusted, offline local initialization; deliberately absent from model tools.

The eight resource inputs are maintained once in ``knowledge/``. Hatch maps that
same allowlist into the wheel; source and sdist execution read the original files.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import tomli_w

from .core.config import Config
from .core.errors import ErrorCode, WorkbenchError
from .core.security import resolve_output_path

RESOURCE_PATHS = (
    "topics/bands.md",
    "topics/convergence.md",
    "topics/dos.md",
    "topics/relaxation.md",
    "topics/static-scf.md",
    "topics/troubleshooting.md",
    "catalog/vocabulary.toml",
    "catalog/starter.toml",
)


def load_resources() -> dict[str, bytes]:
    """Select one complete resource group, never mix package and source files."""
    packaged = resources.files("dft_workbench").joinpath("_starter_resources")
    try:
        if packaged.is_dir():
            selected = packaged
        else:
            source_root = Path(__file__).resolve().parents[2]
            if (
                packaged.is_file()
                or Path(__file__).resolve().parent != source_root / "src/dft_workbench"
                or not (source_root / "pyproject.toml").is_file()
            ):
                raise OSError("No complete resource layout")
            selected = source_root / "knowledge"
        return {relative: selected.joinpath(relative).read_bytes() for relative in RESOURCE_PATHS}
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "The starter resource group is incomplete or unavailable.") from None


@dataclass(frozen=True)
class _OwnedPath:
    path: Path
    device: int
    inode: int
    birth_ns: int | None
    content_hash: str | None = None

    @classmethod
    def capture(cls, path: Path, stat: os.stat_result, content: bytes | None = None) -> _OwnedPath:
        return cls(path, stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", None),
                   hashlib.sha256(content).hexdigest() if content is not None else None)

    def is_owned(self) -> bool:
        try:
            stat = self.path.lstat()
            if (stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", None)) != (self.device, self.inode, self.birth_ns):
                return False
            if self.path.is_symlink() or getattr(self.path, "is_junction", lambda: False)():
                return False
            if self.content_hash is not None:
                if hashlib.sha256(self.path.read_bytes()).hexdigest() != self.content_hash:
                    return False
                after = self.path.lstat()
                return (after.st_dev, after.st_ino, getattr(after, "st_birthtime_ns", None)) == (self.device, self.inode, self.birth_ns)
            return self.path.is_dir()
        except OSError:
            return False

    def remove_if_owned(self) -> None:
        """Never unlink a later foreign replacement or a file modified in place."""
        try:
            if not self.is_owned():
                return
            if self.content_hash is not None:
                self.path.unlink()
            else:
                self.path.rmdir()
        except OSError:
            pass


def _create_file(path: Path, content: bytes, owned: list[_OwnedPath]) -> _OwnedPath:
    try:
        with path.open("xb") as handle:
            record = _OwnedPath.capture(path, os.fstat(handle.fileno()), content)
            owned.append(record)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        return record
    except FileExistsError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Starter initialization refuses to replace an existing file.") from None


def _commit_new(path: Path, content: bytes, owned: list[_OwnedPath]) -> None:
    """Publish a complete file atomically using a same-filesystem no-replace link.

    os.replace is intentionally unsuitable here: even another trusted local
    process must not lose a configuration created after our empty-home check.
    Unsupported hard-link filesystems fail safely, without a replacing fallback.
    """
    temporary = path.with_name(f".starter-{uuid.uuid4().hex}.tmp")
    record = _create_file(temporary, content, owned)
    if not record.is_owned():
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A starter management file changed during initialization.")
    try:
        os.link(temporary, path)
    except FileExistsError:
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Starter initialization refuses to replace an existing file.") from None
    owned.append(_OwnedPath(path, record.device, record.inode, record.birth_ns, record.content_hash))
    record.remove_if_owned()
    if os.path.lexists(temporary):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A starter management file changed during initialization.")
    owned.remove(record)


def _check_admin_paths(home: Path, *, registry_created: bool = False) -> None:
    names = ("config.toml", "workspaces.tmp") if registry_created else ("config.toml", "workspaces.toml", "workspaces.tmp")
    if any(os.path.lexists(home / name) for name in names):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Starter initialization refuses existing management files.")


def _reject_links(path: Path) -> None:
    for item in (path, *path.parents):
        if item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Starter initialization does not accept linked paths.")


def initialize_starter(home: str | Path) -> dict:
    """Initialize an empty home, without fetching anything or replacing files.

    Configuration is the last atomic commit. On failure, remove only the files
    created by this invocation; unexpected foreign files are never removed.
    The local CLI must supply an explicit home, so environment configuration
    cannot accidentally redirect this management operation to a live home.
    """
    requested = Path(home).expanduser().absolute()
    _reject_links(requested)
    if requested.exists() and (not requested.is_dir() or any(requested.iterdir())):
        raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Starter initialization requires a new or empty home.")
    payloads = load_resources()
    config = Config.load(home=requested, config_path=requested / "config.toml")
    owned: list[_OwnedPath] = []
    lock = requested / ".starter-init.lock"
    lock_record: _OwnedPath | None = None
    try:
        requested.mkdir(parents=True, exist_ok=True)
        _reject_links(requested)
        lock_record = _create_file(lock, b"", owned)
        if any(item != lock for item in requested.iterdir()):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "Starter initialization requires an empty home.")
        output = config.security.output_root
        output.mkdir(exist_ok=False)
        owned.append(_OwnedPath.capture(output, output.stat()))
        target = resolve_output_path(output, "starter")
        target.mkdir(exist_ok=False)
        owned.append(_OwnedPath.capture(target, target.stat()))
        for relative, content in payloads.items():
            destination = resolve_output_path(output, f"starter/{relative}")
            if not any(item.path == destination.parent for item in owned):
                owned.append(_OwnedPath.capture(destination.parent, destination.parent.stat()))
            _create_file(destination, content, owned)
        manifest = {
            "schema_version": "1.0",
            "kind": "authored_offline_starter",
            "files": [
                {"path": relative, "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
                for relative, content in sorted(payloads.items())
            ],
        }
        marker = resolve_output_path(output, "starter/manifest.json")
        _create_file(marker, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), owned)
        config.raw["core"]["enabled_plugins"] = ["knowledge"]
        config.raw["security"]["allowed_roots"] = [str(target)]
        config.raw["plugins"]["knowledge"] = {
            "workspace_id": "starter",
            "catalog_path": "catalog/starter.toml",
            "vocabulary_path": "catalog/vocabulary.toml",
            "fetch_delay_ms": 0,
        }
        # Validate the complete config using the existing owning schema before
        # publishing it; serialization here is only trusted local management.
        Config(home=requested, config_path=config.config_path, source=None, raw=config.raw)
        registry = {"schema_version": "1.0", "workspaces": {"starter": {
            "name": "Workbench offline starter", "path": str(target),
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }}}
        _check_admin_paths(requested)
        _commit_new(requested / "workspaces.toml", tomli_w.dumps(registry).encode("utf-8"), owned)
        _check_admin_paths(requested, registry_created=True)
        if not all(item.is_owned() for item in owned):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A starter file changed during initialization.")
        _commit_new(config.config_path, tomli_w.dumps(config.raw).encode("utf-8"), owned)
        if not all(item.is_owned() for item in owned):
            raise WorkbenchError(ErrorCode.OUTPUT_EXISTS, "A starter file changed during initialization.")
        return {"ok": True, "workspace_id": "starter", "resource_count": len(payloads), "fetched": False}
    except (OSError, WorkbenchError) as exc:
        for item in reversed(owned):
            item.remove_if_owned()
        if isinstance(exc, WorkbenchError):
            raise
        raise WorkbenchError(
            ErrorCode.CONFIG_WRITE_FAILED, "Starter initialization did not complete; no existing resources were replaced."
        ) from None
    finally:
        if lock_record is not None:
            lock_record.remove_if_owned()
