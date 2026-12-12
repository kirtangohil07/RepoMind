"""Application wiring: builds the services once at startup and exposes them to the routers."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Request

from app.database import async_session
from repomind_common.ai.extractive import ExtractiveProvider
from repomind_common.ai.factory import get_embedding_provider, get_llm_provider
from repomind_common.ai.hashing import HashingEmbedder
from repomind_common.ai.retriever import HybridRetriever
from repomind_common.config import get_settings
from repomind_common.errors import RepoMindError
from repomind_common.queue import JobQueue, JobType
from repomind_common.services.access import ensure_access
from repomind_common.services.chat import ChatService
from repomind_common.services.config_info import describe_config
from repomind_common.services.ratelimit import RateLimiter, client_ip
from repomind_common.services.repositories import RepositoryService
from repomind_common.services.store import PgApiStore

logger = logging.getLogger(__name__)


@dataclass
class Services:
    store: PgApiStore
    repos: RepositoryService
    chat: ChatService
    limiter: RateLimiter
    llm: object
    embedder: object
    config_error: str | None = None

    def config(self) -> dict:
        info = describe_config(get_settings(), self.llm, self.embedder)
        if self.config_error:
            info["error"] = self.config_error
        return info


def build_services(queue: JobQueue, redis_client) -> Services:
    settings = get_settings()
    config_error = None
    try:
        embedder = get_embedding_provider(settings)
        llm = get_llm_provider(settings)
    except RepoMindError as exc:  # keep the API up (browsing works); surface the problem in /api/config and logs
        logger.error("AI provider misconfigured: %s", exc.message)
        config_error = exc.message
        embedder, llm = HashingEmbedder(settings.embedding_dim), ExtractiveProvider()

    store = PgApiStore(async_session)
    retriever = HybridRetriever(async_session, embedder, settings)

    async def enqueue(job_id: str, repo_id: str) -> None:
        await queue.enqueue(JobType.INDEX_REPO, {"repository_id": repo_id, "index_job_id": job_id},
                            idempotency_key=f"index:{job_id}")

    return Services(
        store=store, repos=RepositoryService(store, enqueue, retriever=retriever, settings=settings),
        chat=ChatService(store, retriever, llm, settings=settings),
        limiter=RateLimiter(redis_client, enabled=settings.rate_limit_enabled), llm=llm, embedder=embedder,
        config_error=config_error)


def services(request: Request) -> Services:
    return request.app.state.services


def current_user_id(request: Request) -> str | None:
    """The signed-in user's id (set by AuthGate), or None when sign-in is disabled."""
    user = getattr(request.state, "user", None)
    return user["uid"] if user else None


async def require_repo_access(request: Request) -> None:
    """Router-level guard: every route with a ``{repo_id}`` in its path is checked in one place."""
    repo_id = request.path_params.get("repo_id")
    if repo_id is not None:
        await ensure_access(services(request).store, repo_id, current_user_id(request))


async def rate_limit(request: Request, name: str, limit: int, window: int = 60) -> None:
    ident = client_ip(dict(request.headers), request.client.host if request.client else None,
                      get_settings().trust_proxy_headers)
    await services(request).limiter.check(ident, name, limit, window)
