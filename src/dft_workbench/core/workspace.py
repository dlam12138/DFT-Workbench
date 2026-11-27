"""Explicit workspace registry. Agents address workspaces by ID, never by disk path."""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tomli_w

from .config import Config
from .errors import ErrorCode, WorkbenchError
from .models import WorkspaceInfo
from .security import canonical_path, is_within, resolve_within

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Workspace:
    workspace_id: str
    name: str
    root: Path
    created_at: str


class WorkspaceRegistry:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.path = config.home / "workspaces.toml"
        self._workspaces: dict[str, Workspace] = {}

    def load(self) -> None:
        self._workspaces.clear()
        if not self.path.is_file():
            return
        try:
            payload = tomllib.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, tomllib.TOMLDecodeError):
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

    def _ensure_loaded(self) -> None:
        if not self._workspaces and self.path.is_file():
            self.load()

    def _save(self) -> None:
        self.config.ensure_home()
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
        temporary = self.path.with_suffix(".tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(tomli_w.dumps(payload))
            temporary.replace(self.path)
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise WorkbenchError(ErrorCode.CONFIG_WRITE_FAILED, "Could not save the workspace registry.") from None

    def add(self, *, name: str, path: str | Path, workspace_id: str | None = None) -> WorkspaceInfo:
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
        if _ID_RE.fullmatch(candidate_id) is None:
            raise WorkbenchError(ErrorCode.WORKSPACE_INVALID, "Workspace ID must match [a-z0-9][a-z0-9_-]{0,63}.")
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
        self.load()
        if workspace_id not in self._workspaces:
            raise WorkbenchError(ErrorCode.WORKSPACE_NOT_FOUND, "Workspace ID is not registered.")
        del self._workspaces[workspace_id]
        self._save()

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
