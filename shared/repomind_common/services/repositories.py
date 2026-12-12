"""Repository application service: create/index/cancel/delete, explorer, architecture, search."""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from repomind_common.config import Settings, get_settings
from repomind_common.errors import (
    Conflict, FileNotFound, NotFound, QueueUnavailable, RepositoryNotReady, RepositoryTooLarge, ValidationFailed)
from repomind_common.github import fetch_repo_metadata, parse_github_url
from repomind_common.services.access import ensure_not_shared
from repomind_common.services.files import build_outline, build_tree, search_paths, slice_lines
from repomind_common.services.validation import clean_path, clean_settings, jsonable, parse_uuid

logger = logging.getLogger(__name__)

ACTIVE = ("queued", "running")
USABLE = ("ready", "stale")
Enqueue = Callable[[str, str], Awaitable[None]]


def _restore_status(repo: dict) -> str:
    return "ready" if repo.get("indexed_commit_sha") else "pending"


class RepositoryService:
    def __init__(self, store, enqueue: Enqueue, *, retriever=None, metadata_fetcher=None,
                 settings: Settings | None = None, workdir_root: Path | str | None = None):
        self.store, self.enqueue, self.retriever = store, enqueue, retriever
        self.metadata_fetcher = metadata_fetcher or fetch_repo_metadata
        self.s = settings or get_settings()
        self.workdir_root = Path(workdir_root or Path(self.s.cache_dir) / "repos")

    # ------------------------------------------------------------------ presentation
    @staticmethod
    def public(repo: dict, job: dict | None = None, *, detail: bool = False) -> dict:
        a = repo.get("analysis") or {}
        status = repo.get("index_status") or "pending"
        out = {
            "id": repo["id"], "owner": repo.get("owner"), "name": repo.get("name"), "full_name": repo.get("full_name"),
            "description": repo.get("description"), "html_url": repo.get("html_url") or repo.get("github_url"),
            "status": status, "default_branch": repo.get("default_branch"), "commit_sha": repo.get("commit_sha"),
            "indexed_commit_sha": repo.get("indexed_commit_sha"),
            "up_to_date": bool(status == "ready" and repo.get("indexed_commit_sha")
                               and repo.get("indexed_commit_sha") == repo.get("commit_sha")),
            "stars": repo.get("stars") or 0, "size_kb": repo.get("size_kb") or 0,
            "languages": repo.get("languages") or {},
            "frameworks": [f.get("name") if isinstance(f, dict) else f for f in (repo.get("frameworks") or [])],
            "file_count": repo.get("file_count") or 0, "chunk_count": repo.get("chunk_count") or 0,
            "symbol_count": repo.get("symbol_count") or 0, "last_indexed_at": repo.get("last_indexed_at"),
            "created_at": repo.get("created_at"), "updated_at": repo.get("updated_at"),
            "error": ({"code": repo.get("error_code"), "message": repo.get("error_message")}
                      if repo.get("error_message") else None),
            "project_types": a.get("project_types") or [],
        }
        if job is None and repo.get("job_id"):
            job = {"id": repo["job_id"], "status": repo.get("job_status"), "progress": repo.get("job_progress"),
                   "current_step": repo.get("job_step")}
        if job:
            out["job"] = {"id": job.get("id"), "status": job.get("status"), "progress": job.get("progress") or 0,
                          "current_step": job.get("current_step")}
        if detail:
            settings = repo.get("settings") or {}
            out.update({
                "has_architecture": bool((repo.get("architecture") or {}).get("nodes")),
                "has_preview": bool(a.get("preview")),
                "settings": {"filters": settings.get("filters") or {}, "chunking": settings.get("chunking") or {},
                             "ref": settings.get("ref")},
                "analysis": {k: a.get(k) for k in (
                    "package_managers", "build_systems", "entry_points", "roles", "config_files", "deploy_files",
                    "ci_files", "docs", "source_file_count", "test_file_count", "total_lines", "scan", "scripts")
                    if a.get(k) is not None},
                "dependencies": {m: names[:80] for m, names in (a.get("dependencies") or {}).items()},
                "framework_evidence": repo.get("frameworks") or [],
            })
        return jsonable(out)

    @staticmethod
    def public_job(job: dict | None) -> dict | None:
        if not job:
            return None
        settings = job.get("settings") or {}
        return jsonable({
            "id": job["id"], "repository_id": job.get("repository_id"), "status": job["status"],
            "mode": job.get("mode"), "stage": settings.get("stage", "index"), "force": bool(settings.get("force")),
            "progress": job.get("progress") or 0, "current_step": job.get("current_step"),
            "steps": job.get("steps") or [], "stats": job.get("stats") or {},
            "error": ({"code": job.get("error_code"), "message": job.get("error")} if job.get("error") else None),
            "cancel_requested": bool(job.get("cancel_requested")), "commit_sha": job.get("commit_sha"),
            "is_active": job["status"] in ACTIVE, "created_at": job.get("created_at"),
            "started_at": job.get("started_at"), "finished_at": job.get("finished_at")})

    # ------------------------------------------------------------------ helpers
    async def _repo(self, repo_id: str) -> dict:
        rid = parse_uuid(repo_id, "repository")
        repo = await self.store.get_repository(rid)
        if not repo:
            raise NotFound("Repository not found.")
        return repo

    async def _usable(self, repo_id: str) -> dict:
        repo = await self._repo(repo_id)
        if repo["index_status"] not in USABLE:
            raise RepositoryNotReady(f"This repository is {repo['index_status']}; wait for indexing to finish first.")
        return repo

    async def _start(self, repo: dict, *, stage: str, force: bool, mode: str) -> tuple[dict, bool]:
        job, created = await self.store.create_job(repo["id"], mode=mode, settings={"stage": stage, "force": force})
        if created:
            try:
                await self.enqueue(job["id"], repo["id"])
            except Exception as exc:
                logger.error("could not enqueue job %s: %s", job["id"], type(exc).__name__)
                await self.store.update_job(job["id"], status="failed", error="The job queue is unavailable.",
                                           error_code="queue_unavailable", finished_at=datetime.now(timezone.utc))
                await self.store.update_repository(repo["id"], index_status=_restore_status(repo))
                raise QueueUnavailable() from exc
        return job, created

    async def _merge_settings(self, repo: dict, raw: object, *, ref: str | None = None,
                              user_id: str | None = None) -> dict:
        cleaned = clean_settings(raw)
        if ref:
            cleaned["ref"] = ref
        if not cleaned:
            return repo
        current = repo.get("settings") or {}
        merged = {**current, **cleaned}
        if any((current.get(k) or None) != (v or None) for k, v in cleaned.items()):
            await ensure_not_shared(self.store, repo["id"], user_id, "change its branch or indexing settings")
        await self.store.update_repository(repo["id"], settings=merged)
        return {**repo, "settings": merged}

    # ------------------------------------------------------------------ create / list / get / delete
    async def create(self, url: str, *, mode: str = "auto", force: bool = False, settings: dict | None = None,
                     user_id: str | None = None) -> dict:
        if mode not in ("auto", "manual"):
            raise ValidationFailed("mode must be 'auto' or 'manual'.")
        parsed = parse_github_url(url)
        meta = await self.metadata_fetcher(parsed)  # typed errors: not found / private / empty / rate limited
        if meta.size_kb > self.s.max_repo_size_mb * 1024:
            raise RepositoryTooLarge(f"This repository is about {meta.size_kb // 1024} MB; the limit is "
                                     f"{self.s.max_repo_size_mb} MB.")
        repo, created = await self.store.create_repository(
            owner=meta.owner, name=meta.name, github_url=meta.html_url or parsed.html_url,
            default_branch=meta.default_branch, description=meta.description, html_url=meta.html_url, stars=meta.stars,
            size_kb=meta.size_kb, commit_sha=meta.commit_sha, settings={})
        if not created:  # refresh remote facts for an already-known repository
            await self.store.update_repository(repo["id"], description=meta.description, stars=meta.stars,
                                               size_kb=meta.size_kb, commit_sha=meta.commit_sha,
                                               default_branch=meta.default_branch)
            repo = {**repo, "commit_sha": meta.commit_sha}
        repo = await self._merge_settings(repo, settings, ref=parsed.ref, user_id=user_id)
        if user_id:
            await self.store.add_member(repo["id"], user_id)

        up_to_date = bool(repo["index_status"] == "ready" and meta.commit_sha
                          and repo.get("indexed_commit_sha") == meta.commit_sha)
        job, started = None, False
        if mode == "auto" and not up_to_date:
            job, started = await self._start(repo, stage="index", force=force, mode="auto")
        elif mode == "auto" and force:
            job, started = await self._start(repo, stage="index", force=True, mode="auto")
        fresh = await self.store.get_repository(repo["id"])
        return {"repository": self.public(fresh, job, detail=True), "job": self.public_job(job), "created": created,
                "job_started": started, "up_to_date": up_to_date,
                "update_available": bool(repo.get("indexed_commit_sha") and meta.commit_sha
                                         and repo["indexed_commit_sha"] != meta.commit_sha)}

    async def list(self, user_id: str | None = None) -> list[dict]:
        return [self.public(r) for r in await self.store.list_repositories(user_id=user_id)]

    async def get(self, repo_id: str) -> dict:
        repo = await self._repo(repo_id)
        return {"repository": self.public(repo, await self.store.latest_job(repo["id"]), detail=True)}

    async def delete(self, repo_id: str, *, user_id: str | None = None) -> None:
        repo = await self._repo(repo_id)
        if user_id and await self.store.has_other_members(repo["id"], user_id):
            # Shared index: only remove it from this user's list, along with their own conversations.
            await self.store.remove_member(repo["id"], user_id)
            return
        job = await self.store.latest_job(repo["id"])
        if job and job["status"] in ACTIVE:
            raise Conflict("Indexing is still running. Cancel it first, then delete the repository.")
        await self.store.delete_repository(repo["id"])
        shutil.rmtree(self.workdir_root / repo["id"], ignore_errors=True)

    # ------------------------------------------------------------------ indexing control
    async def start_index(self, repo_id: str, *, force: bool = False, settings: dict | None = None,
                          user_id: str | None = None) -> dict:
        repo = await self._repo(repo_id)
        repo = await self._merge_settings(repo, settings, user_id=user_id)
        job, started = await self._start(repo, stage="index", force=force, mode="manual" if settings else "auto")
        return {"job": self.public_job(job), "already_running": not started}

    async def scan(self, repo_id: str, settings: dict | None = None, *, user_id: str | None = None) -> dict:
        """Manual mode: download + analyze + preview what the filters/chunking would do. Does not index."""
        repo = await self._repo(repo_id)
        await ensure_not_shared(self.store, repo["id"], user_id, "re-run its manual setup")
        repo = await self._merge_settings(repo, settings, user_id=user_id)
        job, started = await self._start(repo, stage="scan", force=False, mode="manual")
        return {"job": self.public_job(job), "already_running": not started}

    async def preview(self, repo_id: str) -> dict:
        repo = await self._repo(repo_id)
        preview = (repo.get("analysis") or {}).get("preview")
        if not preview:
            raise RepositoryNotReady("Run the scan step first to preview filtering and chunking.")
        settings = repo.get("settings") or {}
        return jsonable({"preview": preview, "settings": {"filters": settings.get("filters") or {},
                                                          "chunking": settings.get("chunking") or {}},
                         "analysis": {k: (repo.get("analysis") or {}).get(k) for k in (
                             "project_types", "package_managers", "entry_points", "roles", "build_systems")},
                         "frameworks": repo.get("frameworks") or [], "languages": repo.get("languages") or {}})

    async def cancel(self, repo_id: str, *, user_id: str | None = None) -> dict:
        repo = await self._repo(repo_id)
        await ensure_not_shared(self.store, repo["id"], user_id, "cancel its indexing")
        job = await self.store.request_cancel(repo["id"])
        if not job:
            raise Conflict("There is no running or queued indexing job to cancel.")
        if job["status"] == "cancelled":  # was still queued: nothing will run, restore the repository state now
            await self.store.update_repository(repo["id"], index_status=_restore_status(repo))
        return {"job": self.public_job(job)}

    async def status(self, repo_id: str, job_id: str | None = None) -> dict:
        repo = await self._repo(repo_id)
        job = await self.store.get_job(parse_uuid(job_id, "job")) if job_id else await self.store.latest_job(repo["id"])
        if job and job.get("repository_id") != repo["id"]:
            raise NotFound("Job not found.")
        return {"repository": self.public(repo, job), "job": self.public_job(job)}

    async def jobs(self, repo_id: str, limit: int = 20) -> dict:
        repo = await self._repo(repo_id)
        return {"jobs": [self.public_job(j) for j in await self.store.list_jobs(repo["id"], min(max(limit, 1), 50))]}

    # ------------------------------------------------------------------ explorer
    async def file_tree(self, repo_id: str, *, q: str | None = None) -> dict:
        repo = await self._repo(repo_id)
        files = await self.store.list_files(repo["id"])
        if q and q.strip():
            return {"query": q.strip()[:200], "results": search_paths(files, q.strip()[:200]), "total_files": len(files)}
        return {"tree": build_tree(files), "total_files": len(files), "status": repo["index_status"]}

    async def file(self, repo_id: str, path: str, *, start: int | None = None, end: int | None = None) -> dict:
        repo = await self._repo(repo_id)
        p = clean_path(path)
        f = await self.store.get_file(repo["id"], p)  # exact DB lookup: no filesystem access, no traversal possible
        if not f:
            raise FileNotFound()
        symbols = await self.store.file_symbols(repo["id"], p)
        sliced = slice_lines(f.get("content") or "", start, end)
        return jsonable({
            "path": f["path"], "language": f.get("language"), "size_bytes": f.get("size_bytes"),
            "line_count": f.get("line_count"), "role": f.get("role"), "parser": f.get("parser"),
            "secrets_redacted": f.get("secret_count") or 0, **sliced,
            "symbols": build_outline(symbols), "imports": f.get("imports") or [],
            "imported_by": await self.store.imported_by(repo["id"], p)})

    # ------------------------------------------------------------------ architecture
    async def architecture(self, repo_id: str) -> dict:
        repo = await self._repo(repo_id)
        arch = repo.get("architecture") or {}
        if not arch.get("nodes"):
            return {"ready": False, "status": repo["index_status"], "repository": self.public(repo)}
        return jsonable({"ready": True, "status": repo["index_status"], "architecture": arch,
                         "repository": self.public(repo)})

    async def architecture_node(self, repo_id: str, node_id: str) -> dict:
        repo = await self._repo(repo_id)
        arch = repo.get("architecture") or {}
        node = next((n for n in arch.get("nodes", []) if n["id"] == node_id), None)
        if not node:
            raise NotFound("Architecture component not found.")
        files = {f["path"]: f for f in await self.store.list_files(repo["id"])}
        return jsonable({
            "node": {k: v for k, v in node.items() if k != "files"},
            "files": [{"path": p, "language": files[p].get("language"), "lines": files[p].get("line_count") or 0}
                      for p in node.get("files", []) if p in files],
            "outgoing": [e for e in arch.get("edges", []) if e["from"] == node_id],
            "incoming": [e for e in arch.get("edges", []) if e["to"] == node_id]})

    # ------------------------------------------------------------------ search
    async def search(self, repo_id: str, query: str, *, k: int = 10) -> dict:
        repo = await self._usable(repo_id)
        q = (query or "").strip()
        if not q or len(q) > 500:
            raise ValidationFailed("Enter a search query (up to 500 characters).")
        if not self.retriever:
            raise RepositoryNotReady("Search is not available.")
        res = await self.retriever.retrieve(repo["id"], q)
        k = min(max(int(k), 1), 30)
        return jsonable({
            "query": q, "degraded": res.degraded,
            "plan": {"intent": res.plan.intent, "terms": res.plan.terms, "paths": res.plan.paths, "symbols": res.plan.symbols},
            "timings_ms": res.timings_ms,
            "results": [{"file": c.file_path, "start_line": c.start_line, "end_line": c.end_line, "symbol": c.symbol,
                         "kind": c.symbol_kind, "language": c.language, "score": round(c.score, 4), "via": c.sources,
                         "preview": "\n".join(c.content.split("\n")[:14])} for c in res.chunks[:k]]})
