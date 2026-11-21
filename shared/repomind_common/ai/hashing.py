"""Offline lexical embedder (feature hashing). Real, deterministic, dependency-free.

It is *not* a semantic model: it matches on shared identifier words (camelCase / snake_case aware,
lightly stemmed), which works well for code search and lets RepoMind run with no API key. Use the
OpenAI or a local embedding model for true semantic similarity.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

from repomind_common.ai.base import EmbeddingProvider
from repomind_common.textsearch import STOP, split_identifier

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SUFFIXES = ("ication", "icators", "icator", "icated", "icates", "icate", "ations", "ation", "itions", "ition",
             "ments", "ment", "ings", "ing", "ions", "ion", "ers", "er", "ors", "or", "ies", "ed", "es", "ly", "s")


def stem(word: str) -> str:
    for suf in _SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            return word[: -len(suf)]
    return word


def _bucket(feature: str, dim: int) -> tuple[int, float]:
    h = hashlib.blake2b(feature.encode(), digest_size=8).digest()
    n = int.from_bytes(h, "big")
    return n % dim, 1.0 if (n >> 63) & 1 else -1.0


def features(text: str) -> Counter:
    feats: Counter = Counter()
    prev: str | None = None
    for m in _WORD.finditer(text[:20000]):
        word = m.group(0)
        parts = [p for p in split_identifier(word) if len(p) > 1 and p not in STOP]
        whole = word.lower().strip("_")
        if len(whole) > 2 and whole not in STOP and len(parts) > 1:
            feats[f"w:{whole}"] += 1.0  # the full identifier, e.g. authenticateuser
        for p in parts:
            s = stem(p)
            feats[f"s:{s}"] += 1.0
            if len(s) >= 5:
                feats[f"p:{s[:4]}"] += 0.5  # prefix feature: "auth" ~ "authenticate"
            if prev:
                feats[f"b:{prev}_{s}"] += 0.5
            prev = s
    return feats


class HashingEmbedder(EmbeddingProvider):
    name = "hash"

    def __init__(self, dim: int = 384):
        self.dim = dim
        self.model = f"hash-v1-{dim}"
        self.max_batch_size = 256

    def vectorize(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feat, tf in features(text).items():
            idx, sign = _bucket(feat, self.dim)
            vec[idx] += sign * (1.0 + math.log(tf)) if tf >= 1 else sign * tf
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm else vec

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.vectorize(t) for t in texts]
