"""Read-only observation of the active index and persisted withdrawal state."""

from __future__ import annotations

import hashlib
import json
import stat
from typing import Any

from ...core.errors import WorkbenchError
from .catalog import Catalog
from .store import DataRoot


def capture_active_state(data: DataRoot) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    path = data.active_path
    try:
        before = path.stat()
    except FileNotFoundError:
        try:
            path.stat()
        except FileNotFoundError:
            return None, {
                "status": "missing",
                "generation_id": None,
                "index_revision": None,
                "db_relative_path_sha256": None,
                "db_available": False,
                "counts_sha256": None,
            }
        except OSError:
            pass
        return None, {"status": "unavailable"}
    except OSError:
        return None, {"status": "unavailable"}

    if not stat.S_ISREG(before.st_mode):
        return None, {"status": "unavailable"}
    try:
        active = data.read_active()
    except WorkbenchError:
        return None, {"status": "unavailable"}
    try:
        after = path.stat()
    except OSError:
        return None, {"status": "unavailable"}
    if not stat.S_ISREG(after.st_mode) or _same_file_state(before, after) is False or active is None:
        return None, {"status": "unavailable"}

    generation_id = active.get("generation_id")
    index_revision = active.get("index_revision")
    relative = active.get("db_relative_path")
    counts = active.get("counts")
    if (
        type(generation_id) is not str
        or not generation_id
        or type(index_revision) is not int
        or index_revision < 0
        or type(relative) is not str
        or not relative
        or type(counts) is not dict
    ):
        return None, {"status": "unavailable"}
    try:
        counts_bytes = json.dumps(
            counts, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("ascii")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError):
        return None, {"status": "unavailable"}
    try:
        database = data.resolve(relative, must_exist=True)
        db_available = database.is_file()
    except (OSError, WorkbenchError):
        db_available = False
    built_catalog_sha256 = active.get("catalog_fingerprint")
    if not is_sha256(built_catalog_sha256):
        built_catalog_sha256 = None
    return active, {
        "status": "active",
        "generation_id": generation_id,
        "index_revision": index_revision,
        "db_relative_path_sha256": hashlib.sha256(relative.encode("utf-8", errors="surrogatepass")).hexdigest(),
        "db_available": db_available,
        "built_catalog_sha256": built_catalog_sha256,
        "counts_sha256": hashlib.sha256(counts_bytes).hexdigest(),
    }

def capture_withdrawal_state(data: DataRoot, catalog: Catalog) -> dict[str, Any]:
    path = data.tombstones_path

    def unverified(status: str, reason: str) -> dict[str, Any]:
        return {
            "status": status,
            "algorithm": "effective-denied-document-ids-sha256-v1",
            "persisted_count": None,
            "effective_denied_count": None,
            "effective_denied_ids_sha256": None,
            "unavailable_reason": reason,
        }

    try:
        before = path.stat()
    except FileNotFoundError:
        try:
            path.stat()
        except FileNotFoundError:
            source_status = "missing"
            persisted: dict[str, str] = {}
        except OSError:
            return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
        else:
            return unverified("changed", "withdrawal state changed during identity capture")
    except OSError:
        return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
    else:
        if not stat.S_ISREG(before.st_mode):
            return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
        try:
            persisted = data.read_tombstones()
        except FileNotFoundError:
            return unverified("changed", "withdrawal state changed during identity capture")
        except (OSError, WorkbenchError):
            return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
        try:
            after = path.stat()
        except FileNotFoundError:
            return unverified("changed", "withdrawal state changed during identity capture")
        except OSError:
            return unverified("invalid_or_unreadable", "withdrawal state is invalid or unreadable")
        if not stat.S_ISREG(after.st_mode) or _same_file_state(before, after) is False:
            return unverified("changed", "withdrawal state changed during identity capture")
        source_status = "present"

    identity: dict[str, Any] = {
        "status": source_status,
        "algorithm": "effective-denied-document-ids-sha256-v1",
        "persisted_count": None,
        "effective_denied_count": None,
        "effective_denied_ids_sha256": None,
    }
    denied_ids = set(persisted)
    denied_ids.update(
        document_id for document_id, entry in catalog.documents.items() if entry.withdrawn
    )
    normalized = json.dumps(sorted(denied_ids), ensure_ascii=True, separators=(",", ":")).encode("ascii")
    identity.update(
        {
            "persisted_count": len(persisted),
            "effective_denied_count": len(denied_ids),
            "effective_denied_ids_sha256": hashlib.sha256(normalized).hexdigest(),
        }
    )
    return identity

def _same_file_state(before, after) -> bool:
    return (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) == (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )


def is_sha256(value: object) -> bool:
    return (
        type(value) is str
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )
