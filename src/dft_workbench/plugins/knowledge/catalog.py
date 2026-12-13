"""Reviewed source catalog and vocabulary loading.

The catalog is repository content and is the only place that declares what may be
fetched. A model cannot add a URL, a document or a collection at query time.
"""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ...core.errors import ErrorCode, WorkbenchError
from .text import STRATEGY_VERSION, Vocabulary, empty_vocabulary, load_vocabulary

TOPICS: tuple[str, ...] = ("relaxation", "scf", "convergence", "dos", "bands", "troubleshooting")
SOURCE_TYPES: tuple[str, ...] = (
    "official_manual",
    "official_tutorial",
    "official_forum",
    "software_docs",
    "method_paper",
    "local_training",
    "local_script",
    "verified_case",
    "knowledge_card",
)
VERSION_STATUSES: tuple[str, ...] = ("verified", "declared", "unknown")
INGEST_MODES: tuple[str, ...] = ("fetch", "link_only")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
_COLLECTION_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Collection:
    collection_id: str
    title: str
    description: str = ""
    access: str = "local"


@dataclass(frozen=True)
class Source:
    source_id: str
    title: str
    kind: str
    publisher: str = ""
    url: str = ""
    language: str = "en"
    access: str = "public"
    license: str = ""
    redistribution: str = "link_only"
    collection_id: str = ""


@dataclass(frozen=True)
class DocumentEntry:
    document_id: str
    source_id: str
    title: str
    collection_id: str
    kind: str
    topics: tuple[str, ...] = ()
    parameters: tuple[str, ...] = ()
    url: str = ""
    local_path: str = ""
    workspace_id: str = ""
    language: str = "en"
    access: str = "public"
    redistribution: str = "link_only"
    version_status: str = "unknown"
    versions: tuple[str, ...] = ()
    version_evidence: str = ""
    reviewed_at: str = ""
    withdrawn: bool = False
    withdrawn_reason: str = ""
    superseded_by: str = ""
    ingest: str = "fetch"
    notes: str = ""


@dataclass
class Catalog:
    path: Path
    catalog_version: str = ""
    fingerprint: str = ""
    collections: dict[str, Collection] = field(default_factory=dict)
    sources: dict[str, Source] = field(default_factory=dict)
    documents: dict[str, DocumentEntry] = field(default_factory=dict)

    def collection_ids(self) -> list[str]:
        return sorted(self.collections)

    def documents_for(self, collection_id: str | None = None) -> list[DocumentEntry]:
        items = list(self.documents.values())
        if collection_id:
            items = [item for item in items if item.collection_id == collection_id]
        return sorted(items, key=lambda item: item.document_id)

    def require_collection(self, collection_id: str | None) -> str | None:
        if collection_id is None:
            return None
        if collection_id not in self.collections:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_QUERY_INVALID,
                "The requested collection is not declared in the local catalog.",
            )
        return collection_id


def _fail(reason: str) -> WorkbenchError:
    return WorkbenchError(ErrorCode.KNOWLEDGE_CATALOG_INVALID, f"The knowledge catalog is invalid: {reason}")


def _string(value: object, name: str, *, required: bool = True, default: str = "") -> str:
    if value is None or value == "":
        if required:
            raise _fail(f"missing '{name}'")
        return default
    if not isinstance(value, str):
        raise _fail(f"'{name}' must be a string")
    return value.strip()


def _string_list(value: object, name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise _fail(f"'{name}' must be a list of strings")
    return tuple(item.strip() for item in value if item.strip())


_CATALOG_CACHE_MAX = 16
_CATALOG_CACHE: dict[tuple[str, str], Catalog] = {}
_VOCABULARY_CACHE: dict[tuple[str, str], Vocabulary] = {}


def load_catalog(path: Path) -> Catalog:
    try:
        snapshot = path.read_bytes()
    except OSError:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_CATALOG_INVALID, "The knowledge catalog is unreadable.") from None
    fingerprint = hashlib.sha256(snapshot).hexdigest()
    cache_key = (str(path), fingerprint)
    cached = _CATALOG_CACHE.get(cache_key)
    if cached is not None:
        return Catalog(
            path=cached.path,
            catalog_version=cached.catalog_version,
            fingerprint=cached.fingerprint,
            collections=dict(cached.collections),
            sources=dict(cached.sources),
            documents=dict(cached.documents),
        )
    try:
        payload = tomllib.loads(snapshot.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_CATALOG_INVALID, "The knowledge catalog is unreadable.") from None
    if payload.get("schema_version") != "1.0":
        raise _fail("unsupported schema_version")

    catalog = Catalog(path=path, catalog_version=_string(payload.get("catalog_version"), "catalog_version", required=False))

    collections = payload.get("collections", {})
    if not isinstance(collections, dict):
        raise _fail("'collections' must be a table")
    for collection_id, entry in collections.items():
        if _COLLECTION_RE.fullmatch(collection_id) is None or not isinstance(entry, dict):
            raise _fail(f"invalid collection '{collection_id}'")
        catalog.collections[collection_id] = Collection(
            collection_id=collection_id,
            title=_string(entry.get("title"), "title"),
            description=_string(entry.get("description"), "description", required=False),
            access=_string(entry.get("access"), "access", required=False, default="local"),
        )
    if not catalog.collections:
        raise _fail("at least one collection is required")

    sources = payload.get("sources", {})
    if not isinstance(sources, dict):
        raise _fail("'sources' must be a table")
    for source_id, entry in sources.items():
        if _ID_RE.fullmatch(source_id) is None or not isinstance(entry, dict):
            raise _fail(f"invalid source '{source_id}'")
        kind = _string(entry.get("kind"), "kind")
        if kind not in SOURCE_TYPES:
            raise _fail(f"source '{source_id}' has an unsupported kind")
        collection_id = _string(entry.get("collection"), "collection")
        if collection_id not in catalog.collections:
            raise _fail(f"source '{source_id}' refers to an unknown collection")
        catalog.sources[source_id] = Source(
            source_id=source_id,
            title=_string(entry.get("title"), "title"),
            kind=kind,
            publisher=_string(entry.get("publisher"), "publisher", required=False),
            url=_string(entry.get("url"), "url", required=False),
            language=_string(entry.get("language"), "language", required=False, default="en"),
            access=_string(entry.get("access"), "access", required=False, default="public"),
            license=_string(entry.get("license"), "license", required=False),
            redistribution=_string(
                entry.get("redistribution"), "redistribution", required=False, default="link_only"
            ),
            collection_id=collection_id,
        )

    documents = payload.get("documents", [])
    if not isinstance(documents, list):
        raise _fail("'documents' must be an array of tables")
    for entry in documents:
        if not isinstance(entry, dict):
            raise _fail("each document must be a table")
        document_id = _string(entry.get("id"), "id")
        if _ID_RE.fullmatch(document_id) is None:
            raise _fail(f"invalid document id '{document_id}'")
        if document_id in catalog.documents:
            raise _fail(f"duplicate document id '{document_id}'")
        source_id = _string(entry.get("source_id"), "source_id")
        source = catalog.sources.get(source_id)
        if source is None:
            raise _fail(f"document '{document_id}' refers to an unknown source")
        collection_id = _string(entry.get("collection"), "collection", required=False, default=source.collection_id)
        if collection_id not in catalog.collections:
            raise _fail(f"document '{document_id}' refers to an unknown collection")
        topics = _string_list(entry.get("topics"), "topics")
        unknown_topics = [topic for topic in topics if topic not in TOPICS]
        if unknown_topics:
            raise _fail(f"document '{document_id}' has unknown topics {unknown_topics}")
        kind = _string(entry.get("kind"), "kind", required=False, default=source.kind)
        if kind not in SOURCE_TYPES:
            raise _fail(f"document '{document_id}' has an unsupported kind")
        version_status = _string(
            entry.get("version_status"), "version_status", required=False, default="unknown"
        )
        if version_status not in VERSION_STATUSES:
            raise _fail(f"document '{document_id}' has an unsupported version_status")
        ingest = _string(entry.get("ingest"), "ingest", required=False, default="fetch")
        if ingest not in INGEST_MODES:
            raise _fail(f"document '{document_id}' has an unsupported ingest mode")
        url = _string(entry.get("url"), "url", required=False)
        local_path = _string(entry.get("local_path"), "local_path", required=False)
        if ingest == "fetch" and not url and not local_path:
            raise _fail(f"document '{document_id}' has nothing to fetch")
        if url and not url.startswith(("https://", "http://")):
            raise _fail(f"document '{document_id}' must use an http(s) URL")
        catalog.documents[document_id] = DocumentEntry(
            document_id=document_id,
            source_id=source_id,
            title=_string(entry.get("title"), "title"),
            collection_id=collection_id,
            kind=kind,
            topics=topics,
            parameters=_string_list(entry.get("parameters"), "parameters"),
            url=url,
            local_path=local_path,
            workspace_id=_string(entry.get("workspace_id"), "workspace_id", required=False),
            language=_string(entry.get("language"), "language", required=False, default=source.language),
            access=_string(entry.get("access"), "access", required=False, default=source.access),
            redistribution=_string(
                entry.get("redistribution"), "redistribution", required=False, default=source.redistribution
            ),
            version_status=version_status,
            versions=_string_list(entry.get("versions"), "versions"),
            version_evidence=_string(entry.get("version_evidence"), "version_evidence", required=False),
            reviewed_at=_string(entry.get("reviewed_at"), "reviewed_at", required=False),
            withdrawn=bool(entry.get("withdrawn", False)),
            withdrawn_reason=_string(entry.get("withdrawn_reason"), "withdrawn_reason", required=False),
            superseded_by=_string(entry.get("superseded_by"), "superseded_by", required=False),
            ingest=ingest,
            notes=_string(entry.get("notes"), "notes", required=False),
        )
    if not catalog.documents:
        raise _fail("at least one document is required")
    catalog.fingerprint = fingerprint
    if len(_CATALOG_CACHE) >= _CATALOG_CACHE_MAX:
        _CATALOG_CACHE.clear()
    _CATALOG_CACHE[cache_key] = Catalog(
        path=catalog.path,
        catalog_version=catalog.catalog_version,
        fingerprint=catalog.fingerprint,
        collections=dict(catalog.collections),
        sources=dict(catalog.sources),
        documents=dict(catalog.documents),
    )
    return catalog


def load_vocabulary_file(path: Path) -> Vocabulary:
    try:
        snapshot = path.read_bytes()
    except OSError:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_CATALOG_INVALID, "The knowledge vocabulary is unreadable.") from None
    digest = hashlib.sha256(snapshot).hexdigest()
    cache_key = (str(path), digest)
    cached = _VOCABULARY_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        payload = tomllib.loads(snapshot.decode("utf-8"))
    except (UnicodeError, tomllib.TOMLDecodeError):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_CATALOG_INVALID, "The knowledge vocabulary is unreadable.") from None
    if payload.get("schema_version") != "1.0":
        raise _fail("unsupported vocabulary schema_version")
    try:
        vocabulary = load_vocabulary(payload)
    except ValueError as exc:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_CATALOG_INVALID, f"The knowledge vocabulary is invalid: {exc}") from None
    if vocabulary.strategy_version != STRATEGY_VERSION:
        raise WorkbenchError(
            ErrorCode.KNOWLEDGE_CATALOG_INVALID,
            "The vocabulary strategy version does not match the implemented tokenizer.",
        )
    if len(_VOCABULARY_CACHE) >= _CATALOG_CACHE_MAX:
        _VOCABULARY_CACHE.clear()
    _VOCABULARY_CACHE[cache_key] = vocabulary
    return vocabulary


def empty_catalog() -> tuple[Catalog, Vocabulary]:
    return Catalog(path=Path(".")), empty_vocabulary()
