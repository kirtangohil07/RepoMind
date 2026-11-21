"""Symbol-aware code chunking.

Goals: every chunk is a meaningful unit (function / method / class header / module preamble /
markdown section), carries exact file path + line range + symbol, stays under a size limit, and
never sees secrets (redaction preserves line numbers).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from repomind_common.ast_parser import ExtractedSymbol, ParseResult
from repomind_common.config import get_settings
from repomind_common.secrets_scan import redact_secrets
from repomind_common.textsearch import build_search_text

_CLOSERS_ONLY = re.compile(r"^[\s}\])];,]*(?:end)?[\s}\])];,]*$")


@dataclass
class ChunkConfig:
    max_chars: int = 1800
    min_chars: int = 300
    overlap_lines: int = 3
    max_chunks_per_file: int = 400
    redact: bool = True

    @classmethod
    def from_settings(cls, overrides: dict | None = None) -> "ChunkConfig":
        cfg = cls(redact=get_settings().redact_secrets)
        if overrides:
            cfg.apply_overrides(overrides)
        return cfg

    def apply_overrides(self, o: dict) -> None:
        """Manual-mode settings, validated to sane ranges."""
        def pick(key: str, lo: int, hi: int) -> None:
            v = o.get(key)
            if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
                setattr(self, key, v)
        pick("max_chars", 300, 8000)
        pick("min_chars", 0, 2000)
        pick("overlap_lines", 0, 20)
        pick("max_chunks_per_file", 1, 2000)
        if isinstance(o.get("redact"), bool):
            self.redact = o["redact"]
        self.min_chars = min(self.min_chars, self.max_chars // 2)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


def embedding_text_from_parts(file_path: str, symbol: str | None, kind: str | None, metadata: dict | None, content: str) -> str:
    """Rebuild the text to embed from stored columns (lets embedding resume from the database)."""
    metadata = metadata or {}
    head = [f"File: {file_path}"]
    if symbol:
        head.append(f"{kind or 'symbol'}: {symbol}")
    for r in (metadata.get("routes") or [])[:3]:
        head.append(f"route: {r}")
    if metadata.get("doc"):
        head.append(f"doc: {metadata['doc']}")
    return "\n".join(head) + "\n\n" + content


@dataclass
class Chunk:
    content: str
    chunk_index: int
    start_line: int
    end_line: int
    symbol: str | None = None
    symbol_kind: str | None = None
    file_path: str = ""
    language: str | None = None
    metadata: dict = field(default_factory=dict)

    @property
    def symbol_name(self) -> str | None:  # backwards compatibility with the old worker
        return self.symbol

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(f"{self.file_path}\0{self.content}".encode("utf-8", "ignore")).hexdigest()

    def embedding_text(self) -> str:
        """What gets embedded: location + symbol context + code (improves retrieval for terse code)."""
        return embedding_text_from_parts(self.file_path, self.symbol, self.symbol_kind, self.metadata, self.content)

    def search_text(self) -> str:
        return build_search_text(self.file_path, self.symbol, self.content)


# --------------------------------------------------------------------------- line windows

def split_windows(lines: list[str], start: int, end: int, max_chars: int, overlap_lines: int) -> list[tuple[int, int]]:
    """Greedy line windows over ``lines[start:end]`` (0-based, end exclusive) with line overlap."""
    windows: list[tuple[int, int]] = []
    i = start
    while i < end:
        j = i
        size = 0
        while j < end and (size + len(lines[j]) + 1 <= max_chars or j == i):
            size += len(lines[j]) + 1
            j += 1
        windows.append((i, j))
        if j >= end:
            break
        i = max(i + 1, j - overlap_lines)
    return windows


def _clip(text: str, max_chars: int) -> str:
    return text if len(text) <= max_chars * 2 else text[: max_chars * 2] + "\n…[line truncated]"


def _meaningful(text: str) -> bool:
    return bool(text.strip()) and not _CLOSERS_ONLY.match(text)


# --------------------------------------------------------------------------- legacy API

def chunk_source(content: str, max_chars: int = 1500, overlap: int = 200) -> list[Chunk]:
    """Legacy plain line-window chunking (kept for callers that have no parse result)."""
    lines = content.splitlines()
    return [
        Chunk(content=_clip("\n".join(lines[s:e]), max_chars), chunk_index=i, start_line=s + 1, end_line=e)
        for i, (s, e) in enumerate(split_windows(lines, 0, len(lines), max_chars, overlap // 50))
    ]


# --------------------------------------------------------------------------- unit building

@dataclass
class _Unit:
    start: int  # 1-based inclusive
    end: int
    symbol: str | None
    kind: str | None
    symbols: list[str] = field(default_factory=list)
    doc: str = ""
    part: tuple[int, int] | None = None
    parent: str | None = None


def _build_tree(symbols: list[ExtractedSymbol]) -> list[tuple[ExtractedSymbol, list]]:
    """Nest symbols by line containment. Returns [(symbol, children)] for top-level symbols."""
    syms = sorted(symbols, key=lambda s: (s.start_line, -s.end_line))
    roots: list[tuple[ExtractedSymbol, list]] = []
    stack: list[tuple[ExtractedSymbol, list]] = []
    for s in syms:
        node = (s, [])
        while stack and not (s.start_line >= stack[-1][0].start_line and s.end_line <= stack[-1][0].end_line):
            stack.pop()
        (stack[-1][1] if stack else roots).append(node)
        stack.append(node)
    return roots


def _symbol_units(lines: list[str], tree: list, cfg: ChunkConfig, total: int) -> list[_Unit]:
    units: list[_Unit] = []

    def text_of(a: int, b: int) -> str:
        return "\n".join(lines[a - 1:b])

    def emit_range(a: int, b: int, sym: ExtractedSymbol | None, label_kind: str | None = None) -> None:
        if a > b or not _meaningful(text_of(a, b)):
            return
        name = sym.qualified_name if sym else None
        kind = label_kind or (sym.kind if sym else "module")
        doc = sym.doc if sym else ""
        wins = split_windows(lines, a - 1, b, cfg.max_chars, cfg.overlap_lines)
        for n, (s, e) in enumerate(wins):
            units.append(_Unit(s + 1, e, name, kind, [name] if name else [], doc,
                               (n + 1, len(wins)) if len(wins) > 1 else None, sym.parent if sym else None))

    def emit(sym: ExtractedSymbol, children: list) -> None:
        a, b = sym.start_line, min(sym.end_line, total)
        if len(text_of(a, b)) <= cfg.max_chars or not children:
            emit_range(a, b, sym)
            return
        cursor = a
        for child, grand in children:
            if child.start_line > cursor:
                emit_range(cursor, child.start_line - 1, sym)
            emit(child, grand)
            cursor = max(cursor, child.end_line + 1)
        if cursor <= b:
            emit_range(cursor, b, sym)

    cursor = 1
    for sym, children in tree:
        if sym.start_line > cursor:
            emit_range(cursor, sym.start_line - 1, None)
        emit(sym, children)
        cursor = max(cursor, sym.end_line + 1)
    if cursor <= total:
        emit_range(cursor, total, None)
    return units


def _merge_small(units: list[_Unit], lines: list[str], cfg: ChunkConfig) -> list[_Unit]:
    """Merge adjacent tiny units (e.g. one-line functions, imports) up to max_chars."""
    out: list[_Unit] = []
    for u in units:
        if out:
            p = out[-1]
            gap_text = "\n".join(lines[p.end:u.start - 1])
            merged_len = len("\n".join(lines[p.start - 1:u.end]))
            small = (len("\n".join(lines[p.start - 1:p.end])) < cfg.min_chars
                     or len("\n".join(lines[u.start - 1:u.end])) < cfg.min_chars)
            if p.part is None and u.part is None and small and merged_len <= cfg.max_chars and not gap_text.strip():
                p.end = u.end
                p.symbols += [s for s in u.symbols if s not in p.symbols]
                if p.symbol is None and u.symbol:
                    p.symbol, p.doc, p.parent = u.symbol, u.doc, u.parent
                p.kind = "mixed" if len(p.symbols) > 1 or (p.kind == "module" and u.symbol) else p.kind
                continue
        out.append(u)
    return out


def _markdown_units(lines: list[str], cfg: ChunkConfig) -> list[_Unit]:
    heads: list[tuple[int, str]] = []
    fence = False
    for i, ln in enumerate(lines, 1):
        if ln.lstrip().startswith("```"):
            fence = not fence
        elif not fence:
            m = re.match(r"^(#{1,4})\s+(.+?)\s*#*\s*$", ln)
            if m:
                heads.append((i, m.group(2)))
    units: list[_Unit] = []
    bounds = [(1, "")] + heads if not heads or heads[0][0] != 1 else heads
    for idx, (start, title) in enumerate(bounds):
        end = (bounds[idx + 1][0] - 1) if idx + 1 < len(bounds) else len(lines)
        if end < start or not "\n".join(lines[start - 1:end]).strip():
            continue
        wins = split_windows(lines, start - 1, end, cfg.max_chars, cfg.overlap_lines)
        for n, (s, e) in enumerate(wins):
            units.append(_Unit(s + 1, e, title or None, "section", [title] if title else [], "",
                               (n + 1, len(wins)) if len(wins) > 1 else None))
    return units


def chunk_file(path: str, content: str, language: str | None, parsed: ParseResult | None = None,
               config: ChunkConfig | None = None) -> list[Chunk]:
    """Split one file into retrieval chunks with exact line ranges and symbol metadata."""
    cfg = config or ChunkConfig.from_settings()
    if cfg.redact:
        content, _ = redact_secrets(content, preserve_lines=True)
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return []
    total = len(lines)

    symbols = [s for s in (parsed.symbols if parsed else []) if s.kind != "route"]
    routes = [s for s in (parsed.symbols if parsed else []) if s.kind == "route"]

    if language in ("markdown", "rst"):
        units = _markdown_units(lines, cfg)
    elif symbols:
        symbols = [s for s in symbols if 1 <= s.start_line <= s.end_line and s.start_line <= total]
        units = _symbol_units(lines, _build_tree(symbols), cfg, total)
        units = _merge_small(units, lines, cfg)
    else:
        units = [_Unit(s + 1, e, None, "text", [], "", (n + 1, len(w)) if len(w) > 1 else None)
                 for w in [split_windows(lines, 0, total, cfg.max_chars, cfg.overlap_lines)]
                 for n, (s, e) in enumerate(w)]

    chunks: list[Chunk] = []
    for u in units[: cfg.max_chunks_per_file]:
        text = _clip("\n".join(lines[u.start - 1:u.end]), cfg.max_chars)
        if not text.strip():
            continue
        in_range = [r for r in routes if u.start <= r.start_line <= u.end]
        route_labels = [r.name for r in in_range]
        for s in symbols:  # python routes live in symbol meta
            rt = s.meta.get("route") if s.meta else None
            if rt and u.start <= s.start_line <= u.end:
                route_labels.append(f"{rt['method']} {rt['path']}")
        meta: dict = {"symbols": u.symbols[:20], "language": language}
        if route_labels:
            meta["routes"] = list(dict.fromkeys(route_labels))[:10]
        if u.doc:
            meta["doc"] = u.doc
        if u.parent:
            meta["parent"] = u.parent
        if u.part:
            meta["part"], meta["parts"] = u.part
        chunks.append(Chunk(content=text, chunk_index=len(chunks), start_line=u.start, end_line=u.end,
                            symbol=u.symbol, symbol_kind=u.kind, file_path=path, language=language, metadata=meta))
    if len(units) > cfg.max_chunks_per_file and chunks:
        chunks[-1].metadata["truncated"] = True
    return chunks
