"""Resolve import specifiers to files inside the repository (powers the architecture graph).

Only repo-internal imports resolve; third-party / stdlib imports return an empty set.
"""

from __future__ import annotations

import posixpath
from collections import defaultdict

JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".json", ".vue", ".svelte")


class ImportResolver:
    def __init__(self, files: set[str] | list[str]):
        self.files = set(files)
        self._py: dict[str, list[str]] = defaultdict(list)
        self._by_suffix: dict[str, list[str]] = defaultdict(list)
        self._dirs: dict[str, list[str]] = defaultdict(list)
        for f in self.files:
            parts = f.split("/")
            self._dirs["/".join(parts[:-1])].append(f)
            if f.endswith(".py"):
                mod = parts[:-1] + ([] if parts[-1] == "__init__.py" else [parts[-1][:-3]])
                for i in range(len(mod)):
                    self._py[".".join(mod[i:])].append(f)
            for i in range(len(parts)):
                self._by_suffix["/".join(parts[i:])].append(f)

    # ---- helpers
    @staticmethod
    def _top(path: str) -> str:
        return path.split("/", 1)[0]

    def _pick(self, candidates: list[str], importer: str) -> str | None:
        if not candidates:
            return None
        same = [c for c in candidates if self._top(c) == self._top(importer)]
        return sorted(same or candidates, key=lambda c: (len(c), c))[0]

    def _first_existing(self, bases: list[str], exts: tuple[str, ...], index: bool = True) -> str | None:
        for b in bases:
            if b in self.files:
                return b
            for e in exts:
                if b + e in self.files:
                    return b + e
            if index:
                for e in exts:
                    if f"{b}/index{e}" in self.files:
                        return f"{b}/index{e}"
        return None

    # ---- public
    def resolve(self, importer: str, target: str, language: str, names: list[str] | None = None) -> set[str]:
        fn = {
            "python": self._python, "javascript": self._js, "typescript": self._js, "tsx": self._js,
            "go": self._go, "rust": self._rust, "java": self._jvm, "kotlin": self._jvm, "scala": self._jvm,
            "php": self._php, "ruby": self._ruby, "c": self._c, "cpp": self._c,
        }.get(language)
        if not fn:
            return set()
        try:
            return {r for r in fn(importer, target, names or []) if r != importer}
        except Exception:
            return set()

    def _python(self, importer: str, target: str, names: list[str]) -> set[str]:
        level = len(target) - len(target.lstrip("."))
        mod = target.lstrip(".")
        out: set[str] = set()
        if level:
            base = importer.split("/")[:-1]
            if level > 1:
                base = base[: len(base) - (level - 1)] if len(base) >= level - 1 else []
            rel = base + (mod.split(".") if mod else [])
            stem = "/".join(rel)
            first = self._first_existing([stem], (".py",)) if stem else None
            if first:
                out.add(first)
            elif stem and f"{stem}/__init__.py" in self.files:
                out.add(f"{stem}/__init__.py")
            for n in names:
                sub = f"{stem}/{n}" if stem else n
                for cand in (f"{sub}.py", f"{sub}/__init__.py"):
                    if cand in self.files:
                        out.add(cand)
            return out
        hit = self._pick(self._py.get(mod, []), importer)
        if hit:
            out.add(hit)
        for n in names:
            sub = self._pick(self._py.get(f"{mod}.{n}", []), importer)
            if sub:
                out.add(sub)
        return out

    def _js(self, importer: str, target: str, names: list[str]) -> set[str]:
        base_dir = posixpath.dirname(importer)
        bases: list[str] = []
        if target.startswith("."):
            bases.append(posixpath.normpath(posixpath.join(base_dir, target)))
        elif target.startswith(("@/", "~/")):
            rest = target[2:]
            parts = importer.split("/")
            roots = []
            if "src" in parts:
                roots.append("/".join(parts[: parts.index("src") + 1]))
            roots += [parts[0] + "/src" if len(parts) > 1 else "src", parts[0] if len(parts) > 1 else "", "src", ""]
            bases += [posixpath.normpath(posixpath.join(r, rest)) for r in dict.fromkeys(roots)]
        else:
            return set()
        extra = []
        for b in bases:  # ESM style imports "./x.js" that point at x.ts
            for a, bexts in ((".js", (".ts", ".tsx")), (".jsx", (".tsx",)), (".mjs", (".mts",))):
                if b.endswith(a):
                    extra += [b[: -len(a)] + e for e in bexts]
        hit = self._first_existing(bases + extra, JS_EXTS)
        return {hit} if hit else set()

    def _go(self, importer: str, target: str, names: list[str]) -> set[str]:
        segs = target.split("/")
        if len(segs) < 2 and "." not in segs[0]:
            return set()
        for n in range(min(len(segs), 4), 0, -1):
            suffix = "/".join(segs[-n:])
            dirs = [d for d in self._dirs if d == suffix or d.endswith("/" + suffix)]
            if dirs:
                d = sorted(dirs, key=len)[0]
                return {f for f in self._dirs[d] if f.endswith(".go") and not f.endswith("_test.go")}
        return set()

    def _rust(self, importer: str, target: str, names: list[str]) -> set[str]:
        parts = importer.split("/")
        src_root = "/".join(parts[: parts.index("src") + 1]) if "src" in parts else posixpath.dirname(importer)
        if target.startswith("mod::"):
            name = target[5:]
            d = posixpath.dirname(importer)
            hit = self._first_existing([f"{d}/{name}"], (".rs",), index=False) or (f"{d}/{name}/mod.rs" if f"{d}/{name}/mod.rs" in self.files else None)
            return {hit} if hit else set()
        segs = [s for s in target.split("::") if s not in ("crate", "self", "super", "")]
        for n in range(len(segs), 0, -1):
            base = f"{src_root}/" + "/".join(segs[:n])
            hit = self._first_existing([base], (".rs",), index=False) or (f"{base}/mod.rs" if f"{base}/mod.rs" in self.files else None)
            if hit:
                return {hit}
        return set()

    def _jvm(self, importer: str, target: str, names: list[str]) -> set[str]:
        path = target.replace(".", "/")
        segs = path.split("/")
        for n in range(len(segs), 1, -1):
            sub = "/".join(segs[:n])
            for ext in (".java", ".kt", ".scala"):
                hits = self._by_suffix.get(sub + ext)
                if hits:
                    return {self._pick(hits, importer)}  # type: ignore[arg-type]
        return set()

    def _php(self, importer: str, target: str, names: list[str]) -> set[str]:
        hits = self._by_suffix.get(target.replace("\\", "/") + ".php", [])
        if not hits and "\\" in target:  # PSR-4: drop the vendor namespace root
            hits = self._by_suffix.get("/".join(target.split("\\")[1:]) + ".php", [])
        hit = self._pick(hits, importer)
        return {hit} if hit else set()

    def _ruby(self, importer: str, target: str, names: list[str]) -> set[str]:
        if target.startswith("./"):
            hit = self._first_existing([posixpath.normpath(posixpath.join(posixpath.dirname(importer), target))], (".rb",), index=False)
        else:
            hit = self._pick(self._by_suffix.get(target + ".rb", []), importer)
        return {hit} if hit else set()

    def _c(self, importer: str, target: str, names: list[str]) -> set[str]:
        if not target.startswith("./"):
            return set()
        p = posixpath.normpath(posixpath.join(posixpath.dirname(importer), target))
        return {p} if p in self.files else set()
