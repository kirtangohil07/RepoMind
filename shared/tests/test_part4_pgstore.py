"""Static verification of PgIndexStore SQL (no database available): parameters bind, and every
table/column it touches exists in the migrations."""

import asyncio
import re
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.chunker import Chunk
from repomind_common.indexing import store as store_mod
from repomind_common.indexing.models import DepRecord, FileRecord, SymbolRecord
from repomind_common.indexing.store import JOB_FIELDS, REPO_FIELDS, PgIndexStore
from repomind_common.migrate import load_migrations, render, split_sql

_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_]\w*)")
_SKIP = {"unique", "primary", "foreign", "constraint", "check"}


def schema() -> dict[str, set[str]]:
    tables: dict[str, set[str]] = {}
    for m in load_migrations():
        for stmt in split_sql(render(m.sql, 384)):
            flat = re.sub(r"\s+", " ", stmt)
            c = re.match(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+) \((.*)\)$", flat, re.I)
            if c:
                cols = set()
                depth, cur = 0, ""
                for ch in c.group(2):
                    depth += ch == "("
                    depth -= ch == ")"
                    if ch == "," and depth == 0:
                        cols.add(cur.strip().split(" ")[0].lower())
                        cur = ""
                    else:
                        cur += ch
                cols.add(cur.strip().split(" ")[0].lower())
                tables[c.group(1).lower()] = {x for x in cols if x and x not in _SKIP}
            a = re.match(r"ALTER TABLE (\w+) ADD COLUMN (?:IF NOT EXISTS )?(\w+)", flat, re.I)
            if a:
                tables.setdefault(a.group(1).lower(), set()).add(a.group(2).lower())
    return tables


def any_row(**over) -> dict:
    row = {"id": str(uuid.uuid4()), "repository_id": "r", "status": "queued", "path": "a.py", "file_path": "a.py",
           "symbol": None, "symbol_kind": None, "content": "x", "content_hash": "h", "chunk_count": 1,
           "cancel_requested": False, "metadata": {}, "settings": {}, "steps": [], "stats": {}, "imports": [],
           "total": 1, "embedded": 1, "failed": 0, "n": 1}
    row.update(over)
    return row


class FakeResult:
    def mappings(self):
        return self

    def first(self):
        return any_row()

    def one(self):
        return any_row()

    def all(self):
        return [any_row()]


class _Begin:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeSession:
    def __init__(self, log):
        self.log = log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def begin(self):
        return _Begin()

    async def execute(self, stmt, params=None):
        self.log.append((str(stmt), params))
        return FakeResult()


def collect_statements() -> list[tuple[str, object]]:
    log: list = []
    PgIndexStore._t = staticmethod(lambda sql: sql)  # sqlalchemy isn't installed in the sandbox
    st = PgIndexStore(lambda: FakeSession(log))
    rid, jid = str(uuid.uuid4()), str(uuid.uuid4())
    f = FileRecord("a.py", "python", 10, "h", 3, "ast", 0, "api", "x = 1", ["b.py"])
    syms = [SymbolRecord("C", "class", "class C", 1, 5, "C"), SymbolRecord("m", "method", "def m", 2, 3, "C.m", "C", "doc", {"route": {}}),
            SymbolRecord("m", "method", "def m", 4, 5, "C.m", "C")]
    deps = [DepRecord("b.py", "import", 1, True), DepRecord("os", "import", 2, False)]
    chunks = [Chunk("code", 0, 1, 3, "C", "class", "a.py", "python", {"routes": []})]

    async def go():
        await st.get_repository(rid)
        await st.update_repository(rid, index_status="ready", languages={"python": 1}, frameworks=[], analysis={},
                                   architecture={}, settings={}, chunk_count=3, error_message=None, error_code=None,
                                   commit_sha="a" * 40, indexed_commit_sha="a" * 40, description="d", stars=1, size_kb=2,
                                   default_branch="main", html_url="u", github_url="g", file_count=1, symbol_count=2,
                                   last_indexed_at=None)
        await st.create_job(rid, mode="auto", settings={"force": True})
        await st.get_job(jid)
        await st.update_job(jid, status="running", progress=5, current_step="scan", steps=[], stats={}, error=None,
                            error_code=None, started_at=None, finished_at=None, commit_sha="a" * 40, attempt=1)
        await st.is_cancel_requested(jid)
        await st.existing_files(rid)
        await st.save_file(rid, f, syms, deps, chunks)
        await st.delete_files(rid, ["a.py"])
        await st.link_dependencies(rid)
        await st.list_files(rid)
        await st.reset_failed_embeddings(rid)
        await st.pending_embeddings(rid, 10)
        await st.save_embeddings([(str(uuid.uuid4()), [0.1, 0.2])], "m")
        await st.mark_embedding_failed([str(uuid.uuid4())])
        await st.chunk_counts(rid)
        await st.chunks_for_paths(rid, ["a.py"], 5)
        await st.symbol_count(rid)

    asyncio.run(go())
    return log


class PgStoreStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.log = collect_statements()
        cls.schema = schema()

    def test_every_statement_binds_exactly_its_parameters(self):
        self.assertGreater(len(self.log), 18)
        for sql, params in self.log:
            wanted = set(_PARAM.findall(sql))
            for p in (params if isinstance(params, list) else [params or {}]):
                self.assertEqual(wanted, set(p), f"parameter mismatch in: {sql[:140]}")

    def test_statements_only_touch_existing_tables_and_columns(self):
        for sql, _ in self.log:
            flat = re.sub(r"\s+", " ", sql)
            m = re.match(r"INSERT INTO (\w+) \(([^)]*)\)", flat)
            if m:
                self.assertIn(m.group(1), self.schema, flat[:80])
                for col in [c.strip() for c in m.group(2).split(",")]:
                    self.assertIn(col, self.schema[m.group(1)], f"{m.group(1)}.{col}")
            m = re.match(r"UPDATE (\w+)(?: \w+)? SET (.*?) (?:FROM|WHERE) ", flat)
            if m:
                self.assertIn(m.group(1), self.schema, flat[:80])
                for assign in re.findall(r"(?:^|, )(\w+) = ", m.group(2)):
                    self.assertIn(assign, self.schema[m.group(1)], f"{m.group(1)}.{assign}")
            m = re.match(r"SELECT (.*?) FROM (\w+)", flat)
            if m and m.group(2) in self.schema:
                for item in re.split(r",\s*(?![^()]*\))", m.group(1)):
                    item = item.strip()
                    cast = re.match(r"CAST\((\w+) AS \w+\)", item)
                    plain = re.fullmatch(r"\w+", item)
                    col = cast.group(1) if cast else (item if plain else None)
                    if col:
                        self.assertIn(col, self.schema[m.group(2)], f"SELECT {m.group(2)}.{col}")
            m = re.match(r"DELETE FROM (\w+)", flat)
            if m:
                self.assertIn(m.group(1), self.schema)

    def test_dynamic_update_fields_are_real_columns(self):
        self.assertLessEqual(REPO_FIELDS, self.schema["repositories"])
        self.assertLessEqual(JOB_FIELDS, self.schema["index_jobs"])
        self.assertLessEqual(store_mod.REPO_JSON, REPO_FIELDS)
        self.assertLessEqual(store_mod.JOB_JSON, JOB_FIELDS)

    def test_job_conflict_clause_matches_the_partial_unique_index(self):
        create = next(sql for sql, _ in self.log if "INSERT INTO index_jobs" in sql)
        idx = next(m for m in load_migrations() if "uq_index_jobs_active" in m.sql).sql
        predicate = re.search(r"uq_index_jobs_active ON index_jobs\(repository_id\) WHERE (.*?);", idx, re.S).group(1)
        self.assertIn("ON CONFLICT (repository_id) WHERE " + predicate, re.sub(r"\s+", " ", create))

    def test_symbol_parents_are_inserted_before_children_and_ids_are_unique(self):
        sql, params = next((s, p) for s, p in self.log if "INSERT INTO symbols" in s)
        ids = [p["id"] for p in params]
        self.assertEqual(len(ids), len(set(ids)))  # duplicate qualified names get distinct primary keys
        self.assertIsNone(params[0]["parent"])
        self.assertEqual(params[1]["parent"], params[0]["id"])
        self.assertEqual(params[2]["parent"], params[0]["id"])

    def test_user_data_is_never_interpolated_into_sql(self):
        for sql, params in self.log:
            self.assertNotIn("a.py", sql)
            self.assertNotIn("DROP", sql)

    def test_unknown_columns_are_refused_before_reaching_sql(self):
        st = PgIndexStore(lambda: FakeSession([]))
        with self.assertRaises(ValueError):
            asyncio.run(st.update_repository("r", **{"index_status = 'x', evil": 1}))
        with self.assertRaises(ValueError):
            asyncio.run(st.update_job("j", status="x", bogus=1))


if __name__ == "__main__":
    unittest.main()
