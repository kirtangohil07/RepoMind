import re
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common import migrate
from repomind_common.migrate import MigrationError, load_migrations, render, run_migrations, split_sql


class SplitSqlTests(unittest.TestCase):
    def test_basic_and_comments(self):
        sql = "-- a comment; with semicolon\nSELECT 1; /* block; comment */ SELECT 2;\n\nSELECT 3"
        self.assertEqual(split_sql(sql), ["SELECT 1", "SELECT 2", "SELECT 3"])

    def test_strings_with_semicolons_and_escaped_quotes(self):
        self.assertEqual(split_sql("INSERT INTO t VALUES ('a;b', 'it''s; ok'); SELECT 1;"),
                         ["INSERT INTO t VALUES ('a;b', 'it''s; ok')", "SELECT 1"])

    def test_dollar_quoted_blocks_stay_whole(self):
        sql = "DO $$ BEGIN IF 1 = 1 THEN PERFORM 1; END IF; -- inner; comment\nEND $$;\nSELECT 2;"
        out = split_sql(sql)
        self.assertEqual(len(out), 2)
        self.assertTrue(out[0].startswith("DO $$") and out[0].endswith("$$"))
        self.assertIn("PERFORM 1;", out[0])
        tagged = split_sql("CREATE FUNCTION f() RETURNS int AS $body$ SELECT 1; $body$ LANGUAGE sql; SELECT 3;")
        self.assertEqual(len(tagged), 2)


class MigrationFilesTests(unittest.TestCase):
    def setUp(self):
        self.migs = load_migrations()

    def test_versions_contiguous_and_named(self):
        self.assertEqual([m.version for m in self.migs], list(range(1, len(self.migs) + 1)))
        self.assertGreaterEqual(len(self.migs), 2)

    def test_render_dimension(self):
        sql = [m for m in self.migs if "{{EMBEDDING_DIM}}" in m.sql][0].sql
        self.assertIn("vector(768)", render(sql, 768))
        self.assertNotIn("{{", render(sql, 768))
        for bad in (0, 1, 99999, "384", None, 3.5):
            with self.assertRaises(MigrationError):
                render(sql, bad)  # type: ignore[arg-type]

    def test_every_statement_is_idempotent_and_non_destructive(self):
        for m in self.migs:
            for stmt in split_sql(render(m.sql, 384)):
                head = re.sub(r"\s+", " ", stmt).upper()
                if head.startswith("CREATE TABLE"):
                    self.assertIn("IF NOT EXISTS", head, stmt[:80])
                if head.startswith(("CREATE INDEX", "CREATE UNIQUE INDEX")):
                    self.assertIn("IF NOT EXISTS", head, stmt[:80])
                if head.startswith("ALTER TABLE") and "ADD COLUMN" in head:
                    self.assertIn("IF NOT EXISTS", head, stmt[:80])
                self.assertNotRegex(head, r"^DROP (TABLE|COLUMN|SCHEMA)", stmt[:80])
                self.assertNotRegex(head, r"^TRUNCATE")

    def test_required_tables_exist(self):
        all_sql = " ".join(m.sql for m in self.migs).lower()
        for table in ("repositories", "source_files", "code_chunks", "conversations", "messages", "index_jobs", "symbols"):
            self.assertRegex(all_sql, rf"create table if not exists {table}\b")
        self.assertIn("uq_index_jobs_active", all_sql)  # one active job per repository
        self.assertIn("using gin (tsv)", all_sql)       # keyword search index
        self.assertIn("hnsw", all_sql)                  # vector index

    def test_bad_directory_contents(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "001_a.sql").write_text("SELECT 1;")
            (Path(d) / "003_c.sql").write_text("SELECT 1;")
            with self.assertRaises(MigrationError):
                load_migrations(Path(d))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "init.sql").write_text("SELECT 1;")
            with self.assertRaises(MigrationError):
                load_migrations(Path(d))


class _Result:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class FakeDB:
    """Just enough of an async SQLAlchemy engine to observe the migration runner."""

    def __init__(self, embedding_typmod=None):
        self.log: list[str] = []
        self.applied: dict[int, str] = {}
        self.typmod = embedding_typmod
        self.fail_on: str | None = None

    @asynccontextmanager
    async def begin(self):
        db = self

        class Conn:
            async def exec_driver_sql(self, sql, params=None):
                db.log.append(sql)
                if db.fail_on and db.fail_on in sql:
                    raise RuntimeError("boom")
                m = re.search(r"SELECT checksum FROM schema_migrations WHERE version = (\d+)", sql)
                if m:
                    c = db.applied.get(int(m.group(1)))
                    return _Result((c,) if c else None)
                m = re.search(r"INSERT INTO schema_migrations .*VALUES \((\d+), '[^']+', '([0-9a-f]+)'\)", sql)
                if m:
                    db.applied[int(m.group(1))] = m.group(2)
                if "atttypmod" in sql:
                    return _Result((db.typmod,) if db.typmod is not None else None)
                return _Result(None)

        yield Conn()


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_applies_in_order_then_is_idempotent(self):
        db = FakeDB()
        applied = await run_migrations(db, embedding_dim=384)
        self.assertEqual(applied, ["001_baseline", "002_repository_intelligence", "003_users", "004_ownership"])
        self.assertTrue(any("vector(384)" in s for s in db.log))
        self.assertFalse(any("{{" in s for s in db.log))
        self.assertTrue(db.log[0].startswith("SELECT pg_advisory_xact_lock"))  # lock before anything else
        before = len(db.log)
        self.assertEqual(await run_migrations(db, embedding_dim=384), [])
        again = db.log[before:]
        self.assertFalse(any(s.startswith(("CREATE TABLE IF NOT EXISTS repositories", "ALTER TABLE")) for s in again))

    async def test_modified_applied_migration_is_rejected(self):
        db = FakeDB()
        await run_migrations(db, embedding_dim=384)
        db.applied[1] = "0" * 64
        with self.assertRaises(MigrationError) as ctx:
            await run_migrations(db, embedding_dim=384)
        self.assertIn("modified after being applied", str(ctx.exception))

    async def test_failing_statement_is_reported_with_context(self):
        db = FakeDB()
        db.fail_on = "CREATE TABLE IF NOT EXISTS code_chunks"
        with self.assertRaises(MigrationError) as ctx:
            await run_migrations(db, embedding_dim=384)
        self.assertIn("002_repository_intelligence", str(ctx.exception))
        self.assertNotIn(2, db.applied)  # failed migration is not recorded

    async def test_dimension_change_rebuilds_vectors_and_marks_repos_stale(self):
        db = FakeDB(embedding_typmod=384)
        await run_migrations(db, embedding_dim=768)
        sql = " | ".join(db.log)
        self.assertIn("ALTER TABLE code_chunks DROP COLUMN embedding", sql)
        self.assertIn("ADD COLUMN embedding vector(768)", sql)
        self.assertIn("SET index_status = 'stale'", sql)
        self.assertIn("idx_chunks_embedding", sql)

    async def test_same_dimension_leaves_vectors_alone(self):
        db = FakeDB(embedding_typmod=384)
        await run_migrations(db, embedding_dim=384)
        self.assertNotIn("DROP COLUMN embedding", " ".join(db.log))

    async def test_large_dimension_skips_hnsw_on_rebuild(self):
        db = FakeDB(embedding_typmod=384)
        await run_migrations(db, embedding_dim=3072)
        rebuilt = [s for s in db.log if s.startswith("CREATE INDEX IF NOT EXISTS idx_chunks_embedding")]
        self.assertEqual(rebuilt, [])

    async def test_retry_gives_up_with_clear_error(self):
        class Dead:
            def begin(self):
                raise ConnectionRefusedError("down")

        async def no_sleep(_):
            return None

        real = migrate.asyncio.sleep
        migrate.asyncio.sleep = no_sleep
        try:
            with self.assertRaises(MigrationError) as ctx:
                await migrate.run_with_retry(Dead(), attempts=3, embedding_dim=384)
        finally:
            migrate.asyncio.sleep = real
        self.assertIn("unavailable after 3 attempts", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
