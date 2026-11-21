"""Architecture graph derived from the real import graph and detected directory roles.

Nothing here is invented: every node maps to actual files, every edge to actual imports (evidence
pairs are included), and edges that come from declared dependencies rather than imports are
marked ``inferred``.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import PurePosixPath

LAYER_ORDER = ["frontend", "api", "middleware", "auth", "services", "data", "utils", "config", "tests", "other"]
LAYER_ROW = {"frontend": 0, "api": 1, "middleware": 1, "auth": 2, "services": 2, "data": 3, "utils": 4, "config": 4,
             "tests": 5, "other": 4, "external": 3}
ROLE_LABEL = {"frontend": "Frontend", "api": "API / Routes", "middleware": "Middleware", "auth": "Authentication",
              "services": "Services", "data": "Data / Models", "utils": "Utilities", "config": "Configuration",
              "tests": "Tests", "other": "Other"}
EXTERNAL_CATEGORIES = {"database": "Database", "queue": "Queue / Cache", "ai": "AI provider", "ml": "ML framework"}


# File-name fallback for single-file modules that are not inside a role directory (``app/db.py``).
FILE_STEM_ROLES = {
    "data": {"db", "database", "models", "model", "schema", "schemas", "entities", "repository", "repositories", "orm"},
    "auth": {"auth", "authentication", "authorization", "login", "security", "oauth", "session", "sessions"},
    "api": {"routes", "router", "routers", "urls", "views", "controllers", "handlers", "endpoints", "api"},
    "middleware": {"middleware", "middlewares", "interceptors", "guards"},
    "config": {"config", "settings", "configuration"},
    "utils": {"utils", "util", "helpers", "common"},
    "services": {"services", "service"},
}


def assign_role(path: str, roles: dict[str, list[str]]) -> str | None:
    """Pick the architectural role of a file.

    1. The most specific matching role directory wins (``web/src/components`` beats ``web``).
    2. A well-known file name (``db.py``, ``models.ts``) overrides a directory role that comes from a *higher-level*
       folder (``api/app/db.py`` is data, not "api" just because it sits under ``api/``) but never the role of the
       file's own parent folder (``routers/auth.py`` stays an API file).
    """
    best: tuple[int, str, str] | None = None  # (depth, role, directory)
    for role, dirs in roles.items():
        for d in dirs:
            d = d.rstrip("/")
            if path == d or path.startswith(d + "/"):
                depth = d.count("/") + 1
                if best is None or depth > best[0]:
                    best = (depth, role, d)
    stem = PurePosixPath(path).name.rsplit(".", 1)[0].lower()
    by_name = None
    if not (stem.endswith((".test", ".spec")) or stem.startswith("test_")):
        by_name = next((r for r, stems in FILE_STEM_ROLES.items() if stem in stems), None)
    if best is None:
        return by_name
    if by_name and str(PurePosixPath(path).parent) != best[2]:
        return by_name
    return best[1]


def _mermaid_id(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", s) or "n"


def build_architecture(analysis: dict, files: list[dict], *, max_files_per_node: int = 200) -> dict:
    """``files``: dicts with path, role, language, imports (resolved internal paths), line_count."""
    by_path = {f["path"]: f for f in files}
    role_of = {p: (f.get("role") or "other") for p, f in by_path.items()}
    indeg: Counter[str] = Counter()
    pair_counts: Counter[tuple[str, str]] = Counter()
    evidence: dict[tuple[str, str], list[dict]] = defaultdict(list)
    internal_edges = 0
    for f in files:
        for target in f.get("imports") or []:
            if target not in by_path or target == f["path"]:
                continue
            indeg[target] += 1
            a, b = role_of[f["path"]], role_of[target]
            if a == b:
                internal_edges += 1
                continue
            pair_counts[(a, b)] += 1
            if len(evidence[(a, b)]) < 5:
                evidence[(a, b)].append({"from_file": f["path"], "to_file": target})

    members: dict[str, list[dict]] = defaultdict(list)
    for f in files:
        if (f.get("language") or "") in ("markdown", "text", "rst", "json", "yaml", "toml", "ini"):
            continue  # docs/config text is not an architectural component
        members[role_of[f["path"]]].append(f)

    nodes = []
    for role in sorted(members, key=lambda r: LAYER_ORDER.index(r) if r in LAYER_ORDER else 99):
        fs = sorted(members[role], key=lambda f: (-indeg[f["path"]], f["path"]))
        langs = Counter(f.get("language") or "other" for f in fs)
        nodes.append({
            "id": role, "label": ROLE_LABEL.get(role, role.title()), "role": role, "kind": "component",
            "layer": LAYER_ROW.get(role, 4), "file_count": len(fs),
            "loc": sum(f.get("line_count") or 0 for f in fs),
            "languages": dict(langs.most_common(4)),
            "key_files": [f["path"] for f in fs[:6]],
            "files": [f["path"] for f in fs[:max_files_per_node]],
        })

    edges = [{"from": a, "to": b, "weight": n, "kind": "imports", "inferred": False, "evidence": evidence[(a, b)]}
             for (a, b), n in sorted(pair_counts.items(), key=lambda kv: -kv[1])]

    node_ids = {n["id"] for n in nodes}
    for fw in analysis.get("frameworks") or []:
        label = EXTERNAL_CATEGORIES.get(fw.get("category"))
        if not label:
            continue
        nid = "ext_" + _mermaid_id(fw["name"].lower())
        owner = next((r for r in ("data", "services", "api") if r in node_ids), None)
        nodes.append({"id": nid, "label": f"{fw['name']} ({label})", "role": "external", "kind": "external",
                      "layer": LAYER_ROW["external"], "file_count": 0, "loc": 0, "languages": {}, "key_files": [],
                      "files": [], "evidence": fw.get("evidence", "")})
        if owner:
            edges.append({"from": owner, "to": nid, "weight": 1, "kind": "depends_on", "inferred": True,
                          "evidence": [{"note": f"declared dependency: {fw.get('evidence', fw['name'])}"}]})

    entry = list(analysis.get("entry_points") or [])[:10]
    return {
        "nodes": nodes, "edges": edges, "entry_points": entry,
        "most_imported": [{"path": p, "imported_by": n} for p, n in indeg.most_common(10)],
        "stats": {"components": len([n for n in nodes if n["kind"] == "component"]), "files": len(files),
                  "cross_component_imports": sum(pair_counts.values()), "internal_imports": internal_edges},
        "layers": layered(nodes),
        "mermaid": to_mermaid(nodes, edges),
    }


def layered(nodes: list[dict]) -> list[list[str]]:
    rows: dict[int, list[str]] = defaultdict(list)
    for n in nodes:
        rows[n["layer"]].append(n["id"])
    return [rows[k] for k in sorted(rows)]


def to_mermaid(nodes: list[dict], edges: list[dict]) -> str:
    lines = ["flowchart TD"]
    for n in nodes:
        shape = ("[(", ")]") if n["kind"] == "external" else ("[", "]")
        label = n["label"].replace('"', "'")
        count = f"<br/>{n['file_count']} files" if n["file_count"] else ""
        lines.append(f'    {_mermaid_id(n["id"])}{shape[0]}"{label}{count}"{shape[1]}')
    for e in edges:
        arrow = "-.->" if e["inferred"] else "-->"
        lines.append(f'    {_mermaid_id(e["from"])} {arrow} {_mermaid_id(e["to"])}')
    return "\n".join(lines)


def validate_ai_analysis(ai: dict, known_files: set[str]) -> dict:
    """Keep only what is verifiable: components must reference real files; others are dropped."""
    comps = []
    for c in ai.get("components") or []:
        if not isinstance(c, dict) or not c.get("name"):
            continue
        files = [f for f in (c.get("files") or []) if isinstance(f, str) and f in known_files]
        if files:
            comps.append({"name": str(c["name"])[:80], "role": str(c.get("role") or "other")[:30],
                          "description": str(c.get("description") or "")[:400], "files": files[:12],
                          "evidence": str(c.get("evidence") or "")[:300]})
    flows = []
    for fl in ai.get("flows") or []:
        if isinstance(fl, dict) and fl.get("name") and isinstance(fl.get("steps"), list):
            flows.append({"name": str(fl["name"])[:80], "steps": [str(s)[:240] for s in fl["steps"]][:12]})
    entry = [e for e in (ai.get("entry_points") or []) if isinstance(e, str) and e in known_files]
    return {"summary": str(ai.get("summary") or "")[:1200], "components": comps[:20], "flows": flows[:8],
            "entry_points": entry[:10], "notes": [str(n)[:300] for n in (ai.get("notes") or [])][:8],
            "dropped_unverifiable": sum(1 for c in (ai.get("components") or []) if isinstance(c, dict)) - len(comps)}
