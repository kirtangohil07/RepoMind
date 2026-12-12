"""Data access for the API: repositories, files, jobs and chat. Extends the pipeline stores."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

from repomind_common.indexing.store import MemoryIndexStore, PgIndexStore, _j

MESSAGE_FIELDS = {"content", "citations", "retrieval", "model", "latency_ms", "tokens_in", "tokens_out", "status", "error"}
MESSAGE_JSON = {"citations", "retrieval"}
JOB_COLS = ("CAST(id AS text) AS id, CAST(repository_id AS text) AS repository_id, status, mode, progress, current_step, "
            "steps, stats, settings, error, error_code, cancel_requested, attempt, commit_sha, created_at, started_at, "
            "finished_at")
MESSAGE_COLS = ("CAST(id AS text) AS id, role, content, citations, retrieval, model, latency_ms, tokens_in, tokens_out, "
                "status, error, created_at")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================== memory

class MemoryApiStore(MemoryIndexStore):
    def __init__(self) -> None:
        super().__init__()
        self.conversations: dict[str, dict] = {}
        self.messages: dict[str, list[dict]] = {}
        self.members: set[tuple[str, str]] = set()  # (repository_id, user_id)
        self._tick = 0

    def _stamp(self) -> str:
        self._tick += 1
        return f"2026-01-01T00:{self._tick // 60:02d}:{self._tick % 60:02d}+00:00"

    # ---- repositories
    async def find_repository_by_full_name(self, full_name):
        for r in self.repos.values():
            if r.get("full_name", "").lower() == full_name.lower():
                return await self.get_repository(r["id"])
        return None

    async def create_repository(self, *, owner, name, github_url, default_branch, description, html_url, stars,
                                size_kb, commit_sha, settings):
        existing = await self.find_repository_by_full_name(f"{owner}/{name}")
        if existing:
            return existing, False
        rid = self.add_repository(owner=owner, name=name, full_name=f"{owner}/{name}", github_url=github_url,
                                  clone_url=github_url + ".git", default_branch=default_branch, description=description,
                                  html_url=html_url, stars=stars, size_kb=size_kb, commit_sha=commit_sha,
                                  settings=settings, chunk_count=0, file_count=0, symbol_count=0,
                                  created_at=self._stamp(), updated_at=self._stamp())
        return await self.get_repository(rid), True

    async def add_member(self, repo_id, user_id):
        self.members.add((repo_id, user_id))

    async def remove_member(self, repo_id, user_id):
        self.members.discard((repo_id, user_id))
        for cid in [c for c, v in self.conversations.items()
                    if v["repository_id"] == repo_id and v["user_id"] == user_id]:
            self.messages.pop(cid, None)
            del self.conversations[cid]

    async def is_member(self, repo_id, user_id):
        return (repo_id, user_id) in self.members

    async def has_other_members(self, repo_id, user_id):
        return any(r == repo_id and u != user_id for r, u in self.members)

    async def list_repositories(self, limit=200, user_id=None):
        out = []
        for r in self.repos.values():
            if user_id is not None and (r["id"], user_id) not in self.members:
                continue
            jobs = [j for j in self.jobs.values() if j["repository_id"] == r["id"]]
            latest = jobs[-1] if jobs else None
            out.append({**r, "job_id": latest and latest["id"], "job_status": latest and latest["status"],
                        "job_progress": latest and latest["progress"], "job_step": latest and latest["current_step"]})
        return sorted(out, key=lambda r: r.get("updated_at") or "", reverse=True)[:limit]

    async def delete_repository(self, repo_id):
        self.repos.pop(repo_id, None)
        self.members = {m for m in self.members if m[0] != repo_id}
        for d in (self.files, self.symbols, self.deps, self.chunks):
            d.pop(repo_id, None)
        for jid in [j for j, v in self.jobs.items() if v["repository_id"] == repo_id]:
            del self.jobs[jid]
        for cid in [c for c, v in self.conversations.items() if v["repository_id"] == repo_id]:
            self.messages.pop(cid, None)
            del self.conversations[cid]

    async def latest_job(self, repo_id):
        jobs = [j for j in self.jobs.values() if j["repository_id"] == repo_id]
        return await self.get_job(jobs[-1]["id"]) if jobs else None

    async def list_jobs(self, repo_id, limit=20):
        return [await self.get_job(j["id"]) for j in reversed([j for j in self.jobs.values() if j["repository_id"] == repo_id])][:limit]

    async def request_cancel(self, repo_id):
        for j in self.jobs.values():
            if j["repository_id"] == repo_id and j["status"] in ("queued", "running"):
                j["cancel_requested"] = True
                if j["status"] == "queued":
                    j["status"] = "cancelled"
                return await self.get_job(j["id"])
        return None

    # ---- files
    async def get_file(self, repo_id, path):
        f = self.files.get(repo_id, {}).get(path)
        return dict(f) if f else None

    async def file_symbols(self, repo_id, path):
        return [{"name": s.name, "kind": s.kind, "signature": s.signature, "start_line": s.start_line,
                 "end_line": s.end_line, "qualified_name": s.qualified_name, "doc": s.doc, "metadata": s.meta}
                for s in self.symbols.get(repo_id, {}).get(path, [])]

    async def imported_by(self, repo_id, path):
        return sorted(p for p, f in self.files.get(repo_id, {}).items() if path in (f.get("imports") or []))[:100]

    # ---- chat
    async def create_conversation(self, repo_id, title=None, user_id=None):
        cid = str(uuid.uuid4())
        self.conversations[cid] = {"id": cid, "repository_id": repo_id, "title": title, "user_id": user_id,
                                   "created_at": self._stamp(), "updated_at": self._stamp()}
        self.messages[cid] = []
        return dict(self.conversations[cid])

    async def get_conversation(self, repo_id, conv_id, user_id=None):
        c = self.conversations.get(conv_id)
        if not c or c["repository_id"] != repo_id or (user_id is not None and c["user_id"] != user_id):
            return None
        return {k: v for k, v in c.items() if k != "user_id"}

    async def list_conversations(self, repo_id, limit=50, user_id=None):
        rows = [{**{k: v for k, v in c.items() if k != "user_id"}, "message_count": len(self.messages[c["id"]])}
                for c in self.conversations.values()
                if c["repository_id"] == repo_id and (user_id is None or c["user_id"] == user_id)]
        return sorted(rows, key=lambda c: c["updated_at"], reverse=True)[:limit]

    async def rename_conversation(self, repo_id, conv_id, title, user_id=None):
        c = await self.get_conversation(repo_id, conv_id, user_id)
        if not c:
            return False
        self.conversations[conv_id]["title"] = title
        return True

    async def delete_conversation(self, repo_id, conv_id, user_id=None):
        if not await self.get_conversation(repo_id, conv_id, user_id):
            return False
        del self.conversations[conv_id]
        self.messages.pop(conv_id, None)
        return True

    async def list_messages(self, conv_id, limit=100):
        return [dict(m) for m in self.messages.get(conv_id, [])[-limit:]]

    async def add_message(self, conv_id, role, content, *, status="complete", **extra):
        msg = {"id": str(uuid.uuid4()), "role": role, "content": content, "citations": [], "retrieval": [],
               "model": None, "latency_ms": None, "tokens_in": None, "tokens_out": None, "status": status,
               "error": None, "created_at": self._stamp(), **extra}
        self.messages[conv_id].append(msg)
        return dict(msg)

    async def update_message(self, msg_id, **fields):
        bad = set(fields) - MESSAGE_FIELDS
        if bad:
            raise ValueError(f"unknown message fields: {sorted(bad)}")
        for msgs in self.messages.values():
            for m in msgs:
                if m["id"] == msg_id:
                    m.update(json.loads(json.dumps(fields, default=str)))
                    return

    async def delete_message(self, msg_id):
        for msgs in self.messages.values():
            for i, m in enumerate(msgs):
                if m["id"] == msg_id:
                    del msgs[i]
                    return True
        return False

    async def touch_conversation(self, conv_id, title=None):
        c = self.conversations[conv_id]
        c["updated_at"] = self._stamp()
        if title and not c["title"]:
            c["title"] = title


# =============================================================================== postgres

class PgApiStore(PgIndexStore):
    # ---- repositories
    async def find_repository_by_full_name(self, full_name):
        rows = await self._rows("SELECT CAST(id AS text) AS id FROM repositories WHERE lower(full_name) = lower(:fn)",
                                {"fn": full_name})
        return await self.get_repository(rows[0]["id"]) if rows else None

    async def create_repository(self, *, owner, name, github_url, default_branch, description, html_url, stars,
                                size_kb, commit_sha, settings):
        rows = await self._run_rows(
            "INSERT INTO repositories (owner, name, full_name, default_branch, clone_url, github_url, html_url, "
            "description, stars, size_kb, commit_sha, settings, index_status) VALUES (:owner, :name, :full, :branch, "
            ":clone, :gh, :html, :descr, :stars, :size, :sha, CAST(:settings AS jsonb), 'pending') "
            "ON CONFLICT (full_name) DO NOTHING RETURNING CAST(id AS text) AS id",
            {"owner": owner, "name": name, "full": f"{owner}/{name}", "branch": default_branch,
             "clone": github_url + ".git", "gh": github_url, "html": html_url, "descr": description,
             "stars": stars, "size": size_kb, "sha": commit_sha, "settings": _j(settings)})
        if rows:
            return await self.get_repository(rows[0]["id"]), True
        return await self.find_repository_by_full_name(f"{owner}/{name}"), False

    async def add_member(self, repo_id, user_id):
        await self._run("INSERT INTO repository_members (repository_id, user_id) "
                        "VALUES (CAST(:rid AS uuid), CAST(:uid AS uuid)) ON CONFLICT DO NOTHING",
                        {"rid": repo_id, "uid": user_id})

    async def remove_member(self, repo_id, user_id):
        params = {"rid": repo_id, "uid": user_id}
        await self._run("DELETE FROM conversations WHERE repository_id = CAST(:rid AS uuid) "
                        "AND user_id = CAST(:uid AS uuid)", params)
        await self._run("DELETE FROM repository_members WHERE repository_id = CAST(:rid AS uuid) "
                        "AND user_id = CAST(:uid AS uuid)", params)

    async def is_member(self, repo_id, user_id):
        return bool(await self._rows("SELECT 1 AS x FROM repository_members WHERE repository_id = CAST(:rid AS uuid) "
                                     "AND user_id = CAST(:uid AS uuid)", {"rid": repo_id, "uid": user_id}))

    async def has_other_members(self, repo_id, user_id):
        return bool(await self._rows("SELECT 1 AS x FROM repository_members WHERE repository_id = CAST(:rid AS uuid) "
                                     "AND user_id <> CAST(:uid AS uuid) LIMIT 1", {"rid": repo_id, "uid": user_id}))

    async def list_repositories(self, limit=200, user_id=None):
        member = ("WHERE EXISTS (SELECT 1 FROM repository_members rm WHERE rm.repository_id = r.id "
                  "AND rm.user_id = CAST(:uid AS uuid)) ") if user_id else ""
        return await self._rows(
            "SELECT CAST(r.id AS text) AS id, r.owner, r.name, r.full_name, r.description, r.index_status, "
            "r.indexed_commit_sha, r.commit_sha, r.languages, r.frameworks, r.file_count, r.chunk_count, r.symbol_count, "
            "r.stars, r.html_url, r.last_indexed_at, r.created_at, r.updated_at, r.error_message, r.error_code, "
            "CAST(j.id AS text) AS job_id, j.status AS job_status, j.progress AS job_progress, j.current_step AS job_step "
            "FROM repositories r LEFT JOIN LATERAL (SELECT id, status, progress, current_step FROM index_jobs "
            "WHERE repository_id = r.id ORDER BY created_at DESC LIMIT 1) j ON TRUE "
            f"{member}ORDER BY r.updated_at DESC LIMIT :n", {"n": limit, **({"uid": user_id} if user_id else {})})

    async def delete_repository(self, repo_id):
        await self._run("DELETE FROM repositories WHERE id = CAST(:rid AS uuid)", {"rid": repo_id})

    async def latest_job(self, repo_id):
        rows = await self._rows(f"SELECT {JOB_COLS} FROM index_jobs WHERE repository_id = CAST(:rid AS uuid) "
                                "ORDER BY created_at DESC LIMIT 1", {"rid": repo_id})
        return rows[0] if rows else None

    async def list_jobs(self, repo_id, limit=20):
        return await self._rows(f"SELECT {JOB_COLS} FROM index_jobs WHERE repository_id = CAST(:rid AS uuid) "
                                "ORDER BY created_at DESC LIMIT :n", {"rid": repo_id, "n": limit})

    async def request_cancel(self, repo_id):
        rows = await self._run_rows(
            "UPDATE index_jobs SET cancel_requested = TRUE, "
            "status = CASE WHEN status = 'queued' THEN 'cancelled' ELSE status END, "
            "finished_at = CASE WHEN status = 'queued' THEN NOW() ELSE finished_at END, updated_at = NOW() "
            "WHERE repository_id = CAST(:rid AS uuid) AND status IN ('queued', 'running') "
            "RETURNING CAST(id AS text) AS id", {"rid": repo_id})
        return await self.get_job(rows[0]["id"]) if rows else None

    # ---- files
    async def get_file(self, repo_id, path):
        rows = await self._rows(
            "SELECT CAST(id AS text) AS id, path, language, size_bytes, line_count, content, role, parser, "
            "secret_count, imports, chunk_count FROM source_files "
            "WHERE repository_id = CAST(:rid AS uuid) AND path = :path", {"rid": repo_id, "path": path})
        return rows[0] if rows else None

    async def file_symbols(self, repo_id, path):
        return await self._rows(
            "SELECT name, kind, signature, start_line, end_line, qualified_name, doc, metadata FROM symbols "
            "WHERE repository_id = CAST(:rid AS uuid) AND file_id = (SELECT id FROM source_files "
            "WHERE repository_id = CAST(:rid AS uuid) AND path = :path) ORDER BY start_line, end_line DESC",
            {"rid": repo_id, "path": path})

    async def imported_by(self, repo_id, path):
        rows = await self._rows(
            "SELECT path FROM source_files WHERE repository_id = CAST(:rid AS uuid) "
            "AND imports @> CAST(:p AS jsonb) ORDER BY path LIMIT 100", {"rid": repo_id, "p": _j([path])})
        return [r["path"] for r in rows]

    # ---- chat
    @staticmethod
    def _owner(user_id, column="user_id"):
        """SQL filter and parameter that restrict conversations to their owner (nothing in single-user mode)."""
        return (f" AND {column} = CAST(:uid AS uuid)", {"uid": user_id}) if user_id else ("", {})

    async def create_conversation(self, repo_id, title=None, user_id=None):
        rows = await self._run_rows(
            "INSERT INTO conversations (repository_id, title, user_id) "
            "VALUES (CAST(:rid AS uuid), :title, CAST(:uid AS uuid)) "
            "RETURNING CAST(id AS text) AS id, CAST(repository_id AS text) AS repository_id, title, created_at, updated_at",
            {"rid": repo_id, "title": title, "uid": user_id})
        return rows[0]

    async def get_conversation(self, repo_id, conv_id, user_id=None):
        owner, params = self._owner(user_id)
        rows = await self._rows(
            "SELECT CAST(id AS text) AS id, CAST(repository_id AS text) AS repository_id, title, created_at, updated_at "
            f"FROM conversations WHERE id = CAST(:cid AS uuid) AND repository_id = CAST(:rid AS uuid){owner}",
            {"cid": conv_id, "rid": repo_id, **params})
        return rows[0] if rows else None

    async def list_conversations(self, repo_id, limit=50, user_id=None):
        owner, params = self._owner(user_id, "c.user_id")
        return await self._rows(
            "SELECT CAST(c.id AS text) AS id, c.title, c.created_at, c.updated_at, "
            "(SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count "
            f"FROM conversations c WHERE c.repository_id = CAST(:rid AS uuid){owner} ORDER BY c.updated_at DESC LIMIT :n",
            {"rid": repo_id, "n": limit, **params})

    async def rename_conversation(self, repo_id, conv_id, title, user_id=None):
        owner, params = self._owner(user_id)
        rows = await self._run_rows(
            "UPDATE conversations SET title = :title, updated_at = NOW() WHERE id = CAST(:cid AS uuid) "
            f"AND repository_id = CAST(:rid AS uuid){owner} RETURNING CAST(id AS text) AS id",
            {"title": title, "cid": conv_id, "rid": repo_id, **params})
        return bool(rows)

    async def delete_conversation(self, repo_id, conv_id, user_id=None):
        owner, params = self._owner(user_id)
        rows = await self._run_rows(
            f"DELETE FROM conversations WHERE id = CAST(:cid AS uuid) AND repository_id = CAST(:rid AS uuid){owner} "
            "RETURNING CAST(id AS text) AS id", {"cid": conv_id, "rid": repo_id, **params})
        return bool(rows)

    async def list_messages(self, conv_id, limit=100):
        return await self._rows(
            f"SELECT * FROM (SELECT {MESSAGE_COLS} FROM messages WHERE conversation_id = CAST(:cid AS uuid) "
            "ORDER BY created_at DESC, id DESC LIMIT :n) t ORDER BY created_at ASC, id ASC",
            {"cid": conv_id, "n": limit})

    async def add_message(self, conv_id, role, content, *, status="complete", **extra):
        rows = await self._run_rows(
            "INSERT INTO messages (conversation_id, role, content, status) VALUES (CAST(:cid AS uuid), :role, :content, "
            ":status) RETURNING CAST(id AS text) AS id, role, content, status, created_at",
            {"cid": conv_id, "role": role, "content": content, "status": status})
        return {**rows[0], "citations": [], "retrieval": [], "model": None, "latency_ms": None, "tokens_in": None,
                "tokens_out": None, "error": None}

    async def update_message(self, msg_id, **fields):
        if not fields:
            return
        clause, params = self._set_clause(fields, MESSAGE_FIELDS, MESSAGE_JSON)
        await self._run(f"UPDATE messages SET {clause} WHERE id = CAST(:mid AS uuid)", {**params, "mid": msg_id})

    async def delete_message(self, msg_id):
        rows = await self._run_rows("DELETE FROM messages WHERE id = CAST(:mid AS uuid) RETURNING CAST(id AS text) AS id",
                                    {"mid": msg_id})
        return bool(rows)

    async def touch_conversation(self, conv_id, title=None):
        await self._run("UPDATE conversations SET updated_at = NOW(), title = COALESCE(title, :title) "
                        "WHERE id = CAST(:cid AS uuid)", {"cid": conv_id, "title": title})
