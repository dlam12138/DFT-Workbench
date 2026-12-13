"""Bounded primitives shared by the native VASP electronic readers."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Iterator, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from ....core.errors import ErrorCode, WorkbenchError

MAX_LINE_BYTES = 16 * 1024
MAX_LINES = 2_000_000
MAX_IONS = 4096
MAX_NEDOS = 200_000
MAX_KPOINTS = 50_000
MAX_BANDS = 8192
MAX_RECORDS = 2_000_000
MAX_VALUES_PER_CALL = 32_000_000
MAX_INPUT_BYTES_PER_CALL = 512 * 1024 * 1024
MAX_NUMBER_BYTES = 64
MAX_CACHE_BYTES = 32 * 1024 * 1024
_INTEGER = re.compile(r"^[+]?[0-9]+$", re.ASCII)
_NUMBER_TOKEN = re.compile(r"[-+]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?|nan|inf(?:inity)?)\Z", re.IGNORECASE | re.ASCII)
_OUTCAR_ASSIGNMENT = re.compile(r"([A-Za-z][A-Za-z0-9_]*)[ \t]*=[ \t]*", re.ASCII)
_OUTCAR_FIELD_TOKEN = re.compile(r"[^ \t;]+")
_MAX_OUTCAR_ARRAY_VALUES = 128


def invalid(reason: str, message: str = "VASP electronic input is invalid.") -> WorkbenchError:
    return WorkbenchError(ErrorCode.CALCULATION_INVALID, message, details={"reason": reason})


def iter_outcar_parameter_fields(
    text: str,
    names: Set[str],
    *,
    array_names: Set[str] = frozenset(),
) -> Iterator[tuple[str, str | list[str]]]:
    """Read adjacent OUTCAR assignments without scanning into prose."""
    position = len(text) - len(text.lstrip(" \t"))

    def assignment_at(offset: int) -> re.Match[str] | None:
        return _OUTCAR_ASSIGNMENT.match(text, offset)

    def next_assignment(offset: int) -> int | None:
        while offset < len(text) and text[offset] in " \t":
            offset += 1
        if offset < len(text) and text[offset] == ";":
            offset += 1
            while offset < len(text) and text[offset] in " \t":
                offset += 1
        return offset if assignment_at(offset) is not None else None

    def skip_numeric_sequence(offset: int) -> int | None:
        while True:
            following = next_assignment(offset)
            if following is not None:
                return following
            cursor = offset
            while cursor < len(text) and text[cursor] in " \t":
                cursor += 1
            if cursor >= len(text) or text[cursor] == ";":
                return None
            token_match = _OUTCAR_FIELD_TOKEN.match(text, cursor)
            if token_match is None:
                return None
            token = token_match.group().rstrip(",")
            if not numeric_status(token)[0]:
                return None
            offset = token_match.end()

    def numeric_status(token: str) -> tuple[bool, bool]:
        token = token.rstrip(",")
        if _NUMBER_TOKEN.fullmatch(token) is None:
            magnitude = token[1:] if token.startswith(("+", "-")) else token
            numeric_prefix = bool(magnitude) and (
                magnitude[0] in "0123456789"
                or len(magnitude) > 1 and magnitude[0] == "." and magnitude[1] in "0123456789"
            )
            star_overflow = bool(token) and all(character == "*" for character in token)
            return numeric_prefix or star_overflow, False
        if len(token) > MAX_NUMBER_BYTES:
            return True, False
        try:
            finite = math.isfinite(float(token))
        except (OverflowError, ValueError):
            finite = False
        return True, finite

    while (match := assignment_at(position)) is not None:
        name = match.group(1).upper()
        token_match = _OUTCAR_FIELD_TOKEN.match(text, match.end())
        if token_match is None:
            return
        first = token_match.group().rstrip(",")
        if not first:
            return
        position = token_match.end()

        if name in array_names and name in names:
            raw_tokens = [first]
            valid_tokens: list[str] = []
            invalid_array = False
            overflow = False
            lexical_number, valid_number = numeric_status(first)
            if lexical_number and valid_number:
                valid_tokens.append(first)
            else:
                invalid_array = True

            while True:
                following = next_assignment(position)
                if following is not None:
                    position = following
                    break
                cursor = position
                while cursor < len(text) and text[cursor] in " \t":
                    cursor += 1
                if cursor >= len(text) or text[cursor] == ";":
                    position = cursor
                    break
                token_match = _OUTCAR_FIELD_TOKEN.match(text, cursor)
                if token_match is None:
                    position = cursor
                    break
                token = token_match.group().rstrip(",")
                lexical_number, valid_number = numeric_status(token)
                if not lexical_number:
                    position = token_match.end()
                    break
                if len(raw_tokens) <= _MAX_OUTCAR_ARRAY_VALUES:
                    raw_tokens.append(token)
                if not valid_number:
                    invalid_array = True
                elif len(valid_tokens) < _MAX_OUTCAR_ARRAY_VALUES:
                    valid_tokens.append(token)
                else:
                    overflow = True
                position = token_match.end()

            if invalid_array or overflow:
                yield name, " ".join(raw_tokens)
            else:
                yield name, valid_tokens
            if assignment_at(position) is not None:
                continue
            return

        if name in names:
            yield name, first
            following = next_assignment(position)
        elif numeric_status(first)[0]:
            following = skip_numeric_sequence(position)
        else:
            following = next_assignment(position)
        if following is None:
            return
        position = following


def finite_number(token: str) -> float:
    if len(token) > MAX_NUMBER_BYTES and len(token.encode("ascii", errors="ignore")) > MAX_NUMBER_BYTES:
        raise invalid("record_limit")
    try:
        value = float(token)
    except (TypeError, ValueError, OverflowError):
        raise invalid("shape_mismatch") from None
    if not math.isfinite(value):
        raise invalid("non_finite")
    return value


def positive_integer(token: str, maximum: int | None = None) -> int:
    if len(token) > MAX_NUMBER_BYTES or _INTEGER.fullmatch(token) is None:
        raise invalid("shape_mismatch")
    value = int(token)
    if value < 1 or (maximum is not None and value > maximum):
        raise invalid("record_limit")
    return value


def count_numeric_tokens(text: str) -> int:
    count = 0
    for token in text.split():
        if _NUMBER_TOKEN.fullmatch(token):
            finite_number(token)
            count += 1
    return count


def _stat_key(path: Path) -> tuple[int, int, int, int]:
    try:
        stat = path.stat()
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not stat an electronic-structure input.") from None
    return (stat.st_size, stat.st_mtime_ns, getattr(stat, "st_ino", 0), getattr(stat, "st_dev", 0))


@dataclass
class CallBudget:
    """Unique source-byte and numeric-value budget for one VASP owner call."""

    max_file_bytes: int
    input_bytes: int = 0
    numeric_values: int = 0
    sources: dict[str, int] = field(default_factory=dict)

    def register(self, key: str, path: Path) -> tuple[int, int, int, int]:
        signature = _stat_key(path)
        size = signature[0]
        if size > self.max_file_bytes:
            raise WorkbenchError(ErrorCode.FILE_TOO_LARGE, "Requested file exceeds the configured size limit.")
        if key not in self.sources:
            if self.input_bytes + size > MAX_INPUT_BYTES_PER_CALL:
                raise invalid("record_limit", "Electronic inputs exceed the per-call byte budget.")
            self.sources[key] = size
            self.input_bytes += size
        elif self.sources[key] != size:
            raise invalid("source_changed", "An electronic input changed during this call.")
        return signature

    def add_values(self, count: int) -> None:
        if count < 0 or self.numeric_values + count > MAX_VALUES_PER_CALL:
            raise invalid("record_limit", "Electronic inputs exceed the per-call numeric-value budget.")
        self.numeric_values += count


class BoundedLineReader:
    """Binary line reader that hashes exactly the bytes the parser consumes."""

    def __init__(
        self, path: Path, budget: CallBudget, key: str, *, count_cr_lines: bool = False
    ) -> None:
        self.path = path
        self.budget = budget
        self.key = key
        self.count_cr_lines = count_cr_lines
        self.before = budget.register(key, path)
        self.handle: BinaryIO | None = None
        self.digest = hashlib.sha256()
        self.line_count = 0
        self.byte_count = 0
        self.numeric_count = 0

    def __enter__(self) -> BoundedLineReader:
        try:
            self.handle = self.path.open("rb")
        except OSError:
            raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read an electronic-structure input.") from None
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self.handle is not None:
            try:
                after = os.fstat(self.handle.fileno())
                self.handle.close()
            except OSError:
                raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not finish reading an electronic input.") from None
            current = _stat_key(self.path)
            before_sig = self.before
            opened_sig = (
                after.st_size,
                after.st_mtime_ns,
                getattr(after, "st_ino", 0),
                getattr(after, "st_dev", 0),
            )
            if current != before_sig or opened_sig != before_sig:
                raise invalid("source_changed", "An electronic input changed while it was being read.")
        self.budget.add_values(self.numeric_count)

    def readline(self) -> tuple[int, bytes, str] | None:
        assert self.handle is not None
        offset = self.byte_count
        raw = self.handle.readline(MAX_LINE_BYTES + 1)
        if not raw:
            return None
        if self.count_cr_lines:
            self.line_count += 1 + raw.count(b"\r") - int(raw.endswith((b"\r", b"\r\n")))
        else:
            self.line_count += 1
        self.byte_count += len(raw)
        if len(raw) > MAX_LINE_BYTES or self.line_count > MAX_LINES:
            raise invalid("record_limit", "Electronic input exceeds a line or line-count limit.")
        if self.byte_count > self.before[0] or self.byte_count > MAX_INPUT_BYTES_PER_CALL:
            raise invalid("source_changed", "An electronic input grew while it was being read.")
        self.digest.update(raw)
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise invalid("shape_mismatch", "Electronic input is not valid UTF-8 text.") from None
        if offset == 0:
            text = text.removeprefix("\ufeff")
        return offset, raw, text.rstrip("\r\n")

    def require_line(self) -> tuple[int, bytes, str]:
        row = self.readline()
        if row is None:
            raise invalid("shape_mismatch", "Electronic input ended before its declared records.")
        return row

    def count_numbers(self, count: int) -> None:
        self.numeric_count += count
        if self.numeric_count > MAX_VALUES_PER_CALL:
            raise invalid("record_limit")

    def finish(self) -> None:
        while (row := self.readline()) is not None:
            if row[2].strip():
                raise invalid("shape_mismatch", "Electronic input has trailing non-record data.")

    def source_identity(self, role: str, relative_path: str) -> dict[str, Any]:
        return {
            "relative_path": relative_path,
            "role": role,
            "size_bytes": self.byte_count,
            "sha256": self.digest.hexdigest(),
        }


def parse_numeric_line(text: str, *, minimum: int, maximum: int | None = None) -> list[float]:
    tokens = text.split()
    if len(tokens) < minimum or (maximum is not None and len(tokens) > maximum):
        raise invalid("shape_mismatch")
    return [finite_number(token) for token in tokens]


def verify_cached_file(path: Path, identity: dict[str, Any]) -> None:
    expected = identity.get("stat")
    if expected is None or _stat_key(path) != tuple(expected):
        raise invalid("source_changed", "An electronic input changed between pages.")


def verify_blocks(path: Path, blocks: list[dict[str, Any]] | tuple[dict[str, Any], ...]) -> list[bytes]:
    if not blocks:
        return []
    bounds: list[tuple[int, int, Any]] = []
    for block in blocks:
        start = block.get("start_offset")
        end = block.get("end_offset")
        if type(start) is not int or type(end) is not int or start < 0 or end < start:
            raise invalid("source_changed")
        bounds.append((start, end, block.get("sha256")))
    results: list[bytes] = []
    try:
        with path.open("rb") as handle:
            for start, end, expected_sha256 in bounds:
                digest = hashlib.sha256()
                chunks: list[bytes] = []
                handle.seek(start)
                remaining = end - start
                while remaining:
                    raw = handle.read(min(64 * 1024, remaining))
                    if not raw:
                        raise invalid("source_changed")
                    digest.update(raw)
                    chunks.append(raw)
                    remaining -= len(raw)
                if digest.hexdigest() != expected_sha256:
                    raise invalid("source_changed", "An electronic data block changed between pages.")
                results.append(b"".join(chunks))
    except OSError:
        raise WorkbenchError(ErrorCode.FILE_UNREADABLE, "Could not read an electronic data block.") from None
    return results


def verify_block(path: Path, block: dict[str, Any]) -> bytes:
    return verify_blocks(path, [block])[0]


def cache_size(value: Any) -> int:
    try:
        return len(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError, OverflowError):
        return MAX_CACHE_BYTES + 1


def ensure_cache_budget(value: Any) -> None:
    if cache_size(value) > MAX_CACHE_BYTES:
        raise invalid("record_limit", "Sparse electronic index exceeds its temporary budget.")


def file_stat_identity(path: Path) -> list[int]:
    return list(_stat_key(path))
