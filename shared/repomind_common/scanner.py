"""Dependency-free symbol scanner for non-Python languages.

Strategy: (1) mask comments and string contents so braces/keywords inside them are invisible,
(2) match declaration patterns line by line, (3) find each declaration's end by brace matching
(or indentation for Ruby), (4) track container nesting so methods get qualified names like
``UserService.create``. Spans are exact for well-formed code; failures degrade to "no symbols",
never to wrong file content.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

HASH_COMMENT_LANGS = {"ruby", "shell", "python", "elixir"}
C_BLOCK_LANGS = {"javascript", "typescript", "tsx", "go", "rust", "java", "kotlin", "csharp", "swift",
                 "scala", "php", "c", "cpp", "css", "scss", "dart", "sql"}
INDENT_END_LANGS = {"ruby"}
KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "else", "new", "try", "do", "using", "lock",
            "foreach", "sizeof", "typeof", "throw", "await", "yield", "elif", "when", "match", "with"}

_CHAR_LITERAL = re.compile(r"'(?:\\.|[^\\'\n])'")


@dataclass
class RawSymbol:
    name: str
    kind: str
    start_line: int  # 1-based
    end_line: int
    parent: str | None = None
    signature: str = ""
    meta: dict = field(default_factory=dict)


def mask_code(src: str, lang: str) -> str:
    """Blank out comments and string/char contents, preserving length and newlines."""
    n = len(src)
    out = list(src)
    i = 0
    hash_c = lang in HASH_COMMENT_LANGS or lang in ("php",)
    slash_c = lang in C_BLOCK_LANGS and lang != "sql"
    sql = lang == "sql"
    backtick = lang in ("javascript", "typescript", "tsx", "go", "kotlin", "swift", "sql")

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = src[i]
        two = src[i:i + 2]
        if slash_c and two == "//" or hash_c and c == "#" or sql and two == "--":
            j = src.find("\n", i)
            j = n if j == -1 else j
            blank(i, j)
            i = j
        elif (slash_c or sql) and two == "/*":
            j = src.find("*/", i + 2)
            j = n if j == -1 else j + 2
            blank(i, j)
            i = j
        elif src.startswith('"""', i) or src.startswith("'''", i):
            q = src[i:i + 3]
            j = src.find(q, i + 3)
            j = n if j == -1 else j + 3
            blank(i + 3, j - 3)
            i = j
        elif c == "'" and lang in ("rust", "swift", "kotlin", "scala"):
            m = _CHAR_LITERAL.match(src, i)  # otherwise it's a lifetime / label
            if m:
                blank(i + 1, m.end() - 1)
                i = m.end()
            else:
                i += 1
        elif c in "\"'" or (c == "`" and backtick):
            j = i + 1
            multiline = c == "`"
            while j < n:
                if src[j] == "\\" and not (c == "`" and lang == "go"):
                    j += 2
                    continue
                if src[j] == c:
                    break
                if src[j] == "\n" and not multiline:
                    break
                j += 1
            blank(i + 1, j)
            i = j + 1
        else:
            i += 1
    return "".join(out)


def _line_starts(text: str) -> list[int]:
    starts = [0]
    for m in re.finditer("\n", text):
        starts.append(m.end())
    return starts


def _depths(masked: str, starts: list[int]) -> list[int]:
    """Brace depth at the start of each line."""
    depths: list[int] = []
    depth = 0
    for idx, s in enumerate(starts):
        depths.append(max(depth, 0))
        e = starts[idx + 1] if idx + 1 < len(starts) else len(masked)
        seg = masked[s:e]
        depth += seg.count("{") - seg.count("}")
    return depths


def _match_brace(masked: str, open_pos: int, limit: int = 400_000) -> int:
    depth = 0
    stop = min(len(masked), open_pos + limit)
    for p in range(open_pos, stop):
        ch = masked[p]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return p
    return -1


def _decl_end_line(masked: str, starts: list[int], i: int) -> int:
    """0-based end line of the declaration starting on line ``i``."""
    pos = starts[i]
    paren = brk = 0
    stop = min(len(masked), pos + 400_000)
    while pos < stop:
        ch = masked[pos]
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == "[":
            brk += 1
        elif ch == "]":
            brk -= 1
        elif ch == "{" and paren <= 0 and brk <= 0:
            end = _match_brace(masked, pos)
            return bisect.bisect_right(starts, end) - 1 if end != -1 else i
        elif ch == ";" and paren <= 0 and brk <= 0:
            return bisect.bisect_right(starts, pos) - 1
        pos += 1
    return i


def _logical(masked_lines: list[str], i: int) -> str:
    """Join continuation lines until parentheses balance (multi-line signatures)."""
    text = masked_lines[i]
    j = i
    while text.count("(") > text.count(")") and j + 1 < len(masked_lines) and j - i < 8:
        j += 1
        text += " " + masked_lines[j].strip()
    return text


def _extend_up(orig_lines: list[str], i: int) -> int:
    """Include contiguous doc-comments / annotations / decorators immediately above line i."""
    j = i
    while j > 0:
        prev = orig_lines[j - 1].strip()
        if prev.startswith(("//", "/*", "*", "*/", "@", "#[", "///", "--")) and prev:
            j -= 1
        else:
            break
    return j


# kind, regex, is_container, qualifier (optional callable name)
_JS_MOD = r"(?:export\s+)?(?:default\s+)?(?:declare\s+)?"
JS_PATTERNS = [
    ("class", re.compile(rf"^\s*{_JS_MOD}(?:abstract\s+)?class\s+(?P<name>[A-Za-z_$][\w$]*)"), True),
    ("interface", re.compile(rf"^\s*{_JS_MOD}interface\s+(?P<name>[A-Za-z_$][\w$]*)"), False),
    ("enum", re.compile(rf"^\s*{_JS_MOD}(?:const\s+)?enum\s+(?P<name>[A-Za-z_$][\w$]*)"), False),
    ("type", re.compile(rf"^\s*{_JS_MOD}type\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?:<[^=]*>)?\s*="), False),
    ("function", re.compile(rf"^\s*{_JS_MOD}(?:async\s+)?function\s*\*?\s*(?P<name>[A-Za-z_$][\w$]*)"), False),
    ("function", re.compile(
        rf"^\s*{_JS_MOD}(?:const|let|var)\s+(?P<name>[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
        r"(?:async\s+)?(?:function\b|(?:<[^>]*>\s*)?\([^)]*\)\s*(?::\s*[^=]+?)?\s*=>|[A-Za-z_$][\w$]*\s*=>)"), False),
    ("component", re.compile(
        rf"^\s*{_JS_MOD}(?:const|let|var)\s+(?P<name>[A-Z][\w$]*)\s*(?::[^=]+)?=\s*(?:React\.)?(?:memo|forwardRef|styled\b)"), False),
]
JS_METHOD = re.compile(
    r"^\s*(?:(?:public|private|protected|static|async|readonly|abstract|override|get|set|export)\s+)*"
    r"(?P<name>[A-Za-z_$#][\w$]*)\s*(?:<[^>(]*>)?\s*\([^;]*?\)\s*(?::\s*[^;{=]+)?\s*\{")

GO_PATTERNS = [
    ("struct", re.compile(r"^\s*type\s+(?P<name>\w+)\s+struct\b"), False),
    ("interface", re.compile(r"^\s*type\s+(?P<name>\w+)\s+interface\b"), False),
    ("type", re.compile(r"^\s*type\s+(?P<name>\w+)\s+(?!struct\b|interface\b)\S"), False),
    ("function", re.compile(r"^\s*func\s+(?:\((?P<recv>[^)]*)\)\s*)?(?P<name>\w+)\s*(?:\[[^\]]*\])?\s*\("), False),
]

_RS_VIS = r"(?:pub(?:\([^)]*\))?\s+)?"
RUST_PATTERNS = [
    ("function", re.compile(rf"^\s*{_RS_VIS}(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(?P<name>\w+)"), False),
    ("struct", re.compile(rf"^\s*{_RS_VIS}struct\s+(?P<name>\w+)"), False),
    ("enum", re.compile(rf"^\s*{_RS_VIS}enum\s+(?P<name>\w+)"), False),
    ("trait", re.compile(rf"^\s*{_RS_VIS}(?:unsafe\s+)?trait\s+(?P<name>\w+)"), True),
    ("impl", re.compile(r"^\s*(?:unsafe\s+)?impl(?:<[^>]*>)?\s+(?:[\w:<>,' ]+?\s+for\s+)?(?P<name>[A-Za-z_][\w:]*)"), True),
    ("module", re.compile(rf"^\s*{_RS_VIS}mod\s+(?P<name>\w+)\s*\{{"), True),
    ("type", re.compile(rf"^\s*{_RS_VIS}type\s+(?P<name>\w+)"), False),
]

_MODS = r"(?:(?:public|private|protected|internal|static|final|abstract|sealed|open|override|virtual|async|partial|readonly|data|default|synchronized|native|unsafe|extern|inline|suspend|operator)\s+)*"
_ATTR = r"(?:@\w+(?:\([^)]*\))?\s+|\[[^\]]+\]\s*)*"
JAVA_PATTERNS = [
    ("class", re.compile(rf"^\s*{_ATTR}{_MODS}(?:data\s+|sealed\s+)?(?P<kw>class|record)\s+(?P<name>\w+)"), True),
    ("interface", re.compile(rf"^\s*{_ATTR}{_MODS}(?:@)?interface\s+(?P<name>\w+)"), True),
    ("enum", re.compile(rf"^\s*{_ATTR}{_MODS}enum\s+(?:class\s+)?(?P<name>\w+)"), True),
    ("struct", re.compile(rf"^\s*{_ATTR}{_MODS}struct\s+(?P<name>\w+)"), True),
    ("module", re.compile(r"^\s*namespace\s+(?P<name>[\w.]+)"), True),
]
JAVA_METHOD = re.compile(
    rf"^\s*{_ATTR}{_MODS}(?:<[^>]+>\s+)?(?:[\w<>\[\],.?&*:]+\s+)+(?P<name>[A-Za-z_]\w*)\s*\([^;]*\)\s*(?:throws\s+[\w., ]+)?\s*(?:where [^{{]+)?\{{")
JAVA_CTOR = re.compile(rf"^\s*{_ATTR}{_MODS}(?P<name>[A-Z]\w*)\s*\([^;]*\)\s*(?:throws\s+[\w., ]+)?\s*\{{")

KOTLIN_FUN = re.compile(rf"^\s*{_ATTR}{_MODS}fun\s+(?:<[^>]+>\s+)?(?:[\w.<>?]+\.)?(?P<name>\w+)\s*\(")
KOTLIN_CLASS = [("class", re.compile(rf"^\s*{_ATTR}{_MODS}(?:enum\s+|data\s+|sealed\s+|annotation\s+)?(?:class|object)\s+(?P<name>\w+)"), True),
                ("interface", re.compile(rf"^\s*{_ATTR}{_MODS}interface\s+(?P<name>\w+)"), True)]
SWIFT_PATTERNS = [
    ("class", re.compile(rf"^\s*{_ATTR}{_MODS}(?:final\s+)?class\s+(?P<name>\w+)"), True),
    ("struct", re.compile(rf"^\s*{_ATTR}{_MODS}struct\s+(?P<name>\w+)"), True),
    ("enum", re.compile(rf"^\s*{_ATTR}{_MODS}enum\s+(?P<name>\w+)"), True),
    ("interface", re.compile(rf"^\s*{_ATTR}{_MODS}protocol\s+(?P<name>\w+)"), True),
    ("extension", re.compile(r"^\s*extension\s+(?P<name>\w+)"), True),
]
SWIFT_FUNC = re.compile(rf"^\s*{_ATTR}{_MODS}(?:static\s+|class\s+)?func\s+(?P<name>\w+)")
SCALA_PATTERNS = [("class", re.compile(rf"^\s*{_MODS}(?:case\s+)?(?:class|object)\s+(?P<name>\w+)"), True),
                  ("trait", re.compile(rf"^\s*{_MODS}trait\s+(?P<name>\w+)"), True)]
SCALA_DEF = re.compile(rf"^\s*{_MODS}def\s+(?P<name>\w+)")
PHP_PATTERNS = [("class", re.compile(rf"^\s*{_MODS}(?:final\s+)?class\s+(?P<name>\w+)"), True),
                ("interface", re.compile(r"^\s*interface\s+(?P<name>\w+)"), True),
                ("trait", re.compile(r"^\s*trait\s+(?P<name>\w+)"), True)]
PHP_FUNC = re.compile(rf"^\s*{_MODS}function\s+&?(?P<name>\w+)\s*\(")
C_PATTERNS = [
    ("struct", re.compile(r"^\s*(?:typedef\s+)?struct\s+(?P<name>\w+)\s*\{"), False),
    ("class", re.compile(r"^\s*(?:template\s*<[^>]*>\s*)?class\s+(?P<name>\w+)(?:\s*:\s*[^{]+)?\s*\{"), True),
    ("enum", re.compile(r"^\s*(?:typedef\s+)?enum\s+(?:class\s+)?(?P<name>\w+)\s*\{"), False),
    ("module", re.compile(r"^\s*namespace\s+(?P<name>\w+)\s*\{"), True),
]
C_FUNC = re.compile(
    r"^\s*(?:template\s*<[^>]*>\s*)?(?:(?:static|inline|extern|virtual|constexpr|const|unsigned|signed|struct|friend|explicit)\s+)*"
    r"(?:[\w:<>*&]+\s+)+\**&?(?P<name>[A-Za-z_~][\w:~]*)\s*\([^;]*\)\s*(?:const|noexcept|override|final)*\s*\{")
SHELL_FUNC = re.compile(r"^\s*(?:function\s+)?(?P<name>[A-Za-z_][\w-]*)\s*\(\s*\)\s*\{|^\s*function\s+(?P<name2>[A-Za-z_][\w-]*)")
SQL_PATTERN = re.compile(
    r"^\s*create\s+(?:or\s+replace\s+)?(?P<kw>table|view|materialized\s+view|function|procedure|trigger|index|type)\s+(?:if\s+not\s+exists\s+)?(?P<name>[\w.\"]+)", re.I)
RUBY_PATTERNS = [("class", re.compile(r"^(?P<indent>\s*)class\s+(?P<name>[A-Z][\w:]*)"), True),
                 ("module", re.compile(r"^(?P<indent>\s*)module\s+(?P<name>[A-Z][\w:]*)"), True),
                 ("function", re.compile(r"^(?P<indent>\s*)def\s+(?:self\.)?(?P<name>[\w?!=]+)"), False)]

# Route registrations -> symbol kind "route" (searchable by "POST /users").
_ROUTE_JS = re.compile(r"\b(?P<obj>[A-Za-z_$][\w$]*)\.(?P<method>get|post|put|delete|patch|head|options|all)\s*\(\s*(?P<q>['\"`])")
_ROUTE_GO = re.compile(r"\.(?P<method>GET|POST|PUT|DELETE|PATCH|Handle|HandleFunc|Get|Post|Put|Delete|Patch)\s*\(\s*\"")
_ROUTE_JAVA = re.compile(r"@(?P<method>Get|Post|Put|Delete|Patch|Request)Mapping\s*\(\s*(?:(?:value|path)\s*=\s*)?\{?\s*\"")
_ROUTE_PATH = re.compile(r"""[^'"`]*""")


def _call_end_line(masked: str, starts: list[int], pos: int, default_line: int) -> int:
    """0-based line holding the closing parenthesis of the call that starts at/after ``pos``."""
    open_pos = masked.find("(", pos)
    if open_pos == -1:
        return default_line
    depth = 0
    for p in range(open_pos, min(len(masked), open_pos + 20_000)):
        ch = masked[p]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return bisect.bisect_right(starts, p) - 1
    return default_line


def _routes(orig: str, masked: str, lang: str, starts: list[int]) -> list[RawSymbol]:
    pat = {"javascript": _ROUTE_JS, "typescript": _ROUTE_JS, "tsx": _ROUTE_JS, "go": _ROUTE_GO,
           "java": _ROUTE_JAVA, "kotlin": _ROUTE_JAVA}.get(lang)
    if not pat:
        return []
    out: list[RawSymbol] = []
    for m in pat.finditer(masked):
        path = _ROUTE_PATH.match(orig, m.end()).group(0)[:200]
        if not path.startswith("/") and lang in ("javascript", "typescript", "tsx"):
            continue  # e.g. map.get("key") or axios.get(url)
        if lang in ("javascript", "typescript", "tsx") and m.group("obj") in ("axios", "http", "https", "cache", "map", "params", "headers", "searchParams", "localStorage", "sessionStorage", "Map", "WeakMap"):
            continue
        line = bisect.bisect_right(starts, m.start()) - 1
        method = m.group("method").upper()
        if method == "REQUEST":
            method = "ANY"
        out.append(RawSymbol(name=f"{method} {path}", kind="route", start_line=line + 1,
                             end_line=_call_end_line(masked, starts, m.start(), line) + 1,
                             signature=orig[starts[line]:starts[line] + 160].split("\n")[0].strip(),
                             meta={"method": method, "path": path}))
    return out


def _patterns_for(lang: str):
    return {"javascript": JS_PATTERNS, "typescript": JS_PATTERNS, "tsx": JS_PATTERNS, "go": GO_PATTERNS,
            "rust": RUST_PATTERNS, "java": JAVA_PATTERNS, "csharp": JAVA_PATTERNS, "kotlin": KOTLIN_CLASS,
            "swift": SWIFT_PATTERNS, "scala": SCALA_PATTERNS, "php": PHP_PATTERNS, "c": C_PATTERNS, "cpp": C_PATTERNS,
            "dart": JAVA_PATTERNS}.get(lang, [])


def _member_regexes(lang: str):
    if lang in ("javascript", "typescript", "tsx"):
        return [JS_METHOD]
    if lang in ("java", "csharp", "dart"):
        return [JAVA_METHOD, JAVA_CTOR]
    if lang == "kotlin":
        return [KOTLIN_FUN]
    if lang == "swift":
        return [SWIFT_FUNC]
    if lang == "scala":
        return [SCALA_DEF]
    if lang == "php":
        return [PHP_FUNC]
    return []


def scan_brace_language(content: str, lang: str) -> list[RawSymbol]:
    masked = mask_code(content, lang)
    starts = _line_starts(masked)
    orig_lines = content.split("\n")
    mlines = masked.split("\n")
    depths = _depths(masked, starts)
    pats = _patterns_for(lang)
    member_res = _member_regexes(lang)
    symbols: list[RawSymbol] = []
    stack: list[tuple[int, int, str]] = []  # (end_line0, member_depth, qualified_name)

    for i, line in enumerate(mlines):
        if not line.strip():
            continue
        while stack and stack[-1][0] < i:
            stack.pop()
        allowed = stack[-1][1] if stack else 0
        in_container = bool(stack)
        depth = depths[i]
        if depth != allowed:  # only top-level declarations and direct members of the enclosing container
            continue
        text = _logical(mlines, i)
        matched = None  # (kind, name, is_container, recv)
        for kind, rx, is_container in pats:
            m = rx.match(text)
            if m:
                name = m.group("name")
                recv = m.groupdict().get("recv")
                if kind == "class" and m.groupdict().get("kw") == "record":
                    kind = "class"
                matched = (kind, name, is_container, recv)
                break
        if not matched and member_res and in_container:
            for rx in member_res:
                m = rx.match(text)
                if m and m.group("name") not in KEYWORDS:
                    matched = ("method", m.group("name"), False, None)
                    break
        if not matched and lang in ("kotlin", "swift", "scala", "php") and not in_container:
            for rx in member_res:
                m = rx.match(text)
                if m and m.group("name") not in KEYWORDS:
                    matched = ("function", m.group("name"), False, None)
                    break
        if not matched and lang in ("c", "cpp") and depth == allowed:
            m = C_FUNC.match(text)
            if m and m.group("name") not in KEYWORDS:
                matched = ("method" if in_container else "function", m.group("name"), False, None)
        if not matched and lang == "shell":
            m = SHELL_FUNC.match(text)
            if m:
                matched = ("function", m.group("name") or m.group("name2"), False, None)
        if not matched and lang == "sql":
            m = SQL_PATTERN.match(text)
            if m:
                matched = (re.sub(r"\s+", "_", m.group("kw").lower()), m.group("name").strip('"'), False, None)
        if not matched:
            continue

        kind, name, is_container, recv = matched
        parent = stack[-1][2] if stack else None
        if lang == "go" and kind == "function" and recv:
            tm = re.findall(r"[A-Za-z_]\w*", recv)
            if tm:
                parent, kind = tm[-1], "method"
        if lang == "rust" and kind == "function" and parent:
            kind = "method"
        end0 = _decl_end_line(masked, starts, i)
        start0 = _extend_up(orig_lines, i)
        qualified = f"{parent}.{name}" if parent else name
        sig = orig_lines[i].strip()[:200]
        symbols.append(RawSymbol(name=name, kind=kind, start_line=start0 + 1, end_line=end0 + 1, parent=parent, signature=sig))
        if is_container:
            stack.append((end0, depths[i] + 1, qualified))

    symbols.extend(_routes(content, masked, lang, starts))
    symbols.sort(key=lambda s: (s.start_line, -s.end_line))
    return symbols


def scan_indent_language(content: str, lang: str) -> list[RawSymbol]:
    """Ruby (``end``-terminated) and Python fallback (indentation) scanner."""
    masked = mask_code(content, lang)
    mlines = masked.split("\n")
    orig = content.split("\n")
    symbols: list[RawSymbol] = []
    stack: list[tuple[int, str]] = []  # (indent, qualified)
    rx_list = RUBY_PATTERNS
    for i, line in enumerate(mlines):
        if not line.strip():
            continue
        for kind, rx, is_container in rx_list:
            m = rx.match(line)
            if not m:
                continue
            indent = len(m.group("indent"))
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parent = stack[-1][1] if stack else None
            end = i
            for j in range(i + 1, len(mlines)):
                if re.match(rf"^\s{{{indent}}}end\b", mlines[j]) and (len(mlines[j]) - len(mlines[j].lstrip())) == indent:
                    end = j
                    break
            else:
                if re.search(r"\bend\s*$", mlines[i]):
                    end = i
            k = "method" if kind == "function" and parent else kind
            name = m.group("name")
            symbols.append(RawSymbol(name=name, kind=k, start_line=_extend_up(orig, i) + 1, end_line=end + 1,
                                     parent=parent, signature=orig[i].strip()[:200]))
            if is_container:
                stack.append((indent, f"{parent}.{name}" if parent else name))
            break
    return symbols


# --------------------------------------------------------------------------- imports

_JS_IMPORT = re.compile(r"""\bimport\s+(?:type\s+)?(?:[^;'"]*?\bfrom\s*)?['"]([^'"\n]+)['"]""")
_JS_EXPORT_FROM = re.compile(r"""\bexport\s+(?:type\s+)?(?:\*(?:\s+as\s+\w+)?|\{[^}]*\})\s*from\s*['"]([^'"\n]+)['"]""")
_JS_REQUIRE = re.compile(r"""\b(?:require|import)\s*\(\s*['"]([^'"\n]+)['"]\s*\)""")
_GO_IMPORT_BLOCK = re.compile(r"\bimport\s*\(([^)]*)\)", re.S)
_GO_IMPORT_LINE = re.compile(r"""^\s*import\s+(?:\w+\s+)?"([^"]+)\"""", re.M)
_QUOTED = re.compile(r'"([^"]+)"')
_RUST_USE = re.compile(r"^\s*(?:pub\s+)?use\s+([\w:]+)", re.M)
_RUST_MOD = re.compile(r"^\s*(?:pub\s+)?mod\s+(\w+)\s*;", re.M)
_JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+)", re.M)
_CS_USING = re.compile(r"^\s*using\s+(?:static\s+)?([\w.]+)\s*;", re.M)
_PHP_USE = re.compile(r"^\s*use\s+([\w\\]+)", re.M)
_RUBY_REQ = re.compile(r"""^\s*(require(?:_relative)?)\s*\(?\s*['"]([^'"]+)['"]""", re.M)
_C_INCLUDE = re.compile(r'^\s*#\s*include\s+([<"])([^>"]+)[>"]', re.M)
_SWIFT_IMPORT = re.compile(r"^\s*import\s+(\w+)", re.M)


def extract_imports(content: str, lang: str) -> list[tuple[str, int]]:
    """Return [(module_specifier, line)] using comment-masked text so commented imports don't count."""
    # Keep strings (module names live in them) but drop comments: mask with a language that has no strings.
    text = _strip_comments(content, lang)

    def line_of(pos: int) -> int:
        return text.count("\n", 0, pos) + 1

    found: list[tuple[str, int]] = []
    if lang in ("javascript", "typescript", "tsx"):
        for rx in (_JS_IMPORT, _JS_EXPORT_FROM, _JS_REQUIRE):
            found += [(m.group(1), line_of(m.start())) for m in rx.finditer(text)]
    elif lang == "go":
        for m in _GO_IMPORT_BLOCK.finditer(text):
            found += [(q.group(1), line_of(m.start(1) + q.start())) for q in _QUOTED.finditer(m.group(1))]
        found += [(m.group(1), line_of(m.start())) for m in _GO_IMPORT_LINE.finditer(text)]
    elif lang == "rust":
        found += [(m.group(1), line_of(m.start())) for m in _RUST_USE.finditer(text)]
        found += [("mod::" + m.group(1), line_of(m.start())) for m in _RUST_MOD.finditer(text)]
    elif lang in ("java", "kotlin", "scala"):
        found += [(m.group(1), line_of(m.start())) for m in _JAVA_IMPORT.finditer(text)]
    elif lang == "csharp":
        found += [(m.group(1), line_of(m.start())) for m in _CS_USING.finditer(text)]
    elif lang == "php":
        found += [(m.group(1), line_of(m.start())) for m in _PHP_USE.finditer(text)]
    elif lang == "ruby":
        found += [(("./" if m.group(1) == "require_relative" else "") + m.group(2), line_of(m.start())) for m in _RUBY_REQ.finditer(text)]
    elif lang in ("c", "cpp"):
        found += [(("./" if m.group(1) == '"' else "") + m.group(2), line_of(m.start())) for m in _C_INCLUDE.finditer(text)]
    elif lang == "swift":
        found += [(m.group(1), line_of(m.start())) for m in _SWIFT_IMPORT.finditer(text)]
    seen: set[str] = set()
    uniq = []
    for mod, ln in sorted(found, key=lambda t: t[1]):
        if mod not in seen:
            seen.add(mod)
            uniq.append((mod, ln))
    return uniq


def _strip_comments(src: str, lang: str) -> str:
    """Blank comments only (strings untouched)."""
    n = len(src)
    out = list(src)
    i = 0
    hash_c = lang in HASH_COMMENT_LANGS or lang == "php"
    slash_c = lang in C_BLOCK_LANGS
    in_str: str | None = None
    while i < n:
        c = src[i]
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == in_str or (c == "\n" and in_str != "`"):
                in_str = None
            i += 1
            continue
        two = src[i:i + 2]
        if slash_c and two == "//" or hash_c and c == "#":
            if lang in ("c", "cpp") and c == "#":
                i += 1
                continue
            j = src.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif slash_c and two == "/*":
            j = src.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, min(j, n)):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif c in "\"'`" and not (c == "'" and lang in ("rust", "swift", "kotlin", "scala")):
            in_str = c
            i += 1
        else:
            i += 1
    return "".join(out)
