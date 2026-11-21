"""Redis-based job queue with idempotent enqueue and bounded concurrency."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import redis.asyncio as aioredis
import redis as sync_redis

from repomind_common.config import get_settings


class JobType(str, Enum):
    INDEX_REPO = "index_repo"
    REVIEW_PR = "review_pr"
    GENERATE_DOCS = "generate_docs"
    REINDEX_FILE = "reindex_file"


class QueueNames:
    INDEX = "repomind:queue:index"
    REVIEW = "repomind:queue:review"
    DOCS = "repomind:queue:docs"
    DEAD_LETTER = "repomind:queue:dlq"
    PROCESSED = "repomind:processed"


QUEUE_MAP = {
    JobType.INDEX_REPO: QueueNames.INDEX,
    JobType.REINDEX_FILE: QueueNames.INDEX,
    JobType.REVIEW_PR: QueueNames.REVIEW,
    JobType.GENERATE_DOCS: QueueNames.DOCS,
}


def _job_key(job_id: str) -> str:
    return f"repomind:job:{job_id}"


class JobQueue:
    def __init__(self, redis_url: str | None = None):
        self.redis_url = redis_url or get_settings().redis_url
        self._async_client: aioredis.Redis | None = None
        self._sync_client: sync_redis.Redis | None = None

    async def get_async_client(self) -> aioredis.Redis:
        if self._async_client is None:
            self._async_client = aioredis.from_url(self.redis_url, decode_responses=True)
        return self._async_client

    def get_sync_client(self) -> sync_redis.Redis:
        if self._sync_client is None:
            self._sync_client = sync_redis.from_url(self.redis_url, decode_responses=True)
        return self._sync_client

    async def enqueue(
        self,
        job_type: JobType,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> str:
        """Enqueue a job. Returns job_id. Skips duplicate if idempotency_key seen."""
        client = await self.get_async_client()
        job_id = str(uuid.uuid4())

        if idempotency_key:
            dedup_key = f"repomind:dedup:{idempotency_key}"
            if not await client.set(dedup_key, job_id, nx=True, ex=86400):
                existing = await client.get(dedup_key)
                return existing or job_id

        job = {
            "job_id": job_id,
            "job_type": job_type.value,
            "payload": payload,
            "idempotency_key": idempotency_key,
            "enqueued_at": datetime.now(timezone.utc).isoformat(),
            "attempts": 0,
        }

        queue = QUEUE_MAP[job_type]
        pipe = client.pipeline()
        pipe.set(_job_key(job_id), json.dumps(job), ex=604800)
        pipe.lpush(queue, job_id)
        await pipe.execute()
        return job_id

    async def get_queue_depth(self) -> dict[str, int]:
        client = await self.get_async_client()
        return {
            "index": await client.llen(QueueNames.INDEX),
            "review": await client.llen(QueueNames.REVIEW),
            "docs": await client.llen(QueueNames.DOCS),
            "dlq": await client.llen(QueueNames.DEAD_LETTER),
        }

    async def close(self):
        if self._async_client:
            await self._async_client.aclose()


class SyncJobConsumer:
    """Blocking consumer for worker processes."""

    def __init__(self, queue_name: str, redis_url: str | None = None):
        self.queue_name = queue_name
        self.redis_url = redis_url or get_settings().redis_url
        self.client = sync_redis.from_url(self.redis_url, decode_responses=True)

    def consume(self, timeout: int = 5) -> dict[str, Any] | None:
        result = self.client.brpop(self.queue_name, timeout=timeout)
        if not result:
            return None
        _, job_id = result
        raw = self.client.get(_job_key(job_id))
        if not raw:
            return None
        job = json.loads(raw)
        job["attempts"] = job.get("attempts", 0) + 1
        self.client.set(_job_key(job_id), json.dumps(job), ex=604800)
        return job

    def ack(self, job_id: str, result: dict | None = None):
        self.client.sadd(QueueNames.PROCESSED, job_id)
        if result:
            self.client.set(f"repomind:job:result:{job_id}", json.dumps(result), ex=86400)

    def nack(self, job_id: str, error: str, requeue: bool = True):
        raw = self.client.get(_job_key(job_id))
        if not raw:
            return
        job = json.loads(raw)
        job["last_error"] = error
        self.client.set(_job_key(job_id), json.dumps(job), ex=604800)
        if requeue and job.get("attempts", 0) < 3:
            self.client.lpush(self.queue_name, job_id)
        else:
            self.client.lpush(QueueNames.DEAD_LETTER, job_id)

    def get_depth(self) -> int:
        return self.client.llen(self.queue_name)
