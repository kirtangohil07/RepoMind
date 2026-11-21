"""Static verification of the API layer (FastAPI/SQLAlchemy/Postgres are unavailable in the sandbox)."""

import ast
import asyncio
import inspect
import re
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared"))

from repomind_common.services.chat import ChatService
from repomind_common.services.repositories import RepositoryService
from repomind_common.services.store import MESSAGE_FIELDS, MemoryApiStore, PgApiStore
from tests.test_part4_pgstore import FakeSession, schema

API = ROOT / "api" / "app"
_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")


# ----------------------------------------------------------------------------- routers
def parse_routes(path: Path):
    tree = ast.parse(path.read_text())
    routes = []
    for fn in [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)]:
        for dec in fn.decorator_list:
            if (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                    and isinstance(dec.func.value, ast.Name) and dec.func.value.id == "router"):
                method = dec.func.attr.upper()
                p = dec.args[0].value if dec.args else ""
                routes.append((method, p, fn))
    return routes


def service_calls(fn: ast.AsyncFunctionDef):
    """Yield (service_attr, method, call) for ``services(request).<attr>.<method>(...)`` calls."""
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            inner = node.func.value
            if (isinstance(inner, ast.Attribute) and isinstance(inner.value, ast.Call)
                    and isinstance(inner.value.func, ast.Name) and inner.value.func.id == "services"):
                yield inner.attr, node.func.attr, node


class RouterStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.routes = parse_routes(API / "routers" / "repositories.py")

    def test_expected_endpoints_exist(self):
        have = {(m, p) for m, p, _ in self.routes}
        for want in [("POST", ""), ("GET", ""), ("GET", "/{repo_id}"), ("DELETE", "/{repo_id}"),
                     ("POST", "/{repo_id}/index"), ("GET", "/{repo_id}/index/status"), ("POST", "/{repo_id}/index/cancel"),
                     ("GET", "/{repo_id}/files"), ("GET", "/{repo_id}/files/{path:path}"),
                     ("GET", "/{repo_id}/architecture"), ("POST", "/{repo_id}/chat"), ("GET", "/{repo_id}/conversations"),
                     ("POST", "/{repo_id}/search"), ("POST", "/{repo_id}/scan"), ("GET", "/{repo_id}/preview"),
                     ("GET", "/{repo_id}/architecture/nodes/{node_id}"),
                     ("GET", "/{repo_id}/conversations/{conversation_id}"),
                     ("DELETE", "/{repo_id}/conversations/{conversation_id}")]:
            self.assertIn(want, have)

    def test_no_duplicate_routes_and_unique_function_names(self):
        keys = [(m, p) for m, p, _ in self.routes]
        self.assertEqual(len(keys), len(set(keys)))
        names = [fn.name for _, _, fn in self.routes]
        self.assertEqual(len(names), len(set(names)))

    def test_path_parameters_match_function_arguments(self):
        for method, path, fn in self.routes:
            args = {a.arg for a in fn.args.args}
            for param in re.findall(r"\{(\w+)(?::\w+)?\}", path):
                self.assertIn(param, args, f"{method} {path}: missing argument {param}")
            self.assertIn("request", args, f"{method} {path}: needs the Request for rate limiting")

    def test_every_route_is_rate_limited_before_doing_work(self):
        for method, path, fn in self.routes:
            body = [n for n in fn.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
            first = body[0]
            self.assertTrue(isinstance(first, ast.Expr) and isinstance(first.value, ast.Await)
                            and isinstance(first.value.value, ast.Call) and getattr(first.value.value.func, "id", "") == "rate_limit",
                            f"{method} {path}: first statement must be rate_limit(...)")

    def test_service_calls_reference_real_methods_with_valid_keywords(self):
        classes = {"repos": RepositoryService, "chat": ChatService}
        checked = 0
        for method, path, fn in self.routes:
            for attr, name, call in service_calls(fn):
                cls = classes[attr]
                self.assertTrue(hasattr(cls, name), f"{attr}.{name} does not exist")
                sig = inspect.signature(getattr(cls, name))
                params = set(sig.parameters)
                for kw in call.keywords:
                    self.assertIn(kw.arg, params, f"{attr}.{name}() has no parameter {kw.arg}")
                required = [p for p, v in sig.parameters.items() if p != "self" and v.default is inspect._empty
                            and v.kind in (v.POSITIONAL_OR_KEYWORD, v.KEYWORD_ONLY)]
                supplied = len(call.args) + len(call.keywords)
                self.assertGreaterEqual(supplied, len(required), f"{attr}.{name}() missing required arguments")
                checked += 1
        self.assertGreaterEqual(checked, 20)

    def test_request_models_bound_user_input(self):
        tree = ast.parse((API / "routers" / "repositories.py").read_text())
        src = ast.get_source_segment((API / "routers" / "repositories.py").read_text(), next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ChatBody"))
        self.assertIn("max_length=4000", src)
        create = ast.get_source_segment((API / "routers" / "repositories.py").read_text(), next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "CreateRepositoryBody"))
        self.assertIn("max_length=300", create)

    def test_main_wiring(self):
        main = (API / "main.py").read_text()
        self.assertIn('prefix="/api/repositories"', main)
        self.assertIn('prefix="/api/config"', main)
        self.assertNotIn("architecture.router", main)
        self.assertIn("build_services", main)
        self.assertIn("allow_origins=get_settings().cors_origins", main)
        self.assertIn("Retry-After", main)
        for mod in re.findall(r"from app\.routers import ([\w, ]+)", main)[0].split(","):
            self.assertTrue((API / "routers" / f"{mod.strip()}.py").exists(), mod)
        self.assertFalse((API / "routers" / "architecture.py").exists())  # legacy router removed
        compile((API / "deps.py").read_text(), "deps.py", "exec")

    def test_demo_webhook_is_opt_in(self):
        src = (API / "routers" / "webhooks.py").read_text()
        self.assertIn("enable_demo_webhook", src)

    def test_chat_uses_streaming_response_with_proxy_safe_headers(self):
        src = (API / "routers" / "repositories.py").read_text()
        self.assertIn("text/event-stream", src)
        self.assertIn("X-Accel-Buffering", src)
        self.assertIn("sse_stream(run.events())", src)


# ----------------------------------------------------------------------------- SQL of the API store
def collect_api_statements():
    log: list = []
    PgApiStore._t = staticmethod(lambda sql: sql)
    st = PgApiStore(lambda: FakeSession(log))
    rid, cid, mid = (str(uuid.uuid4()) for _ in range(3))

    async def go():
        await st.find_repository_by_full_name("a/b")
        await st.create_repository(owner="a", name="b", github_url="https://github.com/a/b", default_branch="main",
                                   description=None, html_url="u", stars=1, size_kb=2, commit_sha="a" * 40, settings={})
        await st.list_repositories()
        await st.delete_repository(rid)
        await st.latest_job(rid)
        await st.list_jobs(rid, 5)
        await st.request_cancel(rid)
        await st.get_file(rid, "a.py")
        await st.file_symbols(rid, "a.py")
        await st.imported_by(rid, "a.py")
        await st.create_conversation(rid, "t")
        await st.get_conversation(rid, cid)
        await st.list_conversations(rid)
        await st.rename_conversation(rid, cid, "x")
        await st.delete_conversation(rid, cid)
        await st.list_messages(cid, 10)
        await st.add_message(cid, "user", "hi")
        await st.update_message(mid, content="c", citations=[], retrieval=[], model="m", latency_ms=1, tokens_in=1,
                                tokens_out=2, status="complete", error=None)
        await st.delete_message(mid)
        await st.touch_conversation(cid, "t")
        await st.get_repository(rid)

    asyncio.run(go())
    return log


def select_lists(flat: str) -> list[tuple[str, str]]:
    """(column list, table) for every SELECT in a statement, including nested sub-selects."""
    out = []
    for m in re.finditer(r"SELECT ", flat):
        depth, i = 0, m.end()
        while i < len(flat):
            ch = flat[i]
            depth += ch == "("
            depth -= ch == ")"
            if depth < 0:
                break
            if depth == 0 and flat.startswith(" FROM ", i):
                tbl = re.match(r"\s*(\w+)", flat[i + 6:])
                if tbl:
                    out.append((flat[m.end():i], tbl.group(1)))
                break
            i += 1
    return out


def split_top(s: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return out + [cur.strip()]


class ApiStoreStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.log = collect_api_statements()
        cls.schema = schema()

    def test_parameters_bind_exactly(self):
        self.assertGreater(len(self.log), 22)
        for sql, params in self.log:
            wanted = set(_PARAM.findall(sql))
            for p in (params if isinstance(params, list) else [params or {}]):
                self.assertEqual(wanted, set(p), f"parameter mismatch: {sql[:150]}")

    def test_tables_and_columns_exist(self):
        checked = 0
        for sql, _ in self.log:
            flat = re.sub(r"\s+", " ", sql)
            aliases = {}
            for tbl, alias in re.findall(r"(?:FROM|JOIN) (\w+)(?: AS)? (\w+)(?= |$|\))", flat):
                if tbl in self.schema and alias.upper() not in ("WHERE", "ON", "LEFT", "ORDER", "SET", "LIMIT"):
                    aliases[alias] = tbl
            for tbl in re.findall(r"(?:FROM|JOIN|INTO|UPDATE) (\w+)", flat):
                if tbl.upper() in ("SELECT", "LATERAL"):
                    continue
                self.assertIn(tbl, self.schema, f"unknown table {tbl}: {flat[:100]}")
            for alias, col in re.findall(r"\b(\w+)\.(\w+)\b", flat):
                if alias in aliases:
                    self.assertIn(col, self.schema[aliases[alias]], f"{aliases[alias]}.{col}")
                    checked += 1
            m = re.match(r"INSERT INTO (\w+) \(([^)]*)\)", flat)
            if m:
                for col in [c.strip() for c in m.group(2).split(",")]:
                    self.assertIn(col, self.schema[m.group(1)], f"{m.group(1)}.{col}")
                    checked += 1
            m = re.match(r"UPDATE (\w+) SET (.*?) WHERE ", flat)
            if m:
                for col in re.findall(r"(?:^|, )(\w+) = ", m.group(2)):
                    self.assertIn(col, self.schema[m.group(1)], f"{m.group(1)}.{col}")
                    checked += 1
            for cols, tbl in select_lists(flat):
                if tbl not in self.schema:
                    continue
                for item in split_top(cols):
                    cast = re.match(r"CAST\((\w+) AS \w+\)", item)
                    plain = re.fullmatch(r"\w+", item)
                    col = cast.group(1) if cast else (item if plain else None)
                    if col and col != "*":
                        self.assertIn(col, self.schema[tbl], f"SELECT {tbl}.{col}")
                        checked += 1
        self.assertGreater(checked, 60)

    def test_message_fields_are_columns(self):
        self.assertLessEqual(MESSAGE_FIELDS, self.schema["messages"])

    def test_conflict_target_exists_and_user_data_stays_in_parameters(self):
        create = next(sql for sql, _ in self.log if "INSERT INTO repositories" in sql)
        self.assertIn("ON CONFLICT (full_name)", create)
        self.assertIn("full_name VARCHAR(512) NOT NULL UNIQUE", (ROOT / "shared/repomind_common/migrations/001_baseline.sql").read_text())
        for sql, _ in self.log:
            self.assertNotIn("a.py", sql)
            self.assertNotIn("a/b", sql)

    def test_conversation_queries_are_scoped_to_the_repository(self):
        for sql, _ in self.log:
            if "FROM conversations" in sql or "UPDATE conversations SET title" in sql or "DELETE FROM conversations" in sql:
                if "WHERE id" in sql:
                    self.assertIn("repository_id = CAST(:rid AS uuid)", sql)  # no cross-repository conversation access


class DevServerParityTests(unittest.TestCase):
    """The browser-test dev server must expose exactly the routes the real FastAPI routers do."""

    def test_dev_server_routes_match_the_routers(self):
        from tests.devserver import ROUTES

        def norm(path: str) -> str:
            return re.sub(r"\{[^}]*\}", "{}", path)

        real = {(m, norm("/api/repositories" + p)) for m, p, _ in parse_routes(API / "routers" / "repositories.py")}
        real.add(("GET", "/api/config"))
        dev = set()
        for method, pattern, _ in ROUTES:
            tpl = re.sub(r"\(\?P<\w+>[^)]*\)", "{}", pattern)
            dev.add((method, tpl))
        self.assertEqual(dev, real)


class StoreParityTests(unittest.TestCase):
    def test_memory_and_pg_stores_expose_the_same_api(self):
        public = lambda c: {n for n, v in inspect.getmembers(c, inspect.isfunction) if not n.startswith("_")}
        self.assertEqual(public(PgApiStore) - public(MemoryApiStore), set(), "Pg methods missing from Memory")
        self.assertEqual(public(MemoryApiStore) - public(PgApiStore), {"add_repository", "flag_cancel"})  # test helpers only
        for name in public(PgApiStore):
            pg = list(inspect.signature(getattr(PgApiStore, name)).parameters)
            mem = list(inspect.signature(getattr(MemoryApiStore, name)).parameters)
            self.assertEqual(pg, mem, f"signature mismatch for {name}")


if __name__ == "__main__":
    unittest.main()
