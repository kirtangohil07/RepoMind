"""Hybrid retrieval over indexed code chunks.

Three complementary channels, fused with reciprocal-rank fusion (RRF):
  * vector   - semantic similarity (pgvector cosine)
  * keyword  - Postgres full-text over identifier-split code, file path and symbol words
  * path/symbol - explicit file names / identifiers in the question (and files cited earlier in the chat)
Then: score adjustments, overlap de-duplication, per-file diversity cap and a context budget.
If the embedding provider is down the retriever degrades to keyword + path/symbol search.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from repomind_common.ai.base import EmbeddingProvider
from repomind_common.ai.prompts import classify_intent
from repomind_common.config import Settings, get_settings
from repomind_common.errors import EmbeddingError
from repomind_common.textsearch import STOP, query_terms, split_identifier

logger = logging.getLogger(__name__)

TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec|e2e)/|(^|/)test_[^/]+\.py$|_test\.(py|go|rs)$|\.(test|spec)\.[jt]sx?$")
_EXTS = "py|ts|tsx|js|jsx|mjs|cjs|go|rs|java|kt|rb|php|cs|c|cpp|h|hpp|swift|scala|md|json|ya?ml|toml|sql|sh|css|scss|html|vue|svelte|ini|cfg|env|txt|xml|gradle|tf"
_PATH_RE = re.compile(rf"(?<![\w/@-])((?:\.{{0,2}}/)?(?:[\w.@+-]+/)*[\w.@+-]+\.(?:{_EXTS}))(?![\w/])", re.I)
_BACKTICK = re.compile(r"`([^`\n]{2,80})`")
_IDENT = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\b")
_FOLLOWUP = re.compile(r"\b(it|its|that|this|those|these|they|them|there|then|same|above|previous|earlier|former|latter|"
                       r"the (token|function|file|class|method|route|endpoint|service|module))\b|^\s*(and|also|but|so|what about|how about|why)\b", re.I)
_EXT_ONLY = {"py", "ts", "js", "go", "rs", "md", "json", "yml", "yaml", "toml", "sql", "sh", "css", "html", "txt"}


@dataclass
class RetrievedChunk:
    id: str
    file_path: str
    start_line: int
    end_line: int
    content: str
    symbol: str | None = None
    symbol_kind: str | None = None
    language: str | None = None
    score: float = 0.0
    sources: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def trace(self) -> dict:
        return {"file": self.file_path, "start_line": self.start_line, "end_line": self.end_line,
                "symbol": self.symbol, "score": round(self.score, 4), "via": self.sources}


@dataclass
class QueryPlan:
    question: str
    text: str
    terms: list[str]
    paths: list[str]
    symbols: list[str]
    hint_paths: list[str]
    is_followup: bool
    intent: str
    wants_tests: bool


@dataclass
class RetrievalResult:
    chunks: list[RetrievedChunk]
    plan: QueryPlan
    timings_ms: dict[str, int]
    counts: dict[str, int]
    degraded: bool = False


# --------------------------------------------------------------------------- query planning

def extract_paths(question: str) -> list[str]:
    out: list[str] = []
    for m in _PATH_RE.finditer(question):
        p = m.group(1).lstrip("`'\"(").rstrip("`'\".,;:)(")
        while p.startswith("./"):
            p = p[2:]
        if p and p.lower() not in out and not (("/" not in p) and p.lower() in {f"x.{e}" for e in _EXT_ONLY}):
            out.append(p)
    return out[:6]


def extract_symbols(question: str, paths: list[str]) -> list[str]:
    """Identifiers that look like code symbols: `backticked`, camelCase, snake_case, a.b, name()."""
    found: list[str] = []

    def add(s: str) -> None:
        s = s.strip("`'\". ")
        low = s.lower()
        if len(s) > 2 and low not in STOP and low not in found and not any(low == p.lower() for p in paths):
            found.append(low)

    for m in _BACKTICK.finditer(question):
        tok = m.group(1).strip()
        if re.fullmatch(r"[A-Za-z_][\w.]*(?:\(\))?", tok):
            add(tok.replace("()", ""))
    for m in re.finditer(r"\b([A-Za-z_][\w.]*)\(\)", question):
        add(m.group(1))
    for m in _IDENT.finditer(question):
        tok = m.group(1)
        if any(tok in p for p in paths):
            continue
        if ("_" in tok.strip("_") or re.search(r"[a-z][A-Z]", tok) or "." in tok) and len(split_identifier(tok)) > 1:
            add(tok)
    return found[:8]


def plan_query(question: str, history: list[dict] | None = None, file_hint: str | None = None) -> QueryPlan:
    history = history or []
    terms = query_terms(question)
    paths = extract_paths(question)
    if file_hint and file_hint not in paths:
        paths.insert(0, file_hint)
    symbols = extract_symbols(question, paths)
    prev_q = next((m.get("content", "") for m in reversed(history) if m.get("role") == "user"), "")
    prev_a = next((m for m in reversed(history) if m.get("role") == "assistant"), None)
    is_followup = bool(history) and (len(terms) <= 3 or bool(_FOLLOWUP.search(question)))
    text = question
    hint_paths: list[str] = []
    if is_followup:
        if prev_q:
            text = f"{prev_q.strip()[:400]}\n{question}"
            for t in query_terms(prev_q, limit=6):
                if t not in terms:
                    terms.append(t)
        if prev_a:
            for c in (prev_a.get("citations") or [])[:5]:
                f = c.get("file") if isinstance(c, dict) else None
                if f and f not in hint_paths:
                    hint_paths.append(f)
    low = question.lower()
    return QueryPlan(question, text, terms[:16], paths, symbols, hint_paths, is_followup,
                     classify_intent(question, has_selection=bool(file_hint)),
                     wants_tests=bool(re.search(r"\b(test|tests|testing|spec|pytest|jest|coverage)\b", low)))


def build_tsquery(terms: list[str]) -> str | None:
    """OR-query for to_tsquery('simple', ...). Longer terms also match as prefixes (auth -> authenticate)."""
    parts = []
    for t in terms:
        t = re.sub(r"[^a-z0-9_]", "", t.lower())
        if len(t) < 2:
            continue
        parts.append(f"{t}:*" if len(t) >= 4 else t)
    return " | ".join(dict.fromkeys(parts)) or None


def vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6g}" for x in vec) + "]"


# --------------------------------------------------------------------------- ranking

def rrf_fuse(rankings: dict[str, list[str]], weights: dict[str, float], k: int = 60) -> tuple[dict[str, float], dict[str, list[str]]]:
    scores: dict[str, float] = {}
    via: dict[str, list[str]] = {}
    for channel, ids in rankings.items():
        w = weights.get(channel, 1.0)
        for rank, cid in enumerate(ids):
            scores[cid] = scores.get(cid, 0.0) + w / (k + rank + 1)
            via.setdefault(cid, []).append(channel)
    return scores, via


def adjust(chunk: RetrievedChunk, plan: QueryPlan) -> float:
    m = 1.0
    path = chunk.file_path
    if TEST_PATH.search(path) and not plan.wants_tests:
        m *= 0.75
    if path.lower().endswith((".md", ".rst", ".txt")):
        m *= 1.25 if plan.intent == "overview" else 0.85
    if chunk.symbol and chunk.symbol.lower() in plan.symbols:
        m *= 1.4
    if any(path == p or path.endswith("/" + p) for p in plan.paths):
        m *= 1.5
    if chunk.symbol_kind == "module" and plan.intent not in ("overview", "architecture"):
        m *= 0.9
    return m


def _overlap(a: RetrievedChunk, b: RetrievedChunk) -> float:
    if a.file_path != b.file_path:
        return 0.0
    inter = min(a.end_line, b.end_line) - max(a.start_line, b.start_line) + 1
    if inter <= 0:
        return 0.0
    return inter / max(1, min(a.end_line - a.start_line + 1, b.end_line - b.start_line + 1))


def dedupe_overlaps(chunks: list[RetrievedChunk], threshold: float = 0.5) -> list[RetrievedChunk]:
    kept: list[RetrievedChunk] = []
    for c in chunks:  # input is sorted best-first
        dup = next((k for k in kept if _overlap(k, c) > threshold), None)
        if dup:
            dup.sources = list(dict.fromkeys(dup.sources + c.sources))
        else:
            kept.append(c)
    return kept


def cap_per_file(chunks: list[RetrievedChunk], cap: int, plan: QueryPlan, explicit_cap: int = 8) -> list[RetrievedChunk]:
    counts: dict[str, int] = {}
    out = []
    for c in chunks:
        explicit = any(c.file_path == p or c.file_path.endswith("/" + p) for p in plan.paths)
        limit = explicit_cap if explicit else cap
        if counts.get(c.file_path, 0) < limit:
            counts[c.file_path] = counts.get(c.file_path, 0) + 1
            out.append(c)
    return out


def apply_budget(chunks: list[RetrievedChunk], max_chars: int) -> list[RetrievedChunk]:
    out, used = [], 0
    for c in chunks:
        if used + len(c.content) > max_chars and out:
            continue
        used += len(c.content)
        out.append(c)
    return out


# --------------------------------------------------------------------------- SQL

_COLS = ("CAST(id AS text) AS id, file_path, start_line, end_line, symbol, symbol_kind, language, content, metadata")

VECTOR_SQL = f"""SELECT {_COLS}, 1 - (embedding <=> CAST(:emb AS vector)) AS score
FROM code_chunks
WHERE repository_id = CAST(:rid AS uuid) AND embedding IS NOT NULL
ORDER BY embedding <=> CAST(:emb AS vector)
LIMIT :k"""

KEYWORD_SQL = f"""SELECT {_COLS}, ts_rank_cd(tsv, q) AS score
FROM code_chunks, to_tsquery('simple', :q) AS q
WHERE repository_id = CAST(:rid AS uuid) AND tsv @@ q
ORDER BY score DESC
LIMIT :k"""

PATH_SYMBOL_SQL = f"""SELECT {_COLS}, 0.0 AS score
FROM code_chunks
WHERE repository_id = CAST(:rid AS uuid)
  AND (file_path = ANY(:paths) OR file_path LIKE ANY(:path_likes)
       OR lower(symbol) = ANY(:symbols) OR lower(symbol) LIKE ANY(:symbol_likes))
ORDER BY file_path, chunk_index
LIMIT :k"""

HINT_SQL = f"""SELECT {_COLS}, 0.0 AS score
FROM code_chunks
WHERE repository_id = CAST(:rid AS uuid) AND file_path = ANY(:paths)
ORDER BY file_path, chunk_index
LIMIT :k"""


def _stmt(sql: str):
    try:
        from sqlalchemy import text
        return text(sql)
    except ImportError:  # unit tests run without SQLAlchemy
        return sql


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _to_chunk(row) -> RetrievedChunk:
    return RetrievedChunk(
        id=row["id"], file_path=row["file_path"], start_line=row["start_line"], end_line=row["end_line"],
        content=row["content"], symbol=row["symbol"], symbol_kind=row["symbol_kind"], language=row["language"],
        score=float(row["score"] or 0.0), metadata=row["metadata"] or {})


class HybridRetriever:
    def __init__(self, session_factory, embedder: EmbeddingProvider, settings: Settings | None = None):
        self.session_factory = session_factory
        self.embedder = embedder
        self.s = settings or get_settings()

    async def _fetch(self, session, sql: str, params: dict) -> list[RetrievedChunk]:
        res = await session.execute(_stmt(sql), params)
        return [_to_chunk(r) for r in res.mappings().all()]

    async def retrieve(self, repository_id: str, question: str, *, history: list[dict] | None = None,
                       file_hint: str | None = None, selection: dict | None = None) -> RetrievalResult:
        t0 = time.monotonic()
        plan = plan_query(question, history, file_hint or (selection or {}).get("file"))
        timings: dict[str, int] = {}
        pool: dict[str, RetrievedChunk] = {}
        rankings: dict[str, list[str]] = {}
        degraded = False
        rid = str(repository_id)

        vec = None
        t = time.monotonic()
        try:
            vec = (await self.embedder.embed([plan.text[:2000]]))[0]
        except EmbeddingError as exc:
            degraded = True
            logger.warning("query embedding failed, using keyword search only: %s", str(exc)[:160])
        timings["embed"] = int((time.monotonic() - t) * 1000)

        async with self.session_factory() as session:
            t = time.monotonic()
            if vec is not None:
                rows = await self._fetch(session, VECTOR_SQL, {"rid": rid, "emb": vector_literal(vec), "k": self.s.retrieval_vector_k})
                rankings["vector"] = [c.id for c in rows]
                pool.update({c.id: c for c in rows})
            timings["vector"] = int((time.monotonic() - t) * 1000)

            t = time.monotonic()
            tsq = build_tsquery(plan.terms + [s for s in plan.symbols if s not in plan.terms])
            if tsq:
                rows = await self._fetch(session, KEYWORD_SQL, {"rid": rid, "q": tsq, "k": self.s.retrieval_keyword_k})
                rankings["keyword"] = [c.id for c in rows]
                for c in rows:
                    pool.setdefault(c.id, c)
            timings["keyword"] = int((time.monotonic() - t) * 1000)

            t = time.monotonic()
            if plan.paths or plan.symbols:
                # An empty list matches nothing. (A "\x00" placeholder used to crash: Postgres rejects NUL bytes.)
                params = {
                    "rid": rid, "paths": plan.paths,
                    "path_likes": ["%/" + _like_escape(p) for p in plan.paths],
                    "symbols": plan.symbols,
                    "symbol_likes": ["%." + _like_escape(s.split(".")[-1]) for s in plan.symbols],
                    "k": 30,
                }
                rows = await self._fetch(session, PATH_SYMBOL_SQL, params)
                rankings["path_symbol"] = [c.id for c in rows]
                for c in rows:
                    pool.setdefault(c.id, c)
            if plan.hint_paths:
                rows = await self._fetch(session, HINT_SQL, {"rid": rid, "paths": plan.hint_paths, "k": 12})
                rankings["hint"] = [c.id for c in rows]
                for c in rows:
                    pool.setdefault(c.id, c)
            timings["path_symbol"] = int((time.monotonic() - t) * 1000)

        fused, via = rrf_fuse(rankings, {"vector": 1.0, "keyword": 1.0, "path_symbol": 1.6, "hint": 0.5})
        ranked: list[RetrievedChunk] = []
        for cid, score in fused.items():
            c = pool[cid]
            c.score = score * adjust(c, plan)
            c.sources = via[cid]
            ranked.append(c)
        ranked.sort(key=lambda c: (-c.score, c.file_path, c.start_line))
        n_candidates = len(ranked)
        final = apply_budget(
            cap_per_file(dedupe_overlaps(ranked[: self.s.retrieval_final_k * 3]), 4, plan)[: self.s.retrieval_final_k],
            self.s.max_context_chars)
        timings["total"] = int((time.monotonic() - t0) * 1000)
        logger.info("retrieval repo=%s intent=%s followup=%s candidates=%d returned=%d degraded=%s ms=%s",
                    rid, plan.intent, plan.is_followup, n_candidates, len(final), degraded, timings)
        return RetrievalResult(final, plan, timings, {"candidates": n_candidates, "returned": len(final),
                                                      **{k: len(v) for k, v in rankings.items()}}, degraded)
