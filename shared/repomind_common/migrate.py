"""Versioned SQL migrations.

* Files live in ``repomind_common/migrations/NNN_name.sql`` and are applied in order, once.
* Each migration runs in one transaction guarded by a Postgres advisory lock, so the API and
  worker can start simultaneously without racing.
* Applied migrations are checksummed; editing one after the fact is an error.
* ``{{EMBEDDING_DIM}}`` is substituted from configuration. If the configured dimension later
  differs from the database column, the embedding column is rebuilt and repositories are marked
  ``stale`` so they get re-indexed (vectors of different sizes cannot be mixed).

CLI:  python -m repomind_common.migrate [status]
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from repomind_common.config import get_settings

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
LOCK_KEY = 727_274_001
_FILE_RE = re.compile(r"^(\d{3,})_([a-z0-9_]+)\.sql$")

VECTOR_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON code_chunks USING hnsw (embedding vector_cosine_ops)"
)


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode()).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    found: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        m = _FILE_RE.match(path.name)
        if not m:
            raise MigrationError(f"Bad migration filename: {path.name} (expected NNN_name.sql)")
        found.append(Migration(int(m.group(1)), m.group(2), path.read_text(encoding="utf-8")))
    versions = [m.version for m in found]
    if len(set(versions)) != len(versions):
        raise MigrationError("Duplicate migration version numbers.")
    if versions and versions != list(range(versions[0], versions[0] + len(versions))):
        raise MigrationError(f"Migration versions must be contiguous, got {versions}.")
    return found


def render(sql: str, embedding_dim: int) -> str:
    if not isinstance(embedding_dim, int) or not 2 <= embedding_dim <= 16000:
        raise MigrationError(f"EMBEDDING_DIM must be an integer between 2 and 16000, got {embedding_dim!r}.")
    return sql.replace("{{EMBEDDING_DIM}}", str(embedding_dim))


def split_sql(sql: str) -> list[str]:
    """Split into statements on ';' while respecting comments, quotes and $$ dollar quoting."""
    stmts: list[str] = []
    buf: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        c = sql[i]
        two = sql[i:i + 2]
        if two == "--":
            j = sql.find("\n", i)
            j = n if j == -1 else j
            i = j  # drop comment text, keep newline handling below
            continue
        if two == "/*":
            j = sql.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if c == "'":
            j = i + 1
            while j < n:
                if sql[j] == "'":
                    if sql[j + 1:j + 2] == "'":
                        j += 2
                        continue
                    break
                j += 1
            buf.append(sql[i:j + 1])
            i = j + 1
            continue
        if c == "$":
            m = re.match(r"\$[A-Za-z_]*\$", sql[i:])
            if m:
                tag = m.group(0)
                j = sql.find(tag, i + len(tag))
                j = n if j == -1 else j + len(tag)
                buf.append(sql[i:j])
                i = j
                continue
        if c == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(c)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


async def _scalar(conn, sql: str, params: tuple | None = None):
    result = await conn.exec_driver_sql(sql, params) if params else await conn.exec_driver_sql(sql)
    row = result.fetchone()
    return row[0] if row else None


async def run_migrations(engine, *, embedding_dim: int | None = None, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations. Returns the names applied by this call."""
    dim = embedding_dim or get_settings().embedding_dim
    migrations = load_migrations(directory)
    applied: list[str] = []
    for mig in migrations:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(f"SELECT pg_advisory_xact_lock({LOCK_KEY})")
            await conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INT PRIMARY KEY, name TEXT NOT NULL, checksum VARCHAR(64) NOT NULL, "
                "applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())")
            existing = await _scalar(conn, f"SELECT checksum FROM schema_migrations WHERE version = {int(mig.version)}")
            if existing is not None:
                if existing != mig.checksum:
                    raise MigrationError(
                        f"Migration {mig.version:03d}_{mig.name} was modified after being applied. "
                        "Add a new migration instead of editing an old one.")
                continue
            for stmt in split_sql(render(mig.sql, dim)):
                try:
                    await conn.exec_driver_sql(stmt)
                except Exception as exc:
                    raise MigrationError(f"Migration {mig.version:03d}_{mig.name} failed on: {stmt[:120]!r}: {exc}") from exc
            await conn.exec_driver_sql(
                f"INSERT INTO schema_migrations (version, name, checksum) VALUES ({int(mig.version)}, '{mig.name}', '{mig.checksum}')")
            applied.append(f"{mig.version:03d}_{mig.name}")
            logger.info("Applied migration %03d_%s", mig.version, mig.name)
    await ensure_embedding_dimension(engine, dim)
    return applied


async def ensure_embedding_dimension(engine, dim: int) -> bool:
    """Rebuild ``code_chunks.embedding`` if its dimension no longer matches EMBEDDING_DIM."""
    async with engine.begin() as conn:
        await conn.exec_driver_sql(f"SELECT pg_advisory_xact_lock({LOCK_KEY})")
        current = await _scalar(
            conn, "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'code_chunks'::regclass "
                  "AND attname = 'embedding' AND NOT attisdropped")
        if current is None or int(current) == dim:
            return False
        logger.warning("Embedding dimension changed %s -> %s: rebuilding vectors, repositories need re-indexing", current, dim)
        await conn.exec_driver_sql("DROP INDEX IF EXISTS idx_chunks_embedding")
        await conn.exec_driver_sql("ALTER TABLE code_chunks DROP COLUMN embedding")
        await conn.exec_driver_sql(f"ALTER TABLE code_chunks ADD COLUMN embedding vector({int(dim)})")
        await conn.exec_driver_sql("UPDATE code_chunks SET embedding_model = NULL")
        await conn.exec_driver_sql(
            "UPDATE repositories SET index_status = 'stale' WHERE index_status IN ('ready', 'indexed')")
        if dim <= 2000:
            try:
                await conn.exec_driver_sql(VECTOR_INDEX_SQL)
            except Exception:  # pgvector without HNSW: sequential scan still works
                logger.warning("HNSW index unavailable; using sequential vector scan")
        return True


async def run_with_retry(engine, *, attempts: int = 8, delay: float = 2.0, **kw) -> list[str]:
    """Wait for the database to accept connections, then migrate."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            return await run_migrations(engine, **kw)
        except MigrationError:
            raise
        except Exception as exc:  # connection refused while Postgres boots
            last = exc
            url = getattr(engine, "url", None)  # host/db only: never log the password
            logger.warning("Database not ready (%s) at host=%r db=%r; retry %d/%d", type(exc).__name__,
                           getattr(url, "host", None), getattr(url, "database", None), i + 1, attempts)
            await asyncio.sleep(delay * (i + 1) ** 0.5)
    raise MigrationError(f"Database unavailable after {attempts} attempts: {last}")


def run_migrations_sync(database_url: str | None = None, **kw) -> list[str]:
    """Blocking helper for worker processes."""
    from sqlalchemy.ext.asyncio import create_async_engine

    async def _go() -> list[str]:
        engine = create_async_engine(database_url or get_settings().database_url)
        try:
            return await run_with_retry(engine, **kw)
        finally:
            await engine.dispose()

    return asyncio.run(_go())


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if argv[:1] == ["status"]:
        for m in load_migrations():
            print(f"{m.version:03d}_{m.name}  {m.checksum[:12]}")
        return 0
    applied = run_migrations_sync()
    print("Applied: " + (", ".join(applied) if applied else "nothing (up to date)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
