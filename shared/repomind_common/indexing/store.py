"""Persistence boundary for the indexing pipeline.

``IndexStore`` is the interface; ``PgIndexStore`` talks to Postgres/pgvector and ``MemoryIndexStore``
is a full in-memory implementation used to test the pipeline end to end without a database.
Embedding progress lives in the data itself (``embedding IS NULL`` = pending, ``embedding_model =
'failed'`` = gave up), which makes embedding resumable after a crash or cancellation.
"""

from __future__ import annotations

import json
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone

from repomind_common.chunker import Chunk, embedding_text_from_parts
from repomind_common.indexing.models import FileRecord, SymbolRecord, DepRecord

FAILED = "failed"
JOB_FIELDS = {"status", "progress", "current_step", "steps", "stats", "error", "error_code", "started_at",
              "finished_at", "commit_sha", "attempt"}
JOB_JSON = {"steps", "stats"}
REPO_FIELDS = {"index_status", "commit_sha", "indexed_commit_sha", "description", "languages", "frameworks", "analysis",
               "architecture", "settings", "chunk_count", "error_message", "error_code", "stars", "size_kb",
               "default_branch", "last_indexed_at", "html_url", "github_url", "file_count", "symbol_count"}
REPO_JSON = {"languages", "frameworks", "analysis", "architecture", "settings"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class IndexStore(ABC):
    @abstractmethod
    async def get_repository(self, repo_id: str) -> dict | None: ...
    @abstractmethod
    async def update_repository(self, repo_id: str, **fields) -> None: ...
    @abstractmethod
    async def create_job(self, repo_id: str, *, mode: str = "auto", settings: dict | None = None) -> tuple[dict, bool]:
        """Create a queued job. If one is already active, return (that job, False)."""
    @abstractmethod
    async def get_job(self, job_id: str) -> dict | None: ...
    @abstractmethod
    async def update_job(self, job_id: str, **fields) -> None: ...
    @abstractmethod
    async def is_cancel_requested(self, job_id: str) -> bool: ...
    @abstractmethod
    async def existing_files(self, repo_id: str) -> dict[str, dict]: ...
    @abstractmethod
    async def save_file(self, repo_id: str, file: FileRecord, symbols: list[SymbolRecord], deps: list[DepRecord],
                        chunks: list[Chunk]) -> str: ...
    @abstractmethod
    async def delete_files(self, repo_id: str, paths: list[str]) -> None: ...
    @abstractmethod
    async def link_dependencies(self, repo_id: str) -> None: ...
    @abstractmethod
    async def list_files(self, repo_id: str) -> list[dict]: ...
    @abstractmethod
    async def reset_failed_embeddings(self, repo_id: str) -> None: ...
    @abstractmethod
    async def pending_embeddings(self, repo_id: str, limit: int) -> list[dict]: ...
    @abstractmethod
    async def save_embeddings(self, items: list[tuple[str, list[float]]], model: str) -> None: ...
    @abstractmethod
    async def mark_embedding_failed(self, ids: list[str]) -> None: ...
    @abstractmethod
    async def chunk_counts(self, repo_id: str) -> dict[str, int]:
        """{"total", "embedded", "failed"}"""
    @abstractmethod
    async def chunks_for_paths(self, repo_id: str, paths: list[str], limit: int) -> list[dict]: ...
    @abstractmethod
    async def symbol_count(self, repo_id: str) -> int: ...


# =============================================================================== memory

class MemoryIndexStore(IndexStore):
    def __init__(self) -> None:
        self.repos: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.files: dict[str, dict[str, dict]] = {}
        self.symbols: dict[str, dict[str, list[SymbolRecord]]] = {}
        self.deps: dict[str, dict[str, list[DepRecord]]] = {}
        self.chunks: dict[str, dict[str, dict]] = {}
        self.job_updates: list[dict] = []

    # helpers for tests
    def add_repository(self, **fields) -> str:
        rid = fields.pop("id", None) or str(uuid.uuid4())
        self.repos[rid] = {"id": rid, "index_status": "pending", "settings": {}, "analysis": {}, "architecture": {},
                           "languages": {}, "frameworks": [], "metadata": {}, "indexed_commit_sha": None,
                           "commit_sha": None, "default_branch": "main", **fields}
        return rid

    def flag_cancel(self, job_id: str) -> None:
        self.jobs[job_id]["cancel_requested"] = True

    async def get_repository(self, repo_id):
        r = self.repos.get(repo_id)
        return json.loads(json.dumps(r, default=str)) if r else None

    async def update_repository(self, repo_id, **fields):
        bad = set(fields) - REPO_FIELDS
        if bad:
            raise ValueError(f"unknown repository fields: {bad}")
        self.repos[repo_id].update(fields)

    async def create_job(self, repo_id, *, mode="auto", settings=None):
        for j in self.jobs.values():
            if j["repository_id"] == repo_id and j["status"] in ("queued", "running"):
                return dict(j), False
        jid = str(uuid.uuid4())
        job = {"id": jid, "repository_id": repo_id, "status": "queued", "mode": mode, "progress": 0,
               "current_step": None, "steps": [], "stats": {}, "settings": settings or {}, "error": None,
               "error_code": None, "cancel_requested": False, "attempt": 0, "commit_sha": None}
        self.jobs[jid] = job
        await self.update_repository(repo_id, index_status="queued")
        return dict(job), True

    async def get_job(self, job_id):
        j = self.jobs.get(job_id)
        return json.loads(json.dumps(j, default=str)) if j else None

    async def update_job(self, job_id, **fields):
        bad = set(fields) - JOB_FIELDS
        if bad:
            raise ValueError(f"unknown job fields: {bad}")
        self.jobs[job_id].update(json.loads(json.dumps(fields, default=str)))
        self.job_updates.append({"job_id": job_id, **json.loads(json.dumps(fields, default=str))})

    async def is_cancel_requested(self, job_id):
        return bool(self.jobs[job_id].get("cancel_requested"))

    async def existing_files(self, repo_id):
        return {p: {"id": f["id"], "content_hash": f["content_hash"], "chunk_count": f["chunk_count"]}
                for p, f in self.files.get(repo_id, {}).items()}

    async def save_file(self, repo_id, file, symbols, deps, chunks):
        await self.delete_files(repo_id, [file.path])
        fid = str(uuid.uuid4())
        self.files.setdefault(repo_id, {})[file.path] = {
            "id": fid, "path": file.path, "language": file.language, "content_hash": file.content_hash,
            "line_count": file.line_count, "size_bytes": file.size_bytes, "role": file.role, "parser": file.parser,
            "secret_count": file.secret_count, "content": file.content, "imports": list(file.imports),
            "chunk_count": len(chunks), "is_source": file.is_source}
        self.symbols.setdefault(repo_id, {})[file.path] = list(symbols)
        self.deps.setdefault(repo_id, {})[file.path] = list(deps)
        store = self.chunks.setdefault(repo_id, {})
        for c in chunks:
            store[str(uuid.uuid4())] = {
                "file_path": file.path, "chunk_index": c.chunk_index, "content": c.content, "symbol": c.symbol,
                "symbol_kind": c.symbol_kind, "start_line": c.start_line, "end_line": c.end_line,
                "language": c.language, "metadata": dict(c.metadata), "content_hash": c.content_hash,
                "search_text": c.search_text(), "embedding": None, "embedding_model": None}
        return fid

    async def delete_files(self, repo_id, paths):
        for p in paths:
            self.files.get(repo_id, {}).pop(p, None)
            self.symbols.get(repo_id, {}).pop(p, None)
            self.deps.get(repo_id, {}).pop(p, None)
        gone = set(paths)
        chunks = self.chunks.get(repo_id, {})
        for cid in [c for c, v in chunks.items() if v["file_path"] in gone]:
            del chunks[cid]

    async def link_dependencies(self, repo_id):
        return None

    async def list_files(self, repo_id):
        return [dict(f) for f in sorted(self.files.get(repo_id, {}).values(), key=lambda f: f["path"])]

    async def reset_failed_embeddings(self, repo_id):
        for c in self.chunks.get(repo_id, {}).values():
            if c["embedding_model"] == FAILED:
                c["embedding_model"] = None

    async def pending_embeddings(self, repo_id, limit):
        rows = [(c["file_path"], c["chunk_index"], cid, c) for cid, c in self.chunks.get(repo_id, {}).items()
                if c["embedding"] is None and c["embedding_model"] != FAILED]
        rows.sort(key=lambda t: (t[0], t[1]))
        return [{"id": cid, "text": embedding_text_from_parts(c["file_path"], c["symbol"], c["symbol_kind"],
                                                              c["metadata"], c["content"])}
                for _, _, cid, c in rows[:limit]]

    def _find(self, cid):
        for chunks in self.chunks.values():
            if cid in chunks:
                return chunks[cid]
        raise KeyError(cid)

    async def save_embeddings(self, items, model):
        for cid, vec in items:
            c = self._find(cid)
            c["embedding"], c["embedding_model"] = vec, model

    async def mark_embedding_failed(self, ids):
        for cid in ids:
            self._find(cid)["embedding_model"] = FAILED

    async def chunk_counts(self, repo_id):
        cs = list(self.chunks.get(repo_id, {}).values())
        return {"total": len(cs), "embedded": sum(c["embedding"] is not None for c in cs),
                "failed": sum(c["embedding_model"] == FAILED for c in cs)}

    async def chunks_for_paths(self, repo_id, paths, limit):
        out = [{"file_path": c["file_path"], "start_line": c["start_line"], "end_line": c["end_line"],
                "symbol": c["symbol"], "symbol_kind": c["symbol_kind"], "content": c["content"]}
               for c in self.chunks.get(repo_id, {}).values() if c["file_path"] in set(paths)]
        out.sort(key=lambda c: (paths.index(c["file_path"]), c["start_line"]))
        return out[:limit]

    async def symbol_count(self, repo_id):
        return sum(len(v) for v in self.symbols.get(repo_id, {}).values())


# =============================================================================== postgres

def _j(value) -> str:
    return json.dumps(value, default=str)


class PgIndexStore(IndexStore):
    """SQLAlchemy async implementation. ``session_factory`` is an ``async_sessionmaker``."""

    def __init__(self, session_factory):
        self._sf = session_factory

    @staticmethod
    def _t(sql: str):
        from sqlalchemy import text
        return text(sql)

    async def _run(self, sql: str, params=None):
        async with self._sf() as s:
            async with s.begin():
                return await s.execute(self._t(sql), params or {})

    async def _run_rows(self, sql: str, params=None) -> list[dict]:
        """Execute inside a transaction and return rows (for INSERT/UPDATE ... RETURNING)."""
        async with self._sf() as s:
            async with s.begin():
                res = await s.execute(self._t(sql), params or {})
                return [dict(r) for r in res.mappings().all()]

    async def _rows(self, sql: str, params=None) -> list[dict]:
        async with self._sf() as s:
            res = await s.execute(self._t(sql), params or {})
            return [dict(r) for r in res.mappings().all()]

    @staticmethod
    def _set_clause(fields: dict, allowed: set[str], json_cols: set[str]) -> tuple[str, dict]:
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown fields: {sorted(bad)}")
        parts, params = [], {}
        for k, v in fields.items():
            if k in json_cols:
                parts.append(f"{k} = CAST(:{k} AS jsonb)")
                params[k] = _j(v)
            else:
                parts.append(f"{k} = :{k}")
                params[k] = v
        return ", ".join(parts), params

    # ---- repositories / jobs
    async def get_repository(self, repo_id):
        rows = await self._rows(
            "SELECT CAST(id AS text) AS id, owner, name, full_name, clone_url, default_branch, index_status, "
            "commit_sha, indexed_commit_sha, github_url, html_url, description, stars, size_kb, languages, frameworks, "
            "analysis, architecture, settings, metadata, chunk_count, file_count, symbol_count, last_indexed_at, "
            "error_message, error_code, created_at, updated_at FROM repositories WHERE id = CAST(:id AS uuid)",
            {"id": repo_id})
        return rows[0] if rows else None

    async def update_repository(self, repo_id, **fields):
        if not fields:
            return
        clause, params = self._set_clause(fields, REPO_FIELDS, REPO_JSON)
        await self._run(f"UPDATE repositories SET {clause}, updated_at = NOW() WHERE id = CAST(:rid AS uuid)",
                        {**params, "rid": repo_id})

    async def create_job(self, repo_id, *, mode="auto", settings=None):
        async with self._sf() as s:
            async with s.begin():
                res = await s.execute(self._t(
                    "INSERT INTO index_jobs (repository_id, mode, settings, status) "
                    "VALUES (CAST(:rid AS uuid), :mode, CAST(:settings AS jsonb), 'queued') "
                    "ON CONFLICT (repository_id) WHERE status IN ('queued', 'running') DO NOTHING "
                    "RETURNING CAST(id AS text) AS id"), {"rid": repo_id, "mode": mode, "settings": _j(settings or {})})
                row = res.mappings().first()
                if row:
                    await s.execute(self._t(
                        "UPDATE repositories SET index_status = 'queued', error_message = NULL, error_code = NULL, "
                        "updated_at = NOW() WHERE id = CAST(:rid AS uuid)"), {"rid": repo_id})
                    return await self._get_job_in(s, row["id"]), True
                res = await s.execute(self._t(
                    "SELECT CAST(id AS text) AS id FROM index_jobs WHERE repository_id = CAST(:rid AS uuid) "
                    "AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1"), {"rid": repo_id})
                return await self._get_job_in(s, res.mappings().one()["id"]), False

    async def _get_job_in(self, session, job_id: str) -> dict:
        res = await session.execute(self._t(
            "SELECT CAST(id AS text) AS id, CAST(repository_id AS text) AS repository_id, status, mode, progress, "
            "current_step, steps, stats, settings, error, error_code, cancel_requested, attempt, commit_sha, "
            "created_at, started_at, finished_at FROM index_jobs WHERE id = CAST(:id AS uuid)"), {"id": job_id})
        return dict(res.mappings().one())

    async def get_job(self, job_id):
        rows = await self._rows(
            "SELECT CAST(id AS text) AS id, CAST(repository_id AS text) AS repository_id, status, mode, progress, "
            "current_step, steps, stats, settings, error, error_code, cancel_requested, attempt, commit_sha, "
            "created_at, started_at, finished_at FROM index_jobs WHERE id = CAST(:id AS uuid)", {"id": job_id})
        return rows[0] if rows else None

    async def update_job(self, job_id, **fields):
        if not fields:
            return
        clause, params = self._set_clause(fields, JOB_FIELDS, JOB_JSON)
        await self._run(f"UPDATE index_jobs SET {clause}, updated_at = NOW() WHERE id = CAST(:jid AS uuid)",
                        {**params, "jid": job_id})

    async def is_cancel_requested(self, job_id):
        rows = await self._rows("SELECT cancel_requested FROM index_jobs WHERE id = CAST(:id AS uuid)", {"id": job_id})
        return bool(rows and rows[0]["cancel_requested"])

    # ---- files
    async def existing_files(self, repo_id):
        rows = await self._rows(
            "SELECT CAST(id AS text) AS id, path, content_hash, chunk_count FROM source_files "
            "WHERE repository_id = CAST(:rid AS uuid)", {"rid": repo_id})
        return {r["path"]: {"id": r["id"], "content_hash": r["content_hash"], "chunk_count": r["chunk_count"] or 0}
                for r in rows}

    async def save_file(self, repo_id, file, symbols, deps, chunks):
        fid = str(uuid.uuid4())
        async with self._sf() as s:
            async with s.begin():
                await s.execute(self._t("DELETE FROM source_files WHERE repository_id = CAST(:rid AS uuid) AND path = :path"),
                                {"rid": repo_id, "path": file.path})  # cascades symbols / chunks / dependencies
                await s.execute(self._t(
                    "INSERT INTO source_files (id, repository_id, path, language, content_hash, line_count, chunk_count, "
                    "size_bytes, content, is_source, parser, secret_count, imports, role) VALUES "
                    "(CAST(:id AS uuid), CAST(:rid AS uuid), :path, :language, :hash, :lines, :chunks, :size, :content, "
                    ":is_source, :parser, :secrets, CAST(:imports AS jsonb), :role)"),
                    {"id": fid, "rid": repo_id, "path": file.path, "language": file.language, "hash": file.content_hash,
                     "lines": file.line_count, "chunks": len(chunks), "size": file.size_bytes, "content": file.content,
                     "is_source": file.is_source, "parser": file.parser, "secrets": file.secret_count,
                     "imports": _j(file.imports), "role": file.role})
                if symbols:
                    sym_ids = [str(uuid.uuid4()) for _ in symbols]  # unique per symbol (qualified names can repeat)
                    first_index: dict[str, int] = {}
                    for i, sym in enumerate(symbols):
                        first_index.setdefault(sym.qualified_name, i)
                    await s.execute(self._t(
                        "INSERT INTO symbols (id, repository_id, file_id, name, kind, signature, start_line, end_line, "
                        "parent_symbol_id, metadata, qualified_name, doc) VALUES (CAST(:id AS uuid), CAST(:rid AS uuid), "
                        "CAST(:fid AS uuid), :name, :kind, :sig, :start, :end, CAST(:parent AS uuid), "
                        "CAST(:meta AS jsonb), :qname, :doc)"),
                        [{"id": sym_ids[i], "rid": repo_id, "fid": fid, "name": sym.name[:500],
                          "kind": sym.kind[:50], "sig": sym.signature, "start": sym.start_line, "end": sym.end_line,
                          # a parent must already be inserted (rows run in order), so only earlier symbols qualify
                          "parent": (sym_ids[first_index[sym.parent]]
                                     if sym.parent in first_index and first_index[sym.parent] < i else None),
                          "meta": _j(sym.meta), "qname": sym.qualified_name, "doc": sym.doc}
                         for i, sym in enumerate(symbols)])
                if deps:
                    await s.execute(self._t(
                        "INSERT INTO dependencies (id, repository_id, source_file_id, dependency_type, target_name, line, "
                        "internal) VALUES (uuid_generate_v4(), CAST(:rid AS uuid), CAST(:fid AS uuid), :dtype, :target, "
                        ":line, :internal)"),
                        [{"rid": repo_id, "fid": fid, "dtype": d.dependency_type[:50], "target": d.target_name[:1000],
                          "line": d.line, "internal": d.internal} for d in deps])
                if chunks:
                    await s.execute(self._t(
                        "INSERT INTO code_chunks (id, repository_id, file_id, file_path, language, chunk_index, content, "
                        "content_hash, symbol, symbol_kind, start_line, end_line, search_text, metadata) VALUES "
                        "(uuid_generate_v4(), CAST(:rid AS uuid), CAST(:fid AS uuid), :path, :language, :idx, :content, "
                        ":hash, :symbol, :kind, :start, :end, :search, CAST(:meta AS jsonb))"),
                        [{"rid": repo_id, "fid": fid, "path": file.path, "language": c.language, "idx": c.chunk_index,
                          "content": c.content, "hash": c.content_hash, "symbol": c.symbol, "kind": c.symbol_kind,
                          "start": c.start_line, "end": c.end_line, "search": c.search_text(), "meta": _j(c.metadata)}
                         for c in chunks])
        return fid

    async def delete_files(self, repo_id, paths):
        if paths:
            await self._run("DELETE FROM source_files WHERE repository_id = CAST(:rid AS uuid) AND path = ANY(:paths)",
                            {"rid": repo_id, "paths": list(paths)})

    async def link_dependencies(self, repo_id):
        await self._run(
            "UPDATE dependencies d SET target_file_id = sf.id FROM source_files sf "
            "WHERE d.repository_id = CAST(:rid AS uuid) AND d.internal AND d.target_file_id IS NULL "
            "AND sf.repository_id = d.repository_id AND sf.path = d.target_name", {"rid": repo_id})

    async def list_files(self, repo_id):
        return await self._rows(
            "SELECT path, language, role, imports, line_count, size_bytes, parser, secret_count, chunk_count "
            "FROM source_files WHERE repository_id = CAST(:rid AS uuid) ORDER BY path", {"rid": repo_id})

    # ---- embeddings
    async def reset_failed_embeddings(self, repo_id):
        await self._run("UPDATE code_chunks SET embedding_model = NULL WHERE repository_id = CAST(:rid AS uuid) "
                        "AND embedding_model = 'failed'", {"rid": repo_id})

    async def pending_embeddings(self, repo_id, limit):
        rows = await self._rows(
            "SELECT CAST(id AS text) AS id, file_path, symbol, symbol_kind, metadata, content FROM code_chunks "
            "WHERE repository_id = CAST(:rid AS uuid) AND embedding IS NULL AND embedding_model IS NULL "
            "ORDER BY file_path, chunk_index LIMIT :n", {"rid": repo_id, "n": limit})
        return [{"id": r["id"], "text": embedding_text_from_parts(r["file_path"], r["symbol"], r["symbol_kind"],
                                                                  r["metadata"], r["content"])} for r in rows]

    async def save_embeddings(self, items, model):
        if not items:
            return
        await self._run(
            "UPDATE code_chunks SET embedding = CAST(:emb AS vector), embedding_model = :model WHERE id = CAST(:id AS uuid)",
            [{"id": cid, "emb": "[" + ",".join(f"{x:.6g}" for x in vec) + "]", "model": model} for cid, vec in items])

    async def mark_embedding_failed(self, ids):
        if ids:
            await self._run("UPDATE code_chunks SET embedding_model = 'failed' WHERE id = ANY(CAST(:ids AS uuid[]))",
                            {"ids": list(ids)})

    async def chunk_counts(self, repo_id):
        r = (await self._rows(
            "SELECT COUNT(*) AS total, COUNT(embedding) AS embedded, "
            "COUNT(*) FILTER (WHERE embedding_model = 'failed') AS failed FROM code_chunks "
            "WHERE repository_id = CAST(:rid AS uuid)", {"rid": repo_id}))[0]
        return {"total": int(r["total"]), "embedded": int(r["embedded"]), "failed": int(r["failed"])}

    async def chunks_for_paths(self, repo_id, paths, limit):
        return await self._rows(
            "SELECT file_path, start_line, end_line, symbol, symbol_kind, content FROM code_chunks "
            "WHERE repository_id = CAST(:rid AS uuid) AND file_path = ANY(:paths) ORDER BY file_path, chunk_index LIMIT :n",
            {"rid": repo_id, "paths": list(paths), "n": limit})

    async def symbol_count(self, repo_id):
        r = await self._rows("SELECT COUNT(*) AS n FROM symbols WHERE repository_id = CAST(:rid AS uuid)", {"rid": repo_id})
        return int(r[0]["n"])
