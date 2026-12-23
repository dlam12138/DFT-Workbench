"""Explicit workspace registry. Agents address workspaces by ID, never by disk path."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import tempfile
import threading
import time
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import Config
from .errors import ErrorCode, WorkbenchError
from .models import WorkspaceInfo
from .security import canonical_path, is_within, resolve_within

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_REGISTRY_LOCKS: dict[str, threading.RLock] = {}
_REGISTRY_LOCKS_GUARD = threading.Lock()
_REGISTRY_LOCK_STATE = threading.local()
WORKSPACE_REGISTRY_LOCK_TIMEOUT_SECONDS = 5.0
_REGISTRY_LOCK_RETRY_INTERVAL_SECONDS = 0.025


def validate_workspace_id(workspace_id: str) -> str:
    """Validate and return a workspace ID using the registry's public rule."""
    if not isinstance(workspace_id, str) or _ID_RE.fullmatch(workspace_id) is None:
        raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace ID must match [a-z0-9][a-z0-9_-]{0,63}.")
    return workspace_id


def _is_lock_contention(error: OSError) -> bool:
    return error.errno in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK} or getattr(error, "winerror", None) in {32, 33}


def _lock_fd_nonblocking(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(handle: Any) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def workspace_registry_lock(home: Path) -> Iterator[None]:
    """Serialize workspace metadata updates across threads and local processes."""
    deadline = time.monotonic() + WORKSPACE_REGISTRY_LOCK_TIMEOUT_SECONDS
    normalized_home = canonical_path(home)
    key = os.path.normcase(str(normalized_home))
    with _REGISTRY_LOCKS_GUARD:
        process_lock = _REGISTRY_LOCKS.setdefault(key, threading.RLock())
    if not process_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
        raise WorkbenchError(
            ErrorCode.CONFIG_WRITE_FAILED,
            "Timed out waiting for the workspace registry lock.",
        )
    depths: dict[str, int] = getattr(_REGISTRY_LOCK_STATE, "depths", {})
    nested = depths.get(key, 0) > 0
    if nested:
        depths[key] += 1
    try:
        if nested:
            yield
            return
        normalized_home.mkdir(parents=True, exist_ok=True)
        lock_path = normalized_home / ".workspace-registry.lock"
        if lock_path.is_symlink() or getattr(lock_path, "is_junction", lambda: False)():
            raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Workspace registry lock must not be a link.")
        with lock_path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            while True:
                try:
                    _lock_fd_nonblocking(handle)
                    break
                except OSError as exc:
                    if not _is_lock_contention(exc):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise WorkbenchError(
                            ErrorCode.CONFIG_WRITE_FAILED,
                            "Timed out waiting for the workspace registry lock.",
                        ) from None
                    time.sleep(min(_REGISTRY_LOCK_RETRY_INTERVAL_SECONDS, remaining))
            depths[key] = 1
            _REGISTRY_LOCK_STATE.depths = depths
            try:
                yield
            finally:
                depths.pop(key, None)
                _unlock_fd(handle)
    except OSError:
        raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not lock the workspace registry.") from None
    finally:
        if nested:
            depths[key] -= 1
        process_lock.release()


@dataclass(frozen=True)
class Workspace:
    workspace_id: str
    name: str
    root: Path
    created_at: str


class WorkspaceRegistry:
    def __init__(self, config: Config, *, snapshot: tuple[Workspace, ...] | None = None) -> None:
        self.config = config
        self.path = config.home / "workspaces.toml"
        self._snapshot = None if snapshot is None else {item.workspace_id: item for item in snapshot}
        self._workspaces: dict[str, Workspace] = dict(self._snapshot) if self._snapshot is not None else {}
        self._cached_raw: bytes | None = None

    def load(self) -> None:
        if self._snapshot is not None:
            if not self._workspaces:
                self._workspaces.update(self._snapshot)
            return
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            self._workspaces.clear()
            self._cached_raw = None
            return
        except OSError:
            self._workspaces.clear()
            self._cached_raw = None
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace registry is unreadable.") from None
        if raw == self._cached_raw:
            return
        self._workspaces.clear()
        self._cached_raw = None
        try:
            payload = tomllib.loads(raw.decode("utf-8"))
        except (UnicodeError, tomllib.TOMLDecodeError):
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace registry is unreadable.") from None
        if payload.get("schema_version") != "1.0":
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace registry schema is unsupported.")
        entries = payload.get("workspaces", {})
        if not isinstance(entries, dict):
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "The workspace registry is malformed.")
        for workspace_id, entry in entries.items():
            if _ID_RE.fullmatch(workspace_id) is None or not isinstance(entry, dict):
                raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace record is malformed.")
            name, root, created_at = entry.get("name"), entry.get("path"), entry.get("created_at")
            if not all(isinstance(item, str) and item for item in (name, root, created_at)):
                raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "A workspace record is incomplete.")
            self._workspaces[workspace_id] = Workspace(
                workspace_id=workspace_id,
                name=name,
                root=canonical_path(Path(root)),
                created_at=created_at,
            )
        self._cached_raw = raw

    def _ensure_loaded(self) -> None:
        self.load()

    def _save(self) -> None:
        import tomli_w

        self.config.ensure_home()
        self._cached_raw = None
        payload = {
            "schema_version": "1.0",
            "workspaces": {
                item.workspace_id: {
                    "name": item.name,
                    "path": str(item.root),
                    "created_at": item.created_at,
                }
                for item in sorted(self._workspaces.values(), key=lambda value: value.workspace_id)
            },
        }
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="\n", dir=self.path.parent,
                prefix=".workspaces-", suffix=".tmp", delete=False,
            ) as handle:
                temporary = Path(handle.name)
                handle.write(tomli_w.dumps(payload))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except OSError:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save the workspace registry.") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def add(self, *, name: str, path: str | Path, workspace_id: str | None = None) -> WorkspaceInfo:
        self._require_writable()
        with workspace_registry_lock(self.config.home):
            self.load()
            clean_name = name.strip() if isinstance(name, str) else ""
            if not clean_name or len(clean_name) > 128:
                raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace name must be 1-128 characters.")
            raw_path = Path(path).expanduser()
            if not raw_path.is_absolute():
                raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace path must be absolute.")
            if raw_path.is_symlink() or getattr(raw_path, "is_junction", lambda: False)():
                raise WorkbenchError(ErrorCode.PATH_SYMLINK_DENIED, "Workspace root must not be a link.")
            root = canonical_path(raw_path)
            if not root.exists() or not root.is_dir():
                raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace path must be an existing directory.")
            if self.config.security.allowed_roots and not any(
                is_within(allowed, root) for allowed in self.config.security.allowed_roots
            ):
                raise WorkbenchError(ErrorCode.PATH_OUTSIDE_WORKSPACE, "Workspace path is outside allowed roots.")
            for existing in self._workspaces.values():
                if canonical_path(existing.root) == root:
                    raise WorkbenchError(ErrorCode.WORKSPACE_EXISTS, "This directory is already registered.")

            candidate_id = workspace_id or self._suggest_id(clean_name)
            validate_workspace_id(candidate_id)
            if candidate_id in self._workspaces:
                raise WorkbenchError(ErrorCode.WORKSPACE_EXISTS, "Workspace ID already exists.")
            record = Workspace(
                workspace_id=candidate_id,
                name=clean_name,
                root=root,
                created_at=datetime.now(UTC).isoformat(timespec="seconds"),
            )
            self._workspaces[candidate_id] = record
            self._save()
            return WorkspaceInfo(workspace_id=record.workspace_id, name=record.name, root=str(record.root))

    def _suggest_id(self, name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
        if not base:
            base = "workspace-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
        base = base[:48].strip("-") or "workspace"
        candidate = base
        suffix = 2
        while candidate in self._workspaces:
            candidate = f"{base}-{suffix}"
            suffix += 1
        return candidate

    def remove(self, workspace_id: str) -> None:
        self._require_writable()
        with workspace_registry_lock(self.config.home):
            self.load()
            if workspace_id not in self._workspaces:
                raise WorkbenchError(ErrorCode.WORKSPACE_NOT_FOUND, "Workspace ID is not registered.")
            del self._workspaces[workspace_id]
            self._save()

    def _require_writable(self) -> None:
        if self._snapshot is not None:
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "The workspace registry is read-only.")

    def get(self, workspace_id: str) -> Workspace:
        self.load()
        if not isinstance(workspace_id, str) or workspace_id not in self._workspaces:
            raise WorkbenchError(ErrorCode.WORKSPACE_NOT_FOUND, "Workspace ID is not registered.")
        return self._workspaces[workspace_id]

    def list(self, *, include_roots: bool = False) -> list[WorkspaceInfo]:
        self.load()
        return [
            WorkspaceInfo(
                workspace_id=item.workspace_id,
                name=item.name,
                root=str(item.root) if include_roots else None,
            )
            for item in sorted(self._workspaces.values(), key=lambda value: value.workspace_id)
        ]

    def resolve(
        self,
        workspace_id: str,
        relative_path: str,
        *,
        must_exist: bool = True,
        must_be_file: bool = False,
        must_be_dir: bool = False,
        allow_root: bool = False,
    ) -> Path:
        workspace = self.get(workspace_id)
        return resolve_within(
            workspace.root,
            relative_path,
            must_exist=must_exist,
            must_be_file=must_be_file,
            must_be_dir=must_be_dir,
            follow_symlinks=self.config.security.follow_symlinks,
            max_file_size_bytes=self.config.security.max_file_size_bytes,
            allow_root=allow_root,
        )
