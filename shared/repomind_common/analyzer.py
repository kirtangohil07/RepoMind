"""Static project analyzer. Derives everything from files on disk - nothing is executed or invented."""

from __future__ import annotations

import fnmatch
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from repomind_common.ignore import IgnoreRules
from repomind_common.languages import detect_language, is_source_language

MANIFESTS = {
    "package.json": "npm", "requirements.txt": "pip", "pyproject.toml": "python-project",
    "Pipfile": "pipenv", "setup.py": "setuptools", "Cargo.toml": "cargo", "go.mod": "go-modules",
    "pom.xml": "maven", "build.gradle": "gradle", "build.gradle.kts": "gradle", "composer.json": "composer",
    "Gemfile": "bundler", "mix.exs": "mix", "pubspec.yaml": "pub", "Package.swift": "swiftpm",
}
CONFIG_PATTERNS = (
    "tsconfig*.json", "next.config.*", "vite.config.*", "webpack.config.*", "rollup.config.*", "babel.config.*",
    ".babelrc", ".eslintrc*", "eslint.config.*", ".prettierrc*", "tailwind.config.*", "postcss.config.*",
    "jest.config.*", "vitest.config.*", "pytest.ini", "tox.ini", "setup.cfg", "mypy.ini", ".env.example",
    ".env.sample", "alembic.ini", "nginx.conf", "Makefile", "justfile", "turbo.json", "nx.json", "lerna.json",
)
DEPLOY_PATTERNS = (
    "Dockerfile*", "docker-compose*.yml", "docker-compose*.yaml", "compose.yaml", "compose.yml", "Procfile",
    "vercel.json", "netlify.toml", "fly.toml", "render.yaml", "app.yaml", "serverless.yml", "*.tf",
    "Chart.yaml", "skaffold.yaml", "railway.json", "heroku.yml", "wrangler.toml",
)
CI_DIRS = (".github/workflows", ".gitlab-ci.yml", ".circleci", "azure-pipelines.yml", ".travis.yml", "Jenkinsfile")
DOC_PATTERNS = ("README*", "CONTRIBUTING*", "ARCHITECTURE*", "CHANGELOG*", "LICENSE*", "SECURITY*", "docs/*", "doc/*")
ENTRY_NAMES = {
    "main.py", "app.py", "manage.py", "wsgi.py", "asgi.py", "__main__.py", "cli.py", "server.py", "run.py",
    "index.js", "index.ts", "index.tsx", "main.js", "main.ts", "server.js", "server.ts", "app.js", "app.ts",
    "main.go", "main.rs", "lib.rs", "Main.java", "Application.java", "Program.cs", "main.c", "main.cpp",
    "page.tsx", "layout.tsx", "_app.tsx", "_app.js", "manage.py",
}
TEST_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|e2e|cypress)/|(^|/)test_[^/]+\.py$|_test\.(py|go|rs)$|\.(test|spec)\.[jt]sx?$|Test\.java$|Tests?\.cs$")

# Evidence-based framework detection from declared dependencies.
FRAMEWORK_DEPS: dict[str, tuple[str, str]] = {
    "next": ("Next.js", "frontend"), "react": ("React", "frontend"), "vue": ("Vue", "frontend"),
    "nuxt": ("Nuxt", "frontend"), "svelte": ("Svelte", "frontend"), "@angular/core": ("Angular", "frontend"),
    "solid-js": ("SolidJS", "frontend"), "astro": ("Astro", "frontend"), "vite": ("Vite", "build"),
    "tailwindcss": ("Tailwind CSS", "styling"), "express": ("Express", "backend"), "fastify": ("Fastify", "backend"),
    "koa": ("Koa", "backend"), "@nestjs/core": ("NestJS", "backend"), "hono": ("Hono", "backend"),
    "prisma": ("Prisma", "database"), "@prisma/client": ("Prisma", "database"), "typeorm": ("TypeORM", "database"),
    "mongoose": ("Mongoose", "database"), "sequelize": ("Sequelize", "database"), "drizzle-orm": ("Drizzle", "database"),
    "jest": ("Jest", "testing"), "vitest": ("Vitest", "testing"), "mocha": ("Mocha", "testing"),
    "cypress": ("Cypress", "testing"), "@playwright/test": ("Playwright", "testing"),
    "fastapi": ("FastAPI", "backend"), "flask": ("Flask", "backend"), "django": ("Django", "backend"),
    "starlette": ("Starlette", "backend"), "tornado": ("Tornado", "backend"), "aiohttp": ("aiohttp", "backend"),
    "sqlalchemy": ("SQLAlchemy", "database"), "alembic": ("Alembic", "database"), "pydantic": ("Pydantic", "library"),
    "celery": ("Celery", "queue"), "pytest": ("pytest", "testing"), "click": ("Click", "cli"), "typer": ("Typer", "cli"),
    "numpy": ("NumPy", "data"), "pandas": ("pandas", "data"), "torch": ("PyTorch", "ml"), "tensorflow": ("TensorFlow", "ml"),
    "langchain": ("LangChain", "ai"), "openai": ("OpenAI SDK", "ai"), "anthropic": ("Anthropic SDK", "ai"),
    "gin-gonic/gin": ("Gin", "backend"), "gofiber/fiber": ("Fiber", "backend"), "labstack/echo": ("Echo", "backend"),
    "tokio": ("Tokio", "runtime"), "actix-web": ("Actix Web", "backend"), "axum": ("Axum", "backend"),
    "rocket": ("Rocket", "backend"), "serde": ("Serde", "library"), "clap": ("Clap", "cli"),
    "spring-boot": ("Spring Boot", "backend"), "laravel/framework": ("Laravel", "backend"), "rails": ("Rails", "backend"),
    "sinatra": ("Sinatra", "backend"), "redis": ("Redis client", "queue"), "pg": ("node-postgres", "database"),
}

# Directory-name -> architectural role. Used for evidence-based layering.
ROLE_DIRS: dict[str, tuple[str, ...]] = {
    "frontend": ("components", "pages", "views", "ui", "web", "client", "frontend", "hooks", "styles", "public", "templates"),
    "api": ("routes", "routers", "api", "controllers", "handlers", "endpoints", "views", "resolvers"),
    "services": ("services", "service", "usecases", "use_cases", "domain", "core", "logic", "workers", "worker", "tasks", "jobs"),
    "data": ("models", "model", "db", "database", "migrations", "schemas", "repositories", "repository", "entities", "orm", "dao"),
    "auth": ("auth", "authentication", "authorization", "security", "login", "oauth", "session"),
    "middleware": ("middleware", "middlewares", "interceptors", "guards", "filters"),
    "utils": ("utils", "util", "helpers", "lib", "common", "shared", "tools"),
    "config": ("config", "configs", "settings", "conf"),
    "tests": ("tests", "test", "__tests__", "spec", "e2e", "cypress"),
}


@dataclass
class ProjectAnalysis:
    file_count: int = 0
    source_file_count: int = 0
    test_file_count: int = 0
    doc_file_count: int = 0
    total_bytes: int = 0
    total_lines: int = 0
    languages: dict[str, int] = field(default_factory=dict)  # language -> source bytes
    primary_language: str | None = None
    frameworks: list[dict] = field(default_factory=list)  # {name, category, evidence}
    package_managers: list[str] = field(default_factory=list)
    manifests: list[str] = field(default_factory=list)
    dependencies: dict[str, list[str]] = field(default_factory=dict)  # manifest -> names
    dev_dependencies: dict[str, list[str]] = field(default_factory=dict)
    config_files: list[str] = field(default_factory=list)
    deploy_files: list[str] = field(default_factory=list)
    ci_files: list[str] = field(default_factory=list)
    docs: list[str] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)
    build_systems: list[str] = field(default_factory=list)
    project_types: list[str] = field(default_factory=list)
    roles: dict[str, list[str]] = field(default_factory=dict)  # role -> directories
    role_files: dict[str, list[str]] = field(default_factory=dict)  # role -> sample files
    top_level: list[str] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    scripts: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def _matches(path: str, patterns: tuple[str, ...]) -> bool:
    name = PurePosixPath(path).name
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(path, p) for p in patterns)


def _read(path: Path, limit: int = 200_000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")[:limit]
    except OSError:
        return ""


def parse_package_json(text: str) -> tuple[list[str], list[str], dict[str, str], str | None]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return [], [], {}, None
    if not isinstance(data, dict):
        return [], [], {}, None
    deps = sorted((data.get("dependencies") or {}).keys())
    dev = sorted((data.get("devDependencies") or {}).keys())
    scripts = {k: str(v) for k, v in (data.get("scripts") or {}).items()} if isinstance(data.get("scripts"), dict) else {}
    return deps, dev, scripts, data.get("name")


_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def parse_requirements(text: str) -> list[str]:
    names = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http")):
            continue
        m = _REQ_NAME.match(line)
        if m:
            names.append(m.group(1).lower().replace("_", "-"))
    return sorted(set(names))


def parse_pyproject(text: str) -> tuple[list[str], list[str]]:
    """Light TOML scan (stdlib tomllib when available, regex fallback)."""
    deps: list[str] = []
    dev: list[str] = []
    try:
        import tomllib
        data = tomllib.loads(text)
        proj = data.get("project", {})
        deps = [m.group(1).lower().replace("_", "-") for d in proj.get("dependencies", []) if (m := _REQ_NAME.match(d))]
        for group in (proj.get("optional-dependencies") or {}).values():
            dev += [m.group(1).lower().replace("_", "-") for d in group if (m := _REQ_NAME.match(d))]
        poetry = data.get("tool", {}).get("poetry", {})
        deps += [k.lower().replace("_", "-") for k in (poetry.get("dependencies") or {}) if k.lower() != "python"]
    except Exception:
        for m in re.finditer(r'["\']([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:[<>=!~\[].*?)?["\']', text):
            deps.append(m.group(1).lower())
    return sorted(set(deps)), sorted(set(dev))


def parse_go_mod(text: str) -> list[str]:
    names = []
    in_block = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("require ("):
            in_block = True
            continue
        if in_block and s == ")":
            in_block = False
            continue
        if in_block or s.startswith("require "):
            parts = s.replace("require ", "").split()
            if parts:
                names.append(parts[0])
    return sorted(set(names))


def parse_cargo(text: str) -> list[str]:
    names, in_deps = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            in_deps = s in ("[dependencies]", "[dev-dependencies]") or s.startswith("[dependencies.")
            continue
        if in_deps and "=" in s and not s.startswith("#"):
            names.append(s.split("=", 1)[0].strip())
    return sorted(set(names))


def _detect_frameworks(all_deps: dict[str, str]) -> list[dict]:
    """all_deps maps dependency name -> manifest that declared it (the evidence)."""
    seen: dict[str, dict] = {}
    for dep, manifest in all_deps.items():
        key = dep.lower()
        hit = FRAMEWORK_DEPS.get(key)
        if not hit:
            for fk, fv in FRAMEWORK_DEPS.items():
                if "/" in fk and fk in key:
                    hit = fv
                    break
        if hit and hit[0] not in seen:
            seen[hit[0]] = {"name": hit[0], "category": hit[1], "evidence": f"{dep} in {manifest}"}
    return sorted(seen.values(), key=lambda f: (f["category"], f["name"]))


def analyze_project(root: Path, rules: IgnoreRules | None = None, *, max_files: int = 20000) -> ProjectAnalysis:
    """Walk ``root`` once and derive structure, stack, dependencies and architectural roles."""
    rules = rules or IgnoreRules.from_settings()
    root = root.resolve()
    a = ProjectAnalysis()
    lang_bytes: Counter[str] = Counter()
    skipped: Counter[str] = Counter()
    all_deps: dict[str, str] = {}
    role_dirs: dict[str, set[str]] = {}
    role_files: dict[str, list[str]] = {}
    pm: set[str] = set()
    manifests_text: dict[str, str] = {}

    a.top_level = sorted(
        (p.name + ("/" if p.is_dir() else "")) for p in root.iterdir()
        if not (p.is_dir() and rules.should_skip_dir(p.name)) and p.name != ".git")

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not rules.should_skip_dir(d) and not os.path.islink(os.path.join(dirpath, d)))
        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            if full.is_symlink():
                skipped["symlink"] += 1
                continue
            rel = full.relative_to(root).as_posix()
            a.file_count += 1
            if a.file_count > max_files:
                skipped["over_file_limit"] += 1
                continue
            try:
                size = full.stat().st_size
            except OSError:
                continue
            a.total_bytes += size

            depth = rel.count("/")
            if fname in MANIFESTS and depth <= 2 and "/examples/" not in f"/{rel}" and "/example/" not in f"/{rel}":
                a.manifests.append(rel)
                pm.add(MANIFESTS[fname])
                manifests_text[rel] = _read(full)
            if _matches(rel, CONFIG_PATTERNS):
                a.config_files.append(rel)
            if _matches(rel, DEPLOY_PATTERNS):
                a.deploy_files.append(rel)
            if rel.startswith(CI_DIRS) or any(rel == c or rel.startswith(c + "/") for c in CI_DIRS):
                a.ci_files.append(rel)
            if PurePosixPath(rel).suffix.lower() in (".md", ".rst", ".mdx") and (depth <= 1 or rel.lower().startswith(("docs/", "doc/"))):
                a.docs.append(rel)
                a.doc_file_count += 1
            if fname in ENTRY_NAMES and depth <= 3:
                a.entry_points.append(rel)

            is_test = bool(TEST_RE.search(rel))
            if is_test:
                a.test_file_count += 1
                a.test_files.append(rel)

            reason = rules.skip_reason(rel, size)
            if reason:
                skipped[reason] += 1
                continue
            lang = detect_language(rel)
            if is_source_language(lang):
                a.source_file_count += 1
                lang_bytes[lang] += size
                a.total_lines += _count_lines(full, size)
                parts = PurePosixPath(rel).parts[:-1]
                for role, names in ROLE_DIRS.items():
                    for i, part in enumerate(parts):
                        if part.lower() in names:
                            role_dirs.setdefault(role, set()).add("/".join(parts[: i + 1]))
                            files = role_files.setdefault(role, [])
                            if len(files) < 40:
                                files.append(rel)
                            break

    # dependencies per manifest
    for rel, text in manifests_text.items():
        name = PurePosixPath(rel).name
        deps: list[str] = []
        dev: list[str] = []
        if name == "package.json":
            deps, dev, scripts, _ = parse_package_json(text)
            if scripts and not a.scripts:
                a.scripts = scripts
            if "typescript" in dev + deps:
                lang_bytes.setdefault("typescript", 0)
        elif name == "requirements.txt":
            deps = parse_requirements(text)
        elif name == "pyproject.toml":
            deps, dev = parse_pyproject(text)
            a.build_systems.append("pyproject")
        elif name == "go.mod":
            deps = parse_go_mod(text)
        elif name == "Cargo.toml":
            deps = parse_cargo(text)
        elif name == "Gemfile":
            deps = sorted(set(re.findall(r"""gem\s+['"]([^'"]+)['"]""", text)))
        elif name == "composer.json":
            try:
                deps = sorted((json.loads(text).get("require") or {}).keys())
            except ValueError:
                deps = []
        elif name == "pom.xml":
            deps = sorted(set(re.findall(r"<artifactId>([^<]+)</artifactId>", text)))
        elif name.startswith("build.gradle"):
            deps = sorted(set(re.findall(r"""(?:implementation|api|compile)\s*\(?\s*['"]([^'"]+)['"]""", text)))
        if deps:
            a.dependencies[rel] = deps
        if dev:
            a.dev_dependencies[rel] = dev
        for d in deps + dev:
            all_deps.setdefault(d, rel)

    # lockfile-based package manager refinement
    names = {PurePosixPath(p).name for p in a.manifests}
    for lock, mgr in (("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("bun.lockb", "bun"), ("package-lock.json", "npm"),
                      ("poetry.lock", "poetry"), ("uv.lock", "uv")):
        if (root / lock).exists():
            pm.add(mgr)
            if lock in ("pnpm-lock.yaml", "yarn.lock", "bun.lockb"):
                pm.discard("npm") if "package.json" in names else None
                pm.add(mgr)
    a.package_managers = sorted(pm)

    test_fw = {f["name"] for f in _detect_frameworks(all_deps) if f["category"] == "testing"}
    a.frameworks = _detect_frameworks(all_deps)
    if a.deploy_files and any(PurePosixPath(p).name.startswith("Dockerfile") for p in a.deploy_files):
        a.build_systems.append("docker")
    if "Makefile" in {PurePosixPath(p).name for p in a.config_files}:
        a.build_systems.append("make")
    if "package.json" in names and a.scripts.get("build"):
        a.build_systems.append(f"npm script: {a.scripts['build'][:60]}")
    a.build_systems = sorted(set(a.build_systems))

    a.languages = dict(lang_bytes.most_common())
    a.primary_language = next(iter(a.languages), None)
    a.skipped = dict(skipped)
    a.config_files = sorted(set(a.config_files))[:60]
    a.deploy_files = sorted(set(a.deploy_files))[:40]
    a.ci_files = sorted(set(a.ci_files))[:30]
    a.docs = sorted(set(a.docs))[:40]
    a.entry_points = sorted(set(a.entry_points))[:30]
    a.test_files = sorted(set(a.test_files))[:200]
    a.roles = {r: sorted(d)[:20] for r, d in role_dirs.items()}
    a.role_files = role_files
    a.project_types = _project_types(a, test_fw)
    return a


def _count_lines(path: Path, size: int) -> int:
    if size > 2_000_000:
        return 0
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def _project_types(a: ProjectAnalysis, test_fw: set[str]) -> list[str]:
    cats = {f["category"] for f in a.frameworks}
    names = {f["name"] for f in a.frameworks}
    types: list[str] = []
    if "frontend" in cats and "backend" in cats:
        types.append("full-stack web application")
    elif "frontend" in cats:
        types.append("frontend web application")
    elif "backend" in cats:
        types.append("backend service / API")
    if "cli" in cats:
        types.append("command-line tool")
    if "ml" in cats or "data" in cats:
        types.append("data / ML project")
    if len({PurePosixPath(m).parent.as_posix() for m in a.manifests}) > 2 and ("npm" in a.package_managers or "pnpm" in a.package_managers):
        if any(PurePosixPath(m).name in ("turbo.json", "nx.json", "lerna.json") for m in a.config_files):
            types.append("monorepo")
    if not types and a.manifests and a.source_file_count:
        types.append("library / package")
    if not types and a.source_file_count:
        types.append("source code project")
    return types
