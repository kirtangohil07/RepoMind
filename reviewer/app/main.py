"""PR review worker: reviews pull requests reported by the GitHub webhook.

Uses the same review pipeline as the "Code reviews" page (real diff from GitHub, static checks, AI review
grounded in the indexed code), so webhook and manual reviews give identical results.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repomind_common.config import get_settings
from repomind_common.queue import QueueNames, SyncJobConsumer
from repomind_common.services.change_review import review_change

logging.basicConfig(level=logging.INFO, format="%(asctime)s [reviewer] %(message)s")
logger = logging.getLogger(__name__)
settings = get_settings()


async def review_pull_request(payload: dict) -> dict:
    engine = create_async_engine(settings.database_url, echo=False)
    try:
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        repo = {"id": payload["repository_id"], "full_name": payload["full_name"]}
        return await review_change(factory, repo, "pr", str(payload["pr_number"]))
    finally:
        await engine.dispose()


def run_worker():
    consumer = SyncJobConsumer(QueueNames.REVIEW)
    logger.info("Reviewer worker started (concurrency=%d)", settings.reviewer_concurrency)
    while True:
        job = consumer.consume(timeout=5)
        if not job:
            continue
        job_id = job["job_id"]
        logger.info("Reviewing job %s", job_id)
        try:
            consumer.ack(job_id, asyncio.run(review_pull_request(job["payload"])))
        except Exception as e:
            logger.exception("Review job %s failed: %s", job_id, e)
            consumer.nack(job_id, str(e))


if __name__ == "__main__":
    run_worker()
