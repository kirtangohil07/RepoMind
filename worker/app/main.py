"""Indexing worker: consumes index jobs and runs the repository indexing pipeline."""

from __future__ import annotations

import asyncio
import logging
import threading

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from repomind_common.ai.factory import get_embedding_provider, get_llm_provider
from repomind_common.config import get_settings
from repomind_common.errors import RepoMindError
from repomind_common.logging_utils import configure_logging
from repomind_common.indexing.pipeline import IndexPipeline
from repomind_common.indexing.store import PgIndexStore
from repomind_common.migrate import run_migrations_sync
from repomind_common.queue import QueueNames, SyncJobConsumer
from app.docs_generator import generate_docs

configure_logging(get_settings().log_level, "indexer")
logger = logging.getLogger(__name__)
settings = get_settings()

FINISHED = ("completed", "failed", "cancelled")


async def index_repository(payload: dict) -> dict:
    """Run one index job. Pipeline failures are recorded on the job row and returned (not raised),
    so deterministic failures (repository not found, too large...) are not pointlessly retried.
    Only infrastructure errors (e.g. the database being unreachable) propagate and trigger a requeue."""
    engine = create_async_engine(settings.database_url, pool_pre_ping=True, pool_size=5)
    store = PgIndexStore(async_sessionmaker(engine, expire_on_commit=False))
    try:
        job_id = payload.get("index_job_id")
        if not job_id:  # legacy enqueue path (webhooks etc.): create or join the active job
            job, _ = await store.create_job(payload["repository_id"], mode="auto", settings=payload.get("settings") or {})
            job_id = job["id"]
        job = await store.get_job(job_id)
        if not job:
            return {"status": "failed", "error": "job not found"}
        if job["status"] in FINISHED:
            logger.info("index job %s already %s; skipping redelivery", job_id, job["status"])
            return {"status": job["status"], "skipped": True}
        try:
            pipeline = IndexPipeline(store, embedder=get_embedding_provider(), llm=get_llm_provider())
        except RepoMindError as exc:  # provider misconfiguration: fail the job with a clear message
            await store.update_job(job_id, status="failed", error=exc.message, error_code=exc.code)
            await store.update_repository(job["repository_id"], index_status="failed", error_message=exc.message,
                                          error_code=exc.code)
            return {"status": "failed", "error_code": exc.code, "error": exc.message}
        return await pipeline.run(job_id)
    finally:
        await engine.dispose()


def _consume_queue(queue_name: str, handler, label: str):
    consumer = SyncJobConsumer(queue_name)
    logger.info("%s worker listening on %s", label, queue_name)
    while True:
        job = consumer.consume(timeout=5)
        if not job:
            continue
        job_id = job["job_id"]
        logger.info("[%s] Processing job %s", label, job_id)
        try:
            result = asyncio.run(handler(job["payload"]))
            consumer.ack(job_id, result)
        except Exception as e:
            logger.exception("[%s] Job %s failed: %s", label, job_id, e)
            consumer.nack(job_id, str(e))


def run_worker():
    logger.info("Worker started (indexer concurrency=%d)", settings.indexer_concurrency)
    applied = run_migrations_sync()
    if applied:
        logger.info("Applied migrations: %s", ", ".join(applied))

    docs_thread = threading.Thread(
        target=_consume_queue,
        args=(QueueNames.DOCS, generate_docs, "docs"),
        daemon=True,
    )
    docs_thread.start()

    _consume_queue(QueueNames.INDEX, index_repository, "indexer")


if __name__ == "__main__":
    run_worker()
