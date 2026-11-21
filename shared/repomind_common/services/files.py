"""Pure helpers for the file explorer: tree building, fuzzy path search, symbol outline."""

from __future__ import annotations


def build_tree(files: list[dict]) -> dict:
    """Nested tree of indexed files. Directories first, then files, both alphabetical."""
    root: dict = {"name": "", "path": "", "type": "dir", "_children": {}}
    for f in files:
        parts = f["path"].split("/")
        node = root
        for i, part in enumerate(parts[:-1]):
            node = node["_children"].setdefault(part, {"name": part, "path": "/".join(parts[: i + 1]), "type": "dir",
                                                         "_children": {}})
        node["_children"][parts[-1]] = {
            "name": parts[-1], "path": f["path"], "type": "file", "language": f.get("language"),
            "size": f.get("size_bytes") or 0, "lines": f.get("line_count") or 0, "role": f.get("role"),
            "chunks": f.get("chunk_count") or 0}

    def finish(node: dict) -> dict:
        if node["type"] == "file":
            return node
        kids = [finish(c) for c in node.pop("_children").values()]
        kids.sort(key=lambda c: (c["type"] != "dir", c["name"].lower()))
        node["children"] = kids
        node["file_count"] = sum(1 if c["type"] == "file" else c["file_count"] for c in kids)
        return node

    return finish(root)


def fuzzy_score(path: str, query: str) -> float | None:
    """Higher is better; None = no match. Prefers filename hits, then path hits, then subsequences."""
    q, p = query.lower().strip(), path.lower()
    if not q:
        return None
    base = p.rsplit("/", 1)[-1]
    if base == q:
        return 1000.0
    if q in base:
        return 300.0 + (100.0 if base.startswith(q) else 0.0) - len(base) * 0.5
    if q in p:
        return 150.0 - len(p) * 0.2
    i = 0  # subsequence match: every query character appears in order ("usrsvc" ~ "user_service.py")
    for ch in p:
        if i < len(q) and ch == q[i]:
            i += 1
    return 50.0 - len(p) * 0.1 if i == len(q) else None


def search_paths(files: list[dict], query: str, limit: int = 50) -> list[dict]:
    scored = []
    for f in files:
        s = fuzzy_score(f["path"], query)
        if s is not None:
            scored.append((s, f))
    scored.sort(key=lambda t: (-t[0], t[1]["path"]))
    return [{"path": f["path"], "language": f.get("language"), "lines": f.get("line_count") or 0,
             "size": f.get("size_bytes") or 0, "role": f.get("role")} for _, f in scored[:limit]]


def build_outline(symbols: list[dict]) -> list[dict]:
    """Flat symbol list with a derived ``parent`` (from the qualified name) for tree rendering."""
    out = []
    for s in symbols:
        q = s.get("qualified_name") or s["name"]
        parent = q.rsplit(".", 1)[0] if "." in q and s["kind"] != "route" else None
        route = (s.get("metadata") or {}).get("route")
        out.append({"name": s["name"], "kind": s["kind"], "qualified_name": q, "parent": parent,
                    "signature": s.get("signature") or "", "start_line": s["start_line"], "end_line": s["end_line"],
                    "doc": s.get("doc") or "", **({"route": route} if route else {})})
    return out


def slice_lines(content: str, start: int | None, end: int | None, *, max_chars: int = 300_000) -> dict:
    """Return the requested 1-based inclusive line range (or the whole file, capped)."""
    lines = content.split("\n")
    total = len(lines)
    if start is None and end is None:
        if len(content) <= max_chars:
            return {"content": content, "start_line": 1, "end_line": total, "truncated": False, "total_lines": total}
        kept, size = [], 0
        for ln in lines:
            if size + len(ln) + 1 > max_chars:
                break
            kept.append(ln)
            size += len(ln) + 1
        return {"content": "\n".join(kept), "start_line": 1, "end_line": len(kept), "truncated": True, "total_lines": total}
    s = max(1, start or 1)
    e = min(total, end if end is not None else total)
    if e < s:
        s, e = e, s
    return {"content": "\n".join(lines[s - 1:e]), "start_line": s, "end_line": e, "truncated": False, "total_lines": total}
