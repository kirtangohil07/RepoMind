"""Source parsing: symbols, imports and metadata for every supported language.

* Python  -> stdlib ``ast`` (exact spans, decorators, docstrings, FastAPI/Flask routes).
* Others  -> ``scanner`` (masked brace matching). See scanner.py.
* Unknown -> no symbols; the chunker falls back to line windows.

Nothing here executes repository code.
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass, field

from repomind_common.languages import detect_language  # re-exported for backwards compatibility
from repomind_common.scanner import (
    RawSymbol, extract_imports, scan_brace_language, scan_indent_language,
)

__all__ = ["ExtractedSymbol", "ExtractedDependency", "ParseResult", "parse_file", "content_hash", "detect_language"]


@dataclass
class ExtractedSymbol:
    name: str
    kind: str
    signature: str = ""
    start_line: int = 0
    end_line: int = 0
    parent: str | None = None
    qualified_name: str = ""
    doc: str = ""
    decorators: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.qualified_name:
            self.qualified_name = f"{self.parent}.{self.name}" if self.parent else self.name


@dataclass
class ExtractedDependency:
    source_name: str
    target_name: str
    dependency_type: str
    line: int = 0
    names: list[str] = field(default_factory=list)


@dataclass
class ParseResult:
    language: str
    symbols: list[ExtractedSymbol] = field(default_factory=list)
    dependencies: list[ExtractedDependency] = field(default_factory=list)
    line_count: int = 0
    parser: str = "none"  # "ast" | "scanner" | "none"
    error: str | None = None


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()


_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options", "websocket"}


def _first_line(node: ast.AST) -> int:
    decos = getattr(node, "decorator_list", [])
    return min([node.lineno] + [d.lineno for d in decos])  # type: ignore[attr-defined]


def _unparse(node: ast.AST | None) -> str:
    try:
        return ast.unparse(node) if node is not None else ""
    except Exception:
        return ""


def _route_from_decorator(dec: ast.expr) -> dict | None:
    """Detect @app.get('/x'), @router.post('/x'), @app.route('/x', methods=[...])."""
    if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
        return None
    attr = dec.func.attr.lower()
    path = None
    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
        path = dec.args[0].value
    for kw in dec.keywords:
        if kw.arg in ("path", "rule") and isinstance(kw.value, ast.Constant):
            path = kw.value.value
    if path is None:
        return None
    if attr in _HTTP_METHODS:
        return {"method": attr.upper(), "path": path}
    if attr in ("route", "api_route"):
        methods = ["GET"]
        for kw in dec.keywords:
            if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                methods = [e.value.upper() for e in kw.value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)] or methods
        return {"method": "/".join(methods), "path": path}
    return None


def _signature(node: ast.AST) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(_unparse(b) for b in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = f" -> {_unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({_unparse(node.args)}){ret}"


def _parse_python(content: str) -> ParseResult:
    tree = ast.parse(content)
    symbols: list[ExtractedSymbol] = []
    deps: list[ExtractedDependency] = []

    def visit(body: list[ast.stmt], parent: str | None, in_class: bool) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                is_class = isinstance(node, ast.ClassDef)
                decos = [_unparse(d) for d in node.decorator_list]
                meta: dict = {}
                for d in node.decorator_list:
                    route = _route_from_decorator(d)
                    if route:
                        meta["route"] = route
                kind = "class" if is_class else ("method" if in_class else "function")
                doc = (ast.get_docstring(node) or "").strip().split("\n\n")[0][:300]
                symbols.append(ExtractedSymbol(
                    name=node.name, kind=kind, signature=_signature(node)[:300], start_line=_first_line(node),
                    end_line=node.end_lineno or node.lineno, parent=parent, doc=doc, decorators=decos, meta=meta))
                if is_class:
                    visit(node.body, f"{parent}.{node.name}" if parent else node.name, True)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and parent is None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Name) and t.id.isupper() and len(t.id) > 1:
                        symbols.append(ExtractedSymbol(name=t.id, kind="constant", signature=_unparse(node)[:200],
                                                       start_line=node.lineno, end_line=node.end_lineno or node.lineno))
            elif isinstance(node, (ast.If, ast.Try, ast.With)) and parent is None:
                for sub in (getattr(node, "body", []), getattr(node, "orelse", []), getattr(node, "finalbody", [])):
                    visit(sub, parent, in_class)
                for h in getattr(node, "handlers", []):
                    visit(h.body, parent, in_class)

    visit(tree.body, None, False)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                deps.append(ExtractedDependency("", a.name, "import", node.lineno, []))
        elif isinstance(node, ast.ImportFrom):
            target = "." * node.level + (node.module or "")
            deps.append(ExtractedDependency("", target, "import", node.lineno, [a.name for a in node.names]))
    deps.sort(key=lambda d: d.line)
    return ParseResult(language="python", symbols=symbols, dependencies=deps,
                       line_count=len(content.splitlines()), parser="ast")


def _python_fallback(content: str) -> ParseResult:
    """Syntax error (Python 2, templates, partial files): line-based extraction."""
    symbols: list[ExtractedSymbol] = []
    deps: list[ExtractedDependency] = []
    lines = content.splitlines()
    stack: list[tuple[int, str]] = []
    for i, line in enumerate(lines, 1):
        m = re.match(r"^(\s*)(async\s+def|def|class)\s+(\w+)", line)
        if m:
            indent = len(m.group(1).expandtabs(4))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            end = i
            for j in range(i, len(lines)):
                nxt = lines[j]
                if nxt.strip() and len(nxt) - len(nxt.lstrip()) <= indent and j >= i:
                    break
                if nxt.strip():
                    end = j + 1
            parent = stack[-1][1] if stack else None
            kind = "class" if m.group(2) == "class" else ("method" if parent else "function")
            symbols.append(ExtractedSymbol(name=m.group(3), kind=kind, signature=line.strip()[:300],
                                           start_line=i, end_line=end, parent=parent))
            if kind == "class":
                stack.append((indent, f"{parent}.{m.group(3)}" if parent else m.group(3)))
        im = re.match(r"^\s*(?:from\s+(\S+)\s+import\s+(.+)|import\s+([\w., ]+))", line)
        if im:
            if im.group(1):
                deps.append(ExtractedDependency("", im.group(1), "import", i, [n.strip() for n in im.group(2).split(",")]))
            else:
                deps += [ExtractedDependency("", n.strip().split(" as ")[0], "import", i) for n in im.group(3).split(",")]
    return ParseResult(language="python", symbols=symbols, dependencies=deps, line_count=len(lines), parser="scanner")


def _convert(raw: list[RawSymbol]) -> list[ExtractedSymbol]:
    return [ExtractedSymbol(name=r.name, kind=r.kind, signature=r.signature, start_line=r.start_line,
                            end_line=r.end_line, parent=r.parent, meta=r.meta) for r in raw]


def parse_file(path: str, content: str) -> ParseResult:
    """Parse one file. Never raises: parse failures degrade to an empty/partial result."""
    lang = detect_language(path) or "unknown"
    line_count = len(content.splitlines())
    try:
        if lang == "python":
            try:
                return _parse_python(content)
            except (SyntaxError, ValueError, RecursionError) as exc:
                result = _python_fallback(content)
                result.error = f"python syntax error, used fallback: {exc}"[:200]
                return result
        if lang in INDENT_LANGS:
            symbols = _convert(scan_indent_language(content, lang))
            parser = "scanner"
        elif lang in BRACE_LANGS:
            symbols = _convert(scan_brace_language(content, lang))
            parser = "scanner"
        else:
            return ParseResult(language=lang, line_count=line_count)
        deps = [ExtractedDependency("", mod, "import", ln) for mod, ln in extract_imports(content, lang)]
        return ParseResult(language=lang, symbols=symbols, dependencies=deps, line_count=line_count, parser=parser)
    except Exception as exc:  # defensive: a hostile file must never crash indexing
        return ParseResult(language=lang, line_count=line_count, error=f"{type(exc).__name__}: {exc}"[:200])


INDENT_LANGS = {"ruby"}
BRACE_LANGS = {"javascript", "typescript", "tsx", "go", "rust", "java", "kotlin", "csharp", "swift", "scala",
               "php", "c", "cpp", "shell", "sql", "dart"}
