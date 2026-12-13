"""Bounded, cited retrieval over an immutable generation."""

from __future__ import annotations

import base64
import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ...core.errors import ErrorCode, WorkbenchError
from ...core.models import ResultEnvelope, Status
from .catalog import SOURCE_TYPES, TOPICS
from .store import DataRoot, GenerationInfo, open_read_only, read_meta
from .text import (
    ENGLISH_STOPWORDS,
    WORD_RE,
    match_expression,
    normalize_query,
    normalize_text,
    query_terms,
    quote_fts,
    sha256_text,
)

MAX_QUERY_CHARS = 512
MAX_QUERY_TERMS = 64
MAX_CANDIDATES = 400
DEFAULT_LIMIT = 5
MAX_PER_DOCUMENT = 2
SEARCH_CURSOR_VERSION = 4
SEARCH_RESPONSE_BYTES = 32 * 1024
READ_RESPONSE_BYTES = 64 * 1024
MAX_PAGE_CHARS = 16000
DEFAULT_READ_CHARS = 6000
SNIPPET_CHARS = 420


@dataclass(frozen=True)
class ActiveIndex:
    generation_id: str
    index_revision: int
    path: Any
    counts: dict
    published_at: str


def _encode_cursor(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, sort_keys=True).encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(value: str) -> dict:
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError, TypeError):
        raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The pagination cursor is invalid.") from None
    if not isinstance(payload, dict) or "g" not in payload or "q" not in payload or "o" not in payload:
        raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The pagination cursor is invalid.")
    return payload


def _version_matches(target: str, declared: str) -> bool:
    left = target.strip()
    right = declared.strip()
    if not left or not right:
        return False
    return left == right or left.startswith(right + ".") or right.startswith(left + ".")


def applicability(revision: sqlite3.Row, target_version: str | None) -> dict:
    versions = []
    try:
        raw = json.loads(revision["versions"] or "[]")
        if isinstance(raw, list):
            versions = [str(item) for item in raw]
    except (ValueError, TypeError):
        versions = []
    status = str(revision["version_status"] or "unknown")
    evidence = str(revision["version_evidence"] or "")
    if not target_version:
        return {
            "target_version": None,
            "status": status,
            "matched_versions": [],
            "declared_versions": versions,
            "evidence": evidence,
            "compatible": True,
        }
    if status in {"verified", "declared"} and versions:
        matched = [value for value in versions if _version_matches(target_version, value)]
        if matched:
            return {
                "target_version": target_version,
                "status": status,
                "matched_versions": matched,
                "declared_versions": versions,
                "evidence": evidence,
                "compatible": True,
            }
        return {
            "target_version": target_version,
            "status": "incompatible",
            "matched_versions": [],
            "declared_versions": versions,
            "evidence": evidence,
            "compatible": False,
        }
    return {
        "target_version": target_version,
        "status": "unknown",
        "matched_versions": [],
        "declared_versions": versions,
        "evidence": evidence,
        "compatible": True,
    }


def _rank_list(rows: list[sqlite3.Row], *, penalty: float = 0.0) -> list[tuple[sqlite3.Row, float]]:
    """Map one result list onto a comparable 0..1 rank key."""
    if not rows:
        return []
    span = max(1, len(rows) - 1)
    return [(row, penalty + 0.8 * (index / span)) for index, row in enumerate(rows)]


def _long_chinese_matches(
    rows: list[sqlite3.Row], terms: list[str], segments: tuple[str, ...]
) -> list[sqlite3.Row]:
    """Reject a lone incidental bigram in a long question. Keep reviewed concepts."""
    distinct = {term for term in terms if len(term) >= 2}
    if len(distinct) < 6:
        return rows
    reviewed = distinct.intersection(segments)
    anchored, other = [], []
    for row in rows:
        overlap = distinct.intersection(row["search_text"].split())
        if overlap & reviewed:
            anchored.append(row)
        elif len(overlap) >= 2:
            other.append(row)
    return anchored + other


_NEGATIONS = frozenset({"no", "not", "never", "without"})


def _expansion_expression(expansions: list[str], segments: tuple[str, ...]) -> str:
    """Require a complete alias inside MATCH, before the candidate limit."""
    alternatives = []
    remaining = MAX_QUERY_TERMS
    for alias in expansions:
        english, chinese = query_terms(alias, segments)
        terms = english + chinese
        if not terms or len(terms) > remaining:
            continue
        group = "(" + " AND ".join(quote_fts(term) for term in terms) + ")"
        if group not in alternatives:
            alternatives.append(group)
            remaining -= len(terms)
    return " OR ".join(alternatives)


def _question_anchors(query: str) -> tuple[str, ...] | None:
    """Leave keyword-only searches strict. The case of identifiers matters here."""
    words = [m.group().strip(".:+/-_") for m in WORD_RE.finditer(normalize_text(query))]
    if not any(word.casefold() in ENGLISH_STOPWORDS for word in words):
        return None
    return tuple(sorted({
        word.casefold() for word in words
        if len(word) >= 2 and word.casefold() not in ENGLISH_STOPWORDS
        and (word.isupper() or not word.isalpha() or word.casefold() in _NEGATIONS)
    }))


def _english_fallback(
    rows: list[sqlite3.Row], terms: list[str], anchors: tuple[str, ...]
) -> list[sqlite3.Row]:
    """Conservative fallback for prose. A dotted command also names its namespace."""
    # A document can introduce a plugin in one section and discuss its evidence
    # in another. Only admit namespaces actually observed in this revision's
    # bounded candidate set. Never substitute a neighboring document's evidence.
    namespaces: dict[str, set[str]] = {}
    if anchors:
        for row in rows:
            names = namespaces.setdefault(row["revision_id"], set())
            for token in row["search_text"].split():
                prefix, _, suffix = token.partition(".")
                if prefix in anchors and prefix not in _NEGATIONS and prefix.isalpha() and suffix.isidentifier():
                    names.add(prefix)
    supported = []
    requested = set(terms)
    for row in rows:
        overlap = requested.intersection(row["search_text"].split())
        if len(overlap) < 3 or 2 * len(overlap) <= len(requested):
            continue
        if all(term in overlap or term in namespaces.get(row["revision_id"], ()) for term in anchors):
            supported.append((len(overlap), row))
    # Preserve the database's deterministic BM25 order at equal coverage.
    return [row for _, row in sorted(supported, key=lambda pair: -pair[0])]


def _title_hits(title: str, ascii_terms: list[str]) -> int:
    lowered = (title or "").casefold()
    return sum(1 for term in ascii_terms if term and term in lowered)


def _extraction(row) -> dict:
    """Per-passage extraction metadata; old rows without it stay native."""
    if "extraction" not in row.keys():
        return {}
    try:
        payload = json.loads(row["extraction"] or "{}")
    except (ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _snippet(body: str, terms: list[str]) -> str:
    lowered = body.casefold()
    position = -1
    for term in sorted(terms, key=len, reverse=True):
        if len(term) < 2:
            continue
        found = lowered.find(term.casefold())
        if found >= 0:
            position = found
            break
    if position < 0:
        text = body[:SNIPPET_CHARS]
    else:
        start = max(0, position - SNIPPET_CHARS // 3)
        end = min(len(body), start + SNIPPET_CHARS)
        text = body[start:end]
    text = " ".join(text.split())
    if len(text) > SNIPPET_CHARS:
        text = text[:SNIPPET_CHARS].rstrip() + "…"
    return text


class SearchService:
    def __init__(self, *, data: DataRoot, catalog, vocabulary, options: dict[str, Any]) -> None:
        self.data = data
        self.catalog = catalog
        self.vocabulary = vocabulary
        self.options = options
        self._manifest_cache: dict[tuple[str, str, str], dict[str, Any]] = {}

    # -- index -----------------------------------------------------------
    def active_index(self) -> ActiveIndex:
        active = self.data.read_active()
        if not active:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE,
                "No knowledge index has been published; run the local maintenance rebuild first.",
            )
        relative = str(active.get("db_relative_path", ""))
        path = self.data.resolve(relative) if relative else None
        if path is None or not path.is_file():
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "The published knowledge index file is missing."
            )
        return ActiveIndex(
            generation_id=str(active.get("generation_id", "")),
            index_revision=int(active.get("index_revision", 0) or 0),
            path=path,
            counts=dict(active.get("counts") or {}),
            published_at=str(active.get("published_at", "")),
        )

    # -- search ----------------------------------------------------------
    def search(self, params: dict[str, Any]) -> ResultEnvelope:
        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "A non-empty query is required.")
        if len(query) > MAX_QUERY_CHARS:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The query is longer than the allowed 512 characters.")
        normalized = normalize_query(query)
        if not normalized:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The query has no searchable characters.")

        collection_id = params.get("collection_id")
        self.catalog.require_collection(collection_id)
        denied_documents = self._denied_document_reasons()
        topic = params.get("topic")
        if topic is not None and topic not in TOPICS:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The topic filter is not supported.")
        source_type = params.get("source_type")
        if source_type is not None and source_type not in SOURCE_TYPES:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The source-type filter is not supported.")
        source_documents = None if source_type is None else [
            entry.document_id for entry in self.catalog.documents_for(collection_id)
            if entry.kind == source_type
            and entry.ingest == "fetch" and entry.document_id not in denied_documents
        ]
        target_version = params.get("target_version")
        limit = int(params.get("limit", DEFAULT_LIMIT))
        if not 1 <= limit <= 20:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "limit must be between 1 and 20.")
        offset = 0
        cursor_value = params.get("cursor")
        index = self.active_index()
        filters = {
            "collection_id": collection_id,
            "topic": topic,
            "source_type": source_type,
            "target_version": target_version,
            "limit": limit,
        }
        anchors = _question_anchors(query) if normalized.isascii() else None
        query_hash = sha256_text(json.dumps({
            "q": normalized,
            "anchors": anchors,
            "f": filters,
            "catalog": self.catalog.fingerprint,
            "denied": sorted(denied_documents),
        }, sort_keys=True))[:16]
        if cursor_value:
            cursor = _decode_cursor(cursor_value)
            cursor_version = cursor.get("v")
            if (
                type(cursor_version) is not int
                or cursor_version != SEARCH_CURSOR_VERSION
                or cursor.get("g") != index.generation_id
                or cursor.get("q") != query_hash
            ):
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_QUERY_INVALID,
                    "The pagination cursor does not belong to the current index or search version; repeat the search.",
                )
            offset = cursor["o"]
            if type(offset) is not int or not 0 <= offset <= MAX_CANDIDATES:
                raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The pagination cursor offset is invalid.")

        ascii_terms, cjk_terms = query_terms(query, self.vocabulary.cjk_segments)
        if len(ascii_terms) + len(cjk_terms) > MAX_QUERY_TERMS:
            ascii_terms = ascii_terms[:MAX_QUERY_TERMS]
            remaining = MAX_QUERY_TERMS - len(ascii_terms)
            cjk_terms = cjk_terms[: max(0, remaining)]
        parameters = self.vocabulary.detect_parameters(query)
        if not ascii_terms and not cjk_terms:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "The query has no searchable terms.")

        connection = open_read_only(index.path)
        try:
            primary = self._run_match(
                connection,
                ascii_terms,
                cjk_terms,
                parameters,
                collection_id=collection_id,
                source_documents=source_documents,
            )
            if not ascii_terms and not parameters:
                primary = _long_chinese_matches(primary, cjk_terms, self.vocabulary.cjk_segments)
            warnings: list[str] = []
            match_mode = "all_terms"
            ranked: list[tuple[sqlite3.Row, float]] = _rank_list(primary)
            technical = any(
                len(term) >= 4 and any(char.isdigit() for char in term) for term in ascii_terms
            )
            if not primary and (parameters or technical):
                # A strict AND over every token is brittle for long natural
                # questions about a known tag ("ISYM symmetry usage switch").
                # Relax to OR only when a VASP tag anchors the query: otherwise a
                # no-answer question would match any single common word.
                relaxed = self._run_match(
                    connection,
                    ascii_terms,
                    cjk_terms,
                    parameters,
                    collection_id=collection_id,
                    source_documents=source_documents,
                    mode="or",
                )
                if relaxed:
                    primary = relaxed
                    ranked = _rank_list(relaxed)
                    match_mode = "relaxed_or"
                    warnings.append(
                        "No passage contained every term; results use a relaxed OR match and are ranked by BM25."
                    )
            # Every page must use the same ranked candidate set. Dropping
            # vocabulary expansions after page one skips or repeats hits.
            expansions = self.vocabulary.expansions(query)
            if expansions:
                secondary = self._run_match(
                    connection,
                    [],
                    [],
                    parameters,
                    collection_id=collection_id,
                    source_documents=source_documents,
                    aliases=expansions,
                )
                known = {row["chunk_id"] for row in primary}
                extra_rows = [row for row in secondary if row["chunk_id"] not in known]
                if extra_rows:
                    # Cross-language matches rank just below an equally good
                    # primary match instead of being appended as a last page.
                    ranked.extend(_rank_list(extra_rows, penalty=0.2))
                    match_mode = "expanded"
                    warnings.append(
                        "Results include passages matched through the reviewed bilingual vocabulary; "
                        "primary-term matches are ranked first at equal evidence."
                    )
            if (
                not ranked and not parameters and not cjk_terms and 4 <= len(ascii_terms) <= 12
                and anchors is not None and normalized.isascii() and not any(c.isdigit() for c in normalized)
            ):
                candidates = self._run_match(
                    connection, ascii_terms, [], [], collection_id=collection_id,
                    source_documents=source_documents, mode="or",
                )
                ranked = _rank_list(_english_fallback(candidates, ascii_terms, anchors))
                if ranked:
                    match_mode = "term_coverage"
                    warnings.append(
                        "No passage matched all terms. Partial matches cover at least three and a majority of terms. "
                        "A command prefix may be in another section of the same revision. "
                        "Check the cited text for missing conditions."
                    )
            ranked.sort(key=lambda item: (-int(item[0]["param_hits"]), -_title_hits(item[0]["title"], ascii_terms), item[1]))
            ranked = ranked[:MAX_CANDIDATES]
            rows = [row for row, _ in ranked]
            if not rows:
                match_mode = "none"
        finally:
            connection.close()

        filtered, filtered_out = self._filter_rows(
            rows,
            topic=topic,
            target_version=target_version,
            source_type=source_type,
            denied_documents=denied_documents,
        )
        if filtered_out.get("incompatible"):
            warnings.append(
                f"{filtered_out['incompatible']} passage(s) were hidden because their declared version is not "
                f"compatible with {target_version}."
            )
        if filtered_out.get("tombstoned"):
            warnings.append(f"{filtered_out['tombstoned']} withdrawn passage(s) were excluded from retrieval.")
        total_candidates = len(rows)
        page = filtered[offset : offset + limit]
        next_cursor = None
        if offset + len(page) < len(filtered):
            next_cursor = _encode_cursor(
                {"v": SEARCH_CURSOR_VERSION, "g": index.generation_id, "q": query_hash, "o": offset + len(page)}
            )

        hits: list[dict[str, Any]] = []
        budget = int(self.options.get("search_response_max_bytes", SEARCH_RESPONSE_BYTES))
        used = 0
        truncated = False
        unknown_versions = 0
        for row in page:
            hit = self._hit(row, query, ascii_terms + cjk_terms, target_version)
            encoded = len(json.dumps(hit, ensure_ascii=False).encode("utf-8"))
            if used + encoded > budget:
                truncated = True
                break
            used += encoded
            hits.append(hit)
            if hit["effective_version_status"] == "unknown":
                unknown_versions += 1
        if truncated and hits:
            next_cursor = _encode_cursor(
                {"v": SEARCH_CURSOR_VERSION, "g": index.generation_id, "q": query_hash, "o": offset + len(hits)}
            )

        if target_version and unknown_versions:
            warnings.append(
                f"Version applicability is unspecified for {unknown_versions} returned passage(s). "
                f"Check their sources for VASP {target_version}."
            )
        status = Status.PARTIAL if (target_version and unknown_versions) else Status.OK
        response = {
            "query_id": sha256_text(f"{normalized}\n{index.generation_id}\n{offset}")[:16],
            "generation_id": index.generation_id,
            "index_revision": index.index_revision,
            "normalized_query": normalized,
            "terms": {
                "ascii": ascii_terms,
                "cjk": cjk_terms,
                "parameters": parameters,
                "expansion_used": match_mode == "expanded",
                "expansion_terms": expansions[:20],
            },
            "match_mode": match_mode,
            "hits": hits,
            "returned": len(hits),
            "candidate_count": total_candidates,
            "filtered_count": len(filtered),
            "next_cursor": next_cursor,
            "truncated": truncated,
            "response_bytes": used,
            "warnings": warnings,
        }
        return ResultEnvelope(
            schema_version="1.0",
            command="knowledge.search",
            status=status,
            data=response,
            warnings=warnings,
        )

    @staticmethod
    def _row_dict(row: sqlite3.Row | _RowView) -> dict[str, Any]:
        if isinstance(row, _RowView):
            return dict(row._payload)
        return dict(row)

    def _revision_metadata(self, row: sqlite3.Row | _RowView) -> _RowView:
        """Recover the immutable citation independently of mutable catalog fields.

        Older generations may already contain catalog overlays. The normalized
        manifest is the original observation; changing a catalog address or its
        applicability declaration must not rewrite the source of an old chunk.
        This is read only for returned hits, not for every search candidate.
        """
        document_id = str(row["document_id"])
        revision_id = str(row["revision_id"])
        content_sha256 = str(row["content_sha256"])
        cache_key = (document_id, revision_id, content_sha256)
        manifest = self._manifest_cache.get(cache_key)
        if manifest is None:
            relative = self.data.data_path("normalized", document_id, revision_id, "manifest.json")
            path = self.data.resolve(relative, must_exist=True)
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                raise WorkbenchError(
                    ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The cited revision manifest is unreadable."
                ) from None
            if (
                not isinstance(manifest, dict)
                or manifest.get("document_id") != document_id
                or manifest.get("revision_id") != revision_id
                or manifest.get("content_sha256") != content_sha256
            ):
                raise WorkbenchError(ErrorCode.KNOWLEDGE_SCHEMA_INVALID, "The cited revision manifest is inconsistent.")
            self._manifest_cache[cache_key] = manifest
        payload = self._row_dict(row)
        for key in ("source_id", "url", "local_path", "reviewed_at", "version_status", "version_evidence"):
            payload[key] = manifest.get(key, "")
        payload["versions"] = json.dumps(manifest.get("versions", []), ensure_ascii=False)
        payload["fetched_at"] = manifest.get("fetched_at", "")
        payload["source_type"] = manifest.get("kind", "")
        return _RowView(payload)

    def _denied_document_reasons(self) -> dict[str, str]:
        denied = self.data.read_tombstones()
        for document_id, entry in self.catalog.documents.items():
            if entry.withdrawn:
                denied.setdefault(document_id, entry.withdrawn_reason or "withdrawn by the current catalog")
        return denied

    @classmethod
    def _apply_catalog_metadata(
        cls,
        row: sqlite3.Row | _RowView,
        entry,
        *,
        versions_json: str | None = None,
        topics_json: str | None = None,
    ) -> _RowView:
        payload = cls._row_dict(row)
        payload.update(
            {
                "source_id": entry.source_id,
                "collection_id": entry.collection_id,
                "title": entry.title,
                "source_type": entry.kind,
                "url": entry.url or row["url"],
                "local_path": entry.local_path,
                "reviewed_at": entry.reviewed_at,
                "version_status": entry.version_status,
                "versions": (
                    versions_json
                    if versions_json is not None
                    else json.dumps(list(entry.versions), ensure_ascii=False)
                ),
                "version_evidence": entry.version_evidence,
                "topics": (
                    topics_json
                    if topics_json is not None
                    else json.dumps(list(entry.topics), ensure_ascii=False)
                ),
                "access": entry.access,
                "redistribution": entry.redistribution,
            }
        )
        return _RowView(payload)

    def _run_match(
        self,
        connection: sqlite3.Connection,
        ascii_terms: list[str],
        cjk_terms: list[str],
        parameters: list[str],
        *,
        collection_id: str | None,
        source_documents: list[str] | None,
        mode: str = "and",
        aliases: list[str] | None = None,
    ) -> list[sqlite3.Row]:
        expression = (
            _expansion_expression(aliases, self.vocabulary.cjk_segments)
            if aliases is not None else match_expression(ascii_terms, cjk_terms, mode=mode)
        )
        if not expression.strip():
            return []
        clauses = ["chunks_fts MATCH ?", "r.doc_status = 'active'", "r.is_current = 1"]
        # Bind order follows the SQL text: the parameter subquery is in the
        # SELECT list, the MATCH expression comes first in WHERE.
        values: list[Any] = []
        parameter_clause = "0"
        if parameters:
            placeholders = ",".join("?" for _ in parameters)
            parameter_clause = (
                f"(SELECT COUNT(*) FROM chunk_parameters p WHERE p.chunk_id = c.chunk_id AND p.name IN ({placeholders}))"
            )
            values.extend(parameters)
        values.append(expression)
        if collection_id:
            clauses.append("c.collection_id = ?")
            values.append(collection_id)
        if source_documents is not None:
            clauses.append("c.document_id IN (SELECT value FROM json_each(?))")
            values.append(json.dumps(source_documents))
        values.append(MAX_CANDIDATES)
        # Only coverage filters need the indexed token stream.
        include_tokens = (not ascii_terms and len(cjk_terms) >= 6) or (mode == "or" and not parameters)
        sql = f"""
            SELECT c.chunk_id, c.revision_id, c.document_id, c.collection_id, c.ordinal, c.heading,
                   c.section_path, c.body, c.char_start, c.char_end, c.page, c.extraction,
                   c.body_sha256, {"c.search_text," if include_tokens else ""}
                   r.title, r.url, r.local_path, r.fetched_at, r.reviewed_at, r.version_status,
                   r.versions, r.version_evidence, r.topics, r.source_type, r.doc_status,
                   r.tombstone_reason, r.content_sha256, r.parser_name,
                   d.access, d.redistribution, d.source_id,
                   bm25(chunks_fts) AS score,
                   {parameter_clause} AS param_hits
            FROM chunks_fts
            JOIN chunks c ON c.rowid = chunks_fts.rowid
            JOIN revisions r ON r.revision_id = c.revision_id
            JOIN documents d ON d.document_id = c.document_id
            WHERE {' AND '.join(clauses)}
            ORDER BY param_hits DESC, score ASC, c.document_id, c.ordinal
            LIMIT ?
        """
        try:
            return list(connection.execute(sql, values).fetchall())
        except sqlite3.OperationalError:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_INDEX_UNAVAILABLE, "The knowledge index could not run this query.") from None

    def _filter_rows(
        self,
        rows: list[sqlite3.Row],
        *,
        topic: str | None,
        target_version: str | None,
        source_type: str | None,
        denied_documents: dict[str, str],
    ) -> tuple[list[sqlite3.Row], dict[str, int]]:
        kept: list[sqlite3.Row] = []
        seen_bodies: set[str] = set()
        per_document: dict[str, int] = {}
        revision_compatible: dict[str, bool] = {}
        catalog_compatible: dict[str, bool] = {}
        encoded_catalog_meta: dict[str, tuple[str, str]] = {}
        filtered_out = {"incompatible": 0, "tombstoned": 0, "topic": 0, "duplicate": 0}
        for row in rows:
            doc_id = str(row["document_id"])
            entry = self.catalog.documents.get(doc_id)
            if (
                row["doc_status"] != "active"
                or doc_id in denied_documents
                or entry is None
                or entry.ingest != "fetch"
                or entry.collection_id != row["collection_id"]
            ):
                filtered_out["tombstoned"] += 1
                continue
            if source_type and entry.kind != source_type:
                continue
            if topic and topic not in entry.topics:
                filtered_out["topic"] += 1
                continue
            encoded_meta = encoded_catalog_meta.get(doc_id)
            if encoded_meta is None:
                encoded_meta = (
                    json.dumps(list(entry.versions), ensure_ascii=False),
                    json.dumps(list(entry.topics), ensure_ascii=False),
                )
                encoded_catalog_meta[doc_id] = encoded_meta
            row = self._apply_catalog_metadata(
                row,
                entry,
                versions_json=encoded_meta[0],
                topics_json=encoded_meta[1],
            )
            cat_ok = catalog_compatible.get(doc_id)
            if cat_ok is None:
                cat_ok = applicability(row, target_version)["compatible"]
                catalog_compatible[doc_id] = cat_ok
            if not cat_ok:
                filtered_out["incompatible"] += 1
                continue
            if target_version:
                # A current catalog declaration may restrict a revision, but
                # cannot expand an immutable source's explicit applicability.
                # Cache per revision so multiple candidate chunks share one
                # manifest read for this bounded query.
                revision_id = str(row["revision_id"])
                if revision_id not in revision_compatible:
                    revision_compatible[revision_id] = applicability(
                        self._revision_metadata(row), target_version
                    )["compatible"]
                if not revision_compatible[revision_id]:
                    filtered_out["incompatible"] += 1
                    continue
            body_key = _body_dedup_key(row)
            if body_key in seen_bodies:
                filtered_out["duplicate"] += 1
                continue
            if per_document.get(doc_id, 0) >= MAX_PER_DOCUMENT:
                continue
            per_document[doc_id] = per_document.get(doc_id, 0) + 1
            seen_bodies.add(body_key)
            kept.append(row)
        return kept, filtered_out

    def _hit(self, row: sqlite3.Row, query: str, terms: list[str], target_version: str | None) -> dict[str, Any]:
        revision = self._revision_metadata(row)
        applies = applicability(revision, target_version)
        catalog_applies = applicability(row, target_version)
        effective_version_status = None
        if target_version:
            statuses = {applies["status"], catalog_applies["status"]}
            effective_version_status = next(
                status for status in ("incompatible", "unknown", "declared", "verified") if status in statuses
            )
        try:
            topics = json.loads(row["topics"] or "[]")
        except (ValueError, TypeError):
            topics = []
        extraction = _extraction(row)
        warnings: list[str] = []
        if applies["status"] == "unknown":
            warnings.append("This source does not state a VASP version; applicability is unknown.")
        if target_version and catalog_applies["status"] == "unknown":
            warnings.append("The current catalog leaves applicability to the requested VASP version unknown.")
        if row["access"] != "public":
            warnings.append("Local private material; do not redistribute the text.")
        if extraction.get("method") in {"ocr", "native+ocr", "mixed"}:
            warnings.append(
                "This passage contains OCR text; formulas, subscripts, signs and numbers may be misread. "
                "Check the page image or the original PDF."
            )
        return {
            "chunk_id": row["chunk_id"],
            "title": row["title"],
            "source_id": revision["source_id"],
            "source_type": revision["source_type"],
            "collection_id": row["collection_id"],
            "document_id": row["document_id"],
            "revision_id": row["revision_id"],
            "ordinal": row["ordinal"],
            "heading": row["heading"],
            "section_path": row["section_path"],
            "snippet": _snippet(row["body"], terms + [word for word in query.split() if len(word) > 1]),
            "location": {
                "char_start": row["char_start"],
                "char_end": row["char_end"],
                "page": row["page"],
                "url": revision["url"],
                "local_path": revision["local_path"],
            },
            "applies_to": applies,
            "effective_version_status": effective_version_status,
            "catalog_metadata": {
                "source_id": row["source_id"],
                "source_type": row["source_type"],
                "reviewed_at": row["reviewed_at"],
                "applies_to": catalog_applies,
            },
            "topics": topics,
            "fetched_at": revision["fetched_at"],
            "reviewed_at": revision["reviewed_at"],
            "access": row["access"],
            "redistribution": row["redistribution"],
            "score": {"bm25": round(float(row["score"]), 6), "parameter_hits": int(row["param_hits"])},
            "extraction": extraction,
            "warnings": warnings,
        }

    # -- read ------------------------------------------------------------
    def read(self, params: dict[str, Any]) -> ResultEnvelope:
        chunk_id = params.get("chunk_id")
        collection_id = params.get("collection_id")
        if not isinstance(chunk_id, str) or not chunk_id.startswith("ck_") or len(chunk_id) != 27:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "A valid chunk_id is required.")
        if not isinstance(collection_id, str) or not collection_id:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "collection_id is required.")
        self.catalog.require_collection(collection_id)
        denied_documents = self._denied_document_reasons()
        offset = int(params.get("offset", 0))
        max_chars = int(params.get("max_chars", DEFAULT_READ_CHARS))
        if offset < 0 or max_chars < 100 or max_chars > MAX_PAGE_CHARS:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "offset/max_chars are outside the allowed range.")
        index = self.active_index()
        row = self._find_chunk(index, chunk_id, collection_id)
        if row is None:
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_REVISION_UNAVAILABLE,
                "This passage id is not present in the current index; it may have been withdrawn or replaced.",
                details={"chunk_id": chunk_id, "status": "unavailable"},
            )
        document_id = str(row["document_id"])
        entry = self.catalog.documents.get(document_id)
        if (
            document_id in denied_documents
            or entry is None
            or entry.ingest != "fetch"
            or entry.collection_id != collection_id
        ):
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_REVISION_UNAVAILABLE,
                "This document is withdrawn or is no longer available in the current catalog.",
                details={
                    "chunk_id": chunk_id,
                    "status": "tombstoned",
                    "reason": denied_documents.get(document_id, "not available in the current catalog")[:300],
                },
            )
        if row["doc_status"] != "active":
            raise WorkbenchError(
                ErrorCode.KNOWLEDGE_REVISION_UNAVAILABLE,
                "This revision was withdrawn and is not readable as current evidence.",
                details={
                    "chunk_id": chunk_id,
                    "status": "tombstoned",
                    "reason": row["tombstone_reason"][:300],
                },
            )
        if row["collection_id"] != collection_id:
            raise WorkbenchError(ErrorCode.KNOWLEDGE_QUERY_INVALID, "This passage belongs to a different collection.")
        revision = self._revision_metadata(row)
        row = self._apply_catalog_metadata(row, entry)
        body = row["body"]
        end = min(len(body), offset + max_chars)
        excerpt = body[offset:end]
        truncated = end < len(body)
        response = {
            "chunk_id": chunk_id,
            "generation_id": index.generation_id,
            "index_revision": index.index_revision,
            "title": row["title"],
            "source_id": revision["source_id"],
            "source_type": revision["source_type"],
            "collection_id": row["collection_id"],
            "document_id": row["document_id"],
            "revision_id": row["revision_id"],
            "heading": row["heading"],
            "section_path": row["section_path"],
            "text": excerpt,
            "offset": offset,
            "max_chars": max_chars,
            "returned_chars": len(excerpt),
            "total_chars": len(body),
            "truncated": truncated,
            "next_offset": end if truncated else None,
            "location": {
                "char_start": row["char_start"],
                "char_end": row["char_end"],
                "page": row["page"],
                "url": revision["url"],
                "local_path": revision["local_path"],
            },
            "applies_to": applicability(revision, None),
            "catalog_metadata": {
                "source_id": row["source_id"],
                "source_type": row["source_type"],
                "reviewed_at": row["reviewed_at"],
                "applies_to": applicability(row, None),
            },
            "citation": {
                "document_id": row["document_id"],
                "revision_id": row["revision_id"],
                "content_sha256": row["content_sha256"],
                "fetched_at": revision["fetched_at"],
                "reviewed_at": revision["reviewed_at"],
                "parser": row["parser_name"],
                "source_id": revision["source_id"],
                "source_type": revision["source_type"],
                "url": revision["url"],
                "local_path": revision["local_path"],
            },
            "access": row["access"],
            "redistribution": row["redistribution"],
            "extraction": _extraction(row),
            "from_generation": row["_generation"] if "_generation" in row.keys() else index.generation_id,
            "stale": bool(row["_stale"]) if "_stale" in row.keys() else False,
            "warnings": [],
        }
        if not int(row["is_current"] or 0):
            response["stale"] = True
            response["warnings"].append(
                "This passage belongs to a superseded revision; it is kept for historical reference only."
            )
        if "_stale" in row.keys() and bool(row["_stale"]):
            response["stale"] = True
            response["warnings"].append(
                "This passage comes from an older index generation; its text is the immutable historical revision."
            )
        if response["extraction"].get("method") in {"ocr", "native+ocr", "mixed"}:
            response["warnings"].append(
                "This passage contains OCR text; formulas, subscripts, signs and numbers may be misread. "
                "Check the page image or the original PDF."
            )
        status = Status.OK
        return ResultEnvelope(
            schema_version="1.0",
            command="knowledge.read",
            status=status,
            data=response,
            warnings=response["warnings"],
        )

    def _find_chunk(self, index: ActiveIndex, chunk_id: str, collection_id: str) -> sqlite3.Row | None:
        query = (
            "SELECT c.chunk_id, c.revision_id, c.document_id, c.collection_id, c.ordinal, c.heading, "
            "c.section_path, c.body, c.char_start, c.char_end, c.page, c.extraction, r.title, r.url, r.local_path, "
            "r.fetched_at, r.reviewed_at, r.version_status, r.versions, r.version_evidence, r.topics, "
            "r.source_type, r.doc_status, r.tombstone_reason, r.content_sha256, r.parser_name, r.is_current, "
            "d.access, d.redistribution, d.source_id FROM chunks c "
            "JOIN revisions r ON r.revision_id = c.revision_id "
            "JOIN documents d ON d.document_id = c.document_id WHERE c.chunk_id = ?"
        )
        connection = open_read_only(index.path)
        try:
            row = connection.execute(query, (chunk_id,)).fetchone()
        except sqlite3.DatabaseError:
            row = None
        finally:
            connection.close()
        if row is not None:
            return row
        for generation in self.data.list_generations()[:10]:
            if generation.generation_id == index.generation_id:
                continue
            try:
                older = open_read_only(generation.path)
            except WorkbenchError:
                continue
            try:
                candidate = older.execute(query, (chunk_id,)).fetchone()
            except sqlite3.DatabaseError:
                candidate = None
            finally:
                older.close()
            if candidate is not None and candidate["collection_id"] == collection_id:
                record = dict(candidate)
                record["_generation"] = generation.generation_id
                record["_stale"] = True
                return _RowView(record)
        return None


class _RowView:
    """Minimal sqlite3.Row-compatible wrapper for historical rows."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def __getitem__(self, key: str) -> Any:
        return self._payload[key]

    def keys(self) -> list[str]:
        return list(self._payload)

    def __contains__(self, key: str) -> bool:
        return key in self._payload


def _body_dedup_key(row: sqlite3.Row | _RowView) -> str:
    """Use a well-formed chunk SHA-256, falling back to the stored body."""
    if "body_sha256" in row.keys():
        digest = row["body_sha256"]
        if isinstance(digest, str) and len(digest) == 64 and all(
            character in "0123456789abcdefABCDEF" for character in digest
        ):
            return digest.lower()
    return sha256_text(str(row["body"]))


def knowledge_age_seconds(published_at: str) -> int | None:
    if not published_at:
        return None
    try:
        stamp = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return max(0, int((datetime.now(UTC) - stamp).total_seconds()))


def meta_for(path: Any) -> dict[str, str]:
    connection = open_read_only(path)
    try:
        return read_meta(connection)
    finally:
        connection.close()


def generation_list(data: DataRoot) -> list[GenerationInfo]:
    return data.list_generations()
