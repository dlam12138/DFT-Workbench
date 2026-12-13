"""Stateless pages over bounded rows, with explicit source and selection identity."""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from .errors import ErrorCode, WorkbenchError
from .models import ResultEnvelope, Status

PAGE_BYTES = 192 * 1024
_PAGE_KEYS = {"offset", "limit", "expected_id"}
_RESPONSE_PAGE_KEYS = frozenset({"offset", "returned_rows", "next_offset", "rows"})
_SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}")
_PRIMITIVES = (str, int, float, bool, type(None))


def _encode(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def clone_jsonable(value: Any) -> Any:
    """Fast deep clone for plain JSON-compatible structures with fallback to deepcopy."""
    if type(value) in _PRIMITIVES:
        return value
    kind = type(value)
    if kind is dict:
        return {k: clone_jsonable(v) for k, v in value.items()}
    if kind is list:
        return [clone_jsonable(item) for item in value]
    if kind is tuple:
        return tuple(clone_jsonable(item) for item in value)
    return copy.deepcopy(value)


def pack_bounded_count(
    measure_bytes: Callable[[int], int],
    max_count: int,
    limit_bytes: int = PAGE_BYTES,
) -> int:
    """Find the largest prefix count ``<= max_count`` whose serialized payload fits in ``limit_bytes``."""
    if max_count <= 0:
        return 0
    if measure_bytes(max_count) <= limit_bytes:
        return max_count
    if max_count == 1 or measure_bytes(1) > limit_bytes:
        return 0
    low, high = 1, max_count - 1
    best = 1
    while low <= high:
        mid = (low + high) // 2
        if measure_bytes(mid) <= limit_bytes:
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    return best


def paged_result(
    command: str,
    params: dict[str, Any],
    metadata: dict[str, Any],
    rows: Sequence[dict[str, Any]],
    *,
    status: Status = Status.OK,
    warnings: list[str] | None = None,
) -> ResultEnvelope:
    """Bind a bounded, deterministic table to its sources, algorithm version and filters.

    Callers must bound the entire table before allocation and include the layout
    version and all source identities in metadata. Only page size may change on
    continuation. The digest identifies the selection, not a server-side cursor.
    """
    offset, limit = params["offset"], params["limit"]
    expected = params.get("expected_id")
    if offset and not expected:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Continuation pages require expected_id.")
    selection = {key: value for key, value in params.items() if key not in _PAGE_KEYS}
    total = len(rows)
    identity = hashlib.sha256(_encode([command, selection, metadata, total])).hexdigest()
    if expected is not None and expected != identity:
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "Page sources or selection changed. Restart at offset zero.",
            details={"reason": "dataset_changed"},
        )
    if offset > total:
        raise WorkbenchError(ErrorCode.ARGUMENT_INVALID, "Page offset is beyond the available rows.")

    max_count = min(limit, total - offset)
    clean_warnings = list(warnings) if warnings else []
    envelopes: dict[int, ResultEnvelope] = {}

    def build(count: int) -> ResultEnvelope:
        cached = envelopes.get(count)
        if cached is not None:
            return cached
        end = offset + count
        envelope = ResultEnvelope(
            command=command,
            status=status,
            warnings=clean_warnings,
            data={
                **metadata,
                "dataset_id": identity,
                "total_rows": total,
                "offset": offset,
                "returned_rows": count,
                "next_offset": end if end < total else None,
                "rows": list(rows[offset:end]),
            },
        )
        envelopes[count] = envelope
        return envelope

    if max_count == 0:
        empty_envelope = build(0)
        if len(_encode(empty_envelope.to_jsonable())) > PAGE_BYTES:
            raise WorkbenchError(
                ErrorCode.CALCULATION_INVALID,
                "Page metadata or a single record exceeds the response limit.",
                details={"reason": "record_limit"},
            )
        return ResultEnvelope(
            schema_version=empty_envelope.schema_version,
            command=empty_envelope.command,
            status=empty_envelope.status,
            data=clone_jsonable(empty_envelope.data),
            warnings=list(empty_envelope.warnings),
            errors=[],
        )

    best_count = pack_bounded_count(
        lambda count: len(_encode(build(count).to_jsonable())),
        max_count,
        PAGE_BYTES,
    )
    if best_count == 0:
        raise WorkbenchError(
            ErrorCode.CALCULATION_INVALID,
            "Page metadata or a single record exceeds the response limit.",
            details={"reason": "record_limit"},
        )
    chosen = build(best_count)
    # Nested consumers must not mutate another owner's cached metadata or tables.
    # Copy only the final bounded page, never the complete backing sequence.
    return ResultEnvelope(
        schema_version=chosen.schema_version,
        command=chosen.command,
        status=chosen.status,
        data=clone_jsonable(chosen.data),
        warnings=list(chosen.warnings),
        errors=[],
    )


@dataclass(frozen=True)
class PageChunk:
    data: dict[str, Any]
    rows: list[Any]
    warnings: list[str]
    status: Status
    offset: int
    total_rows: int
    dataset_id: str
    header: dict[str, Any]


def iter_pages(
    context: Any,
    command: str,
    base_params: dict[str, Any],
    *,
    limit: int = 256,
    allowed_statuses: frozenset[Status] | tuple[Status, ...] = (Status.OK,),
    allow_warnings: bool = True,
    max_rows: int | None = None,
    max_pages: int | None = None,
    require_non_empty: bool = False,
    check_header_stability: bool = True,
    header_keys: tuple[str, ...] | None = None,
    page_error: Callable[[str], WorkbenchError] | None = None,
    changed_error: Callable[[], WorkbenchError] | None = None,
    dependency_error: Callable[[], WorkbenchError] | None = None,
) -> Iterator[PageChunk]:
    """Stream validated pages from a public command via ``PluginContext.call``."""
    allowed = frozenset(allowed_statuses)
    unavailable_codes = {str(ErrorCode.COMMAND_UNKNOWN), str(ErrorCode.PLUGIN_DEPENDENCY_MISSING)}

    def make_page_error(reason: str = "shape_mismatch") -> WorkbenchError:
        if page_error is not None:
            return page_error(reason)
        return WorkbenchError(ErrorCode.CALCULATION_INVALID, "Upstream pages are incomplete or inconsistent.", details={"reason": reason})

    def make_changed_error() -> WorkbenchError:
        if changed_error is not None:
            return changed_error()
        return make_page_error("dataset_changed")

    offset = 0
    dataset_id: str | None = None
    first_header: dict[str, Any] | None = None
    total_rows: int | None = None
    pages = 0

    while True:
        if max_pages is not None and pages >= max_pages:
            raise make_page_error("record_limit")
        page_params = {**base_params, "offset": offset, "limit": limit}
        if dataset_id is not None:
            page_params["expected_id"] = dataset_id
        try:
            response = context.call(command, **page_params)
        except WorkbenchError as exc:
            if dependency_error is not None and exc.code in unavailable_codes:
                raise dependency_error() from None
            raise
        if isinstance(response, ResultEnvelope):
            if response.command != command:
                raise make_page_error("shape_mismatch")
            if response.status in {Status.INVALID, Status.ERROR}:
                err = response.errors[0] if response.errors else None
                if err is not None:
                    if dependency_error is not None and err.code in unavailable_codes:
                        raise dependency_error()
                    raise WorkbenchError(err.code, err.message, details=err.details)
                raise make_page_error("shape_mismatch")
            if response.status not in allowed or response.errors:
                raise make_page_error("shape_mismatch")
            if not allow_warnings and response.warnings:
                raise make_page_error("shape_mismatch")
            if type(response.data) is not dict:
                raise make_page_error("shape_mismatch")
            data = response.data
            status = response.status
            warnings = list(response.warnings)
        elif type(response) is dict:
            data = response
            status = Status.OK
            warnings = []
        else:
            raise make_page_error("shape_mismatch")

        rows = data.get("rows")
        total = data.get("total_rows")
        page_id = data.get("dataset_id")
        if (
            type(rows) is not list
            or type(total) is not int
            or total < 0
            or (require_non_empty and total == 0)
            or type(page_id) is not str
            or _SHA256_HEX_RE.fullmatch(page_id) is None
            or data.get("offset") != offset
            or type(data.get("returned_rows")) is not int
            or data["returned_rows"] != len(rows)
            or len(rows) > limit
            or (total > 0 and not rows)
            or (total == 0 and rows)
            or offset + len(rows) > total
            or "next_offset" not in data
            or data["next_offset"] != (offset + len(rows) if offset + len(rows) < total else None)
        ):
            raise make_page_error("shape_mismatch")
        if max_rows is not None and total > max_rows:
            raise make_page_error("record_limit")

        if header_keys is None:
            header = {k: v for k, v in data.items() if k not in _RESPONSE_PAGE_KEYS}
        else:
            header = {k: data.get(k) for k in header_keys}

        if dataset_id is None:
            dataset_id = page_id
            total_rows = total
            first_header = header
        else:
            if page_id != dataset_id or total != total_rows:
                raise make_changed_error()
            if check_header_stability and header != first_header:
                raise make_changed_error()

        yield PageChunk(
            data=data,
            rows=rows,
            warnings=warnings,
            status=status,
            offset=offset,
            total_rows=total,
            dataset_id=dataset_id,
            header=header,
        )
        pages += 1
        offset += len(rows)
        if offset >= total:
            return


def collect_pages(
    context: Any,
    command: str,
    base_params: dict[str, Any],
    **kwargs: Any,
) -> tuple[list[Any], PageChunk]:
    """Collect all rows and return ``(rows, first_page)`` using ``iter_pages``."""
    collected: list[Any] = []
    first: PageChunk | None = None
    for chunk in iter_pages(context, command, base_params, **kwargs):
        if first is None:
            first = chunk
        collected.extend(chunk.rows)
    assert first is not None
    return collected, first
