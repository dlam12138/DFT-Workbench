"""Normalization, hashing and the versioned bilingual term strategy.

The retrieval strategy is deliberately small and replaceable:

* text is normalized with NFKC and whitespace folding;
* ASCII identifiers and words become lowercase tokens;
* every CJK run is segmented with the reviewed vocabulary first (longest match)
  and character bigrams afterwards, which keeps the FTS5 tokenizer from
  treating a whole Chinese sentence as one token;
* the same function is used when writing the index and when parsing a query, so
  an index cannot silently be built with a different strategy than it is queried
  with. The strategy version is stored in every revision manifest.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field

STRATEGY_VERSION = "cjk-seg-v1"

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.:+\-/]*|[0-9]+(?:[.,][0-9]+)*")

ENGLISH_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "should",
        "that",
        "the",
        "this",
        "to",
        "what",
        "when",
        "which",
        "why",
        "with",
    }
)


def normalize_text(value: str) -> str:
    """Fold compatibility forms and whitespace without dropping signs or units."""
    if not isinstance(value, str):
        raise TypeError("text must be a string")
    text = unicodedata.normalize("NFKC", value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u2007", " ").replace("\u202f", " ")
    text = "".join(
        char for char in text if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.split("\n")]
    collapsed: list[str] = []
    for line in lines:
        if not line and collapsed and not collapsed[-1]:
            continue
        collapsed.append(line)
    return "\n".join(collapsed).strip()


def normalize_query(value: str) -> str:
    return normalize_text(value).casefold()


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _latin_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for match in WORD_RE.finditer(text):
        token = match.group(0).casefold().strip(".:+/-_")
        if not token:
            continue
        if len(token) == 1 and not token.isdigit():
            continue
        tokens.append(token)
    return tokens


_CJK_BUCKET_CACHE: dict[tuple[str, ...], dict[str, tuple[str, ...]]] = {}


def _cjk_buckets(vocabulary_terms: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    cached = _CJK_BUCKET_CACHE.get(vocabulary_terms)
    if cached is not None:
        return cached
    grouped: dict[str, list[str]] = {}
    for candidate in vocabulary_terms:
        if candidate:
            grouped.setdefault(candidate[0], []).append(candidate)
    buckets = {first: tuple(items) for first, items in grouped.items()}
    if len(_CJK_BUCKET_CACHE) >= 32:
        _CJK_BUCKET_CACHE.clear()
    _CJK_BUCKET_CACHE[vocabulary_terms] = buckets
    return buckets


def _cjk_tokens(run: str, vocabulary_terms: tuple[str, ...]) -> list[str]:
    tokens: list[str] = []
    buckets = _cjk_buckets(vocabulary_terms) if vocabulary_terms else {}
    index = 0
    length = len(run)
    while index < length:
        matched = ""
        for candidate in buckets.get(run[index], ()):
            if run.startswith(candidate, index):
                matched = candidate
                break
        if matched:
            tokens.append(matched)
            index += len(matched)
            continue
        if length - index >= 2:
            tokens.append(run[index : index + 2])
            index += 1
        else:
            tokens.append(run[index])
            index += 1
    return tokens


def tokenize(text: str, vocabulary_terms: tuple[str, ...] = ()) -> list[str]:
    """Tokenize text with the strategy identified by ``STRATEGY_VERSION``."""
    tokens: list[str] = []
    index = 0
    for match in CJK_RE.finditer(text):
        if match.start() > index:
            tokens.extend(_latin_tokens(text[index : match.start()]))
        tokens.extend(_cjk_tokens(match.group(0), vocabulary_terms))
        index = match.end()
    if index < len(text):
        tokens.extend(_latin_tokens(text[index:]))
    return tokens


def query_terms(text: str, vocabulary_terms: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """Return ``(ascii_terms, cjk_terms)`` for a normalized query."""
    ascii_terms: list[str] = []
    cjk_terms: list[str] = []
    for token in tokenize(normalize_query(text), vocabulary_terms):
        if CJK_RE.fullmatch(token):
            if token not in cjk_terms:
                cjk_terms.append(token)
        elif token not in ENGLISH_STOPWORDS and token not in ascii_terms:
            ascii_terms.append(token)
    return ascii_terms, cjk_terms


def quote_fts(term: str) -> str:
    cleaned = term.replace('"', " ").replace("*", " ").strip()
    return '"' + cleaned + '"'


def match_expression(ascii_terms: list[str], cjk_terms: list[str], *, mode: str = "and") -> str:
    """Build a bounded FTS5 MATCH expression.

    In the default ``and`` mode ASCII identifiers are ANDed (a query for
    ``ENCUT ISMEAR`` should require both), while CJK bigrams are ORed because a
    single Chinese phrase yields overlapping bigrams. ``or`` mode gathers candidates for
    explicit fallback rules. Vocabulary expansions use complete alias groups.
    """
    if mode == "or":
        terms = [*ascii_terms, *cjk_terms]
        if not terms:
            return ""
        return "(" + " OR ".join(quote_fts(term) for term in terms) + ")"
    groups: list[str] = []
    if ascii_terms:
        groups.append(" AND ".join(quote_fts(term) for term in ascii_terms))
    if cjk_terms:
        groups.append("(" + " OR ".join(quote_fts(term) for term in cjk_terms) + ")")
    return " AND ".join(groups)


@dataclass(frozen=True)
class VocabularyTerm:
    canonical: str
    en: tuple[str, ...] = ()
    zh: tuple[str, ...] = ()
    parameters: tuple[str, ...] = ()


@dataclass(frozen=True)
class VocabularyParameter:
    name: str
    topic: str = ""
    aliases: tuple[str, ...] = ()
    zh: tuple[str, ...] = ()
    summary: str = ""


@dataclass
class Vocabulary:
    strategy_version: str = STRATEGY_VERSION
    terms: tuple[VocabularyTerm, ...] = ()
    parameters: tuple[VocabularyParameter, ...] = ()
    cjk_segments: tuple[str, ...] = field(default_factory=tuple)

    def parameter_aliases(self) -> dict[str, str]:
        aliases: dict[str, str] = {}
        for parameter in self.parameters:
            for alias in (parameter.name, *parameter.aliases):
                aliases[alias.casefold()] = parameter.name
        return aliases

    def detect_parameters(self, text: str) -> list[str]:
        """Find parameter names mentioned by name, alias or reviewed Chinese term."""
        lowered = normalize_query(text)
        found: list[str] = []
        for parameter in self.parameters:
            names = (parameter.name, *parameter.aliases)
            hit = any(name.casefold() in lowered for name in names if name)
            hit = hit or any(term in lowered for term in parameter.zh)
            if hit and parameter.name not in found:
                found.append(parameter.name)
        return found

    def expansions(self, text: str) -> list[str]:
        """Cross-language and synonym expansions for a second retrieval pass."""
        lowered = normalize_query(text)
        extra: list[str] = []
        for term in self.terms:
            variants = (term.canonical, *term.en, *term.zh)
            if any(variant.casefold() in lowered for variant in variants if variant):
                for value in (term.canonical, *term.en, *term.zh):
                    if value and value.casefold() not in lowered and value not in extra:
                        extra.append(value)
        detected_parameters = set(self.detect_parameters(text)) if self.parameters else set()
        for parameter in self.parameters:
            if parameter.name in detected_parameters:
                for value in (parameter.name, *parameter.aliases):
                    if value and value not in extra:
                        extra.append(value)
                        if len(extra) >= 32:
                            return extra
        return extra[:32]


def load_vocabulary(payload: dict) -> Vocabulary:
    """Validate a vocabulary document; raises ``ValueError`` with a safe reason."""
    terms: list[VocabularyTerm] = []
    for item in payload.get("terms", []):
        canonical = item.get("canonical")
        if not isinstance(canonical, str) or not canonical.strip():
            raise ValueError("A vocabulary term needs a canonical value.")
        terms.append(
            VocabularyTerm(
                canonical=canonical.strip(),
                en=tuple(str(value) for value in item.get("en", [])),
                zh=tuple(str(value) for value in item.get("zh", [])),
                parameters=tuple(str(value) for value in item.get("parameters", [])),
            )
        )
    parameters: list[VocabularyParameter] = []
    for item in payload.get("parameters", []):
        name = item.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,31}", name):
            raise ValueError("A vocabulary parameter needs an upper-case VASP tag name.")
        parameters.append(
            VocabularyParameter(
                name=name,
                topic=str(item.get("topic", "")),
                aliases=tuple(str(value) for value in item.get("aliases", [])),
                zh=tuple(str(value) for value in item.get("zh", [])),
                summary=str(item.get("summary", "")),
            )
        )
    segments: set[str] = set()
    for term in terms:
        segments.update(value for value in term.zh if len(value) >= 2)
    for parameter in parameters:
        segments.update(value for value in parameter.zh if len(value) >= 2)
    ordered = tuple(sorted(segments, key=lambda value: (-len(value), value)))
    strategy = str(payload.get("strategy_version") or STRATEGY_VERSION)
    return Vocabulary(strategy_version=strategy, terms=tuple(terms), parameters=tuple(parameters), cjk_segments=ordered)


def empty_vocabulary() -> Vocabulary:
    return Vocabulary(strategy_version=STRATEGY_VERSION, terms=(), parameters=(), cjk_segments=())
