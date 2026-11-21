"""Turn model output into verified citations, and flag anything the model made up."""

from __future__ import annotations

import re


_GROUP = re.compile(r"\[(S\d+(?:\s*[,;/]\s*S\d+)*)\]")
_ID = re.compile(r"S\d+")
_CODE_EXT = {"py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "go", "rs", "java", "kt", "rb", "php", "cs", "c", "cpp", "h",
             "hpp", "swift", "scala", "md", "json", "yml", "yaml", "toml", "sql", "sh", "css", "scss", "html", "vue",
             "svelte", "lock", "ini", "cfg", "txt", "xml", "gradle", "tf", "env"}
_WELL_KNOWN = {"next.js", "node.js", "vue.js", "express.js", "nuxt.js", "react.js", "three.js", "chart.js", "d3.js",
               "nest.js", "socket.io", "angular.js", "backbone.js", "ember.js", "alpine.js", "p5.js", "bun.sh", "deno.js"}
_PATH = re.compile(
    # Folder/file names may include Next.js-style route groups and params: app/(main)/[id]/page.tsx, pages/[slug].js
    r"(?<![\w/.@:-])((?:\.{0,2}/)?(?:(?:[\w.@+-]+|\([\w.@+-]+\)|\[[\w.@+-]+\])/)*"
    r"(?:[\w.@+-]|\[[\w.@+-]+\])+\.([A-Za-z0-9]{1,5}))(?::\d+(?:-\d+)?)?(?![\w/])")


def cited_ids(answer: str) -> list[str]:
    """Source ids in order of first appearance."""
    seen: list[str] = []
    for m in _GROUP.finditer(answer):
        for sid in _ID.findall(m.group(1)):
            if sid not in seen:
                seen.append(sid)
    return seen


def extract_citations(answer: str, sources: list, *, preview_lines: int = 8) -> tuple[list[dict], list[str]]:
    """Return (citations for ids that exist, ids the model cited that do not exist)."""
    by_id = {s.id: s for s in sources}
    citations, unknown = [], []
    for sid in cited_ids(answer):
        s = by_id.get(sid)
        if not s:
            unknown.append(sid)
            continue
        lines = s.content.split("\n")
        citations.append({
            "id": sid, "file": s.file_path, "start_line": s.start_line, "end_line": s.end_line,
            "symbol": s.symbol, "kind": s.kind,
            "preview": "\n".join(lines[:preview_lines]) + ("\n…" if len(lines) > preview_lines else ""),
        })
    return citations, unknown


def strip_unknown_markers(answer: str, unknown: list[str]) -> str:
    """Remove [S#] markers that point at nothing so the UI never shows a dead reference."""
    if not unknown:
        return answer

    def repl(m: re.Match) -> str:
        ids = _ID.findall(m.group(2))
        kept = [i for i in ids if i not in unknown]
        return f"{m.group(1)}[{', '.join(kept)}]" if kept else ""

    return re.sub(r"(\s?)" + _GROUP.pattern, repl, answer)


def find_unverified_paths(answer: str, known_files: set[str] | list[str]) -> list[str]:
    """File paths mentioned in the answer that do not exist in the repository."""
    known = set(known_files)
    basenames = {k.rsplit("/", 1)[-1] for k in known}
    text = re.sub(r"https?://\S+", " ", answer)
    bad: list[str] = []
    for m in _PATH.finditer(text):
        token, ext = m.group(1), m.group(2).lower()
        if ext not in _CODE_EXT or token.lower() in _WELL_KNOWN:
            continue
        norm = token[2:] if token.startswith("./") else token
        has_dir = "/" in norm
        if not has_dir and not re.search(r"`" + re.escape(token) + r"`", text):
            continue  # a bare "setup.py"-like word in prose: only check when it is code-formatted
        ok = norm in known or any(k.endswith("/" + norm) for k in known) or (not has_dir and norm in basenames)
        if not ok and norm.lstrip("/") in known:
            ok = True
        if not ok and norm not in bad:
            bad.append(norm)
    return bad


def ground_answer(answer: str, sources: list, known_files: set[str] | list[str]) -> dict:
    """Validate an answer against what was actually retrieved and what exists in the repo."""
    citations, unknown = extract_citations(answer, sources)
    cleaned = strip_unknown_markers(answer, unknown)
    unverified = find_unverified_paths(cleaned, known_files)
    return {
        "answer": cleaned,
        "citations": citations,
        "unknown_citation_ids": unknown,
        "unverified_paths": unverified,
        "has_citations": bool(citations),
    }
