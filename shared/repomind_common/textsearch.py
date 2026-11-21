"""Identifier-aware tokenizer shared by indexing and querying (keyword / file-path retrieval).

``authenticateUser`` and ``auth_user`` must both be findable by the words "authenticate" or
"user", so identifiers are stored whole *and* split on camelCase / snake_case / digits.
"""

from __future__ import annotations

import re

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
STOP = frozenset({"the", "a", "an", "is", "are", "of", "to", "in", "on", "for", "and", "or", "how", "what", "where",
                  "does", "do", "this", "that", "it", "with", "from", "by", "be", "as", "at", "me", "my", "i", "you",
                  "can", "which", "when", "why", "who", "work", "works", "used", "use", "explain", "show", "tell",
                  "find", "about", "code", "project", "repository", "repo"})
MAX_TOKENS = 1500


def split_identifier(word: str) -> list[str]:
    parts: list[str] = []
    for piece in word.split("_"):
        parts += [p.lower() for p in _CAMEL.findall(piece) if p]
    return parts


def identifier_tokens(text: str, *, limit: int = MAX_TOKENS) -> list[str]:
    """Unique lowercase tokens in first-seen order: whole identifiers plus their sub-words."""
    seen: dict[str, None] = {}
    for m in _IDENT.finditer(text):
        word = m.group(0)
        low = word.lower().strip("_")
        if len(low) > 1:
            seen.setdefault(low, None)
        for p in split_identifier(word):
            if len(p) > 1:
                seen.setdefault(p, None)
        if len(seen) >= limit:
            break
    return list(seen)


def build_search_text(file_path: str, symbol: str | None, content: str) -> str:
    """Text indexed in the tsvector column: path words + symbol words + code identifiers."""
    head = " ".join(identifier_tokens(file_path.replace("/", " ").replace(".", " "), limit=60))
    sym = " ".join(identifier_tokens(symbol or "", limit=30))
    body = " ".join(identifier_tokens(content))
    return f"{head} {sym} {sym} {body}".strip()


def query_terms(question: str, *, limit: int = 12) -> list[str]:
    """Meaningful search terms from a natural-language question (stop words removed)."""
    terms: list[str] = []
    for tok in identifier_tokens(question, limit=60):
        if tok not in STOP and tok not in terms:
            terms.append(tok)
    return terms[:limit]
