"""Redis-based job queue: idempotent enqueue, at-least-once delivery, retries and a dead-letter list.

A consumer moves a job from the queue to a ``:processing`` list (BLMOVE), so it is never held only in process
memory. While the job runs, a heartbeat keeps a short-lived lease key alive. If the worker dies, the lease
expires and the job is put back on the queue (or dead-lettered after MAX_ATTEMPTS). Because a job can therefore
run more than once, handlers must be idempotent.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

import redis.asyncio as aioredis
import redis as sync_redis

from repomind_common.config import get_settings

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
LEASE_TTL_S = 60
JOB_TTL_S = 604800
DEDUP_TTL_S = 86400

# Scripts run atomically in Redis: a crash or lost connection cannot leave half of the work done.
# KEYS: dedup, job, queue.  ARGV: job_id, job_json, dedup_ttl, job_ttl.
_ENQUEUE_ONCE = """
local existing = redis.call('GET', KEYS[1])
if existing then return existing end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[3])
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[4])
redis.call('LPUSH', KEYS[3], ARGV[1])
return ARGV[1]
"""
# KEYS: lease, processing, target.  ARGV: job_id.  Only one reclaimer can win the LREM.
_RECLAIM = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if redis.call('LREM', KEYS[2], 1, ARGV[1]) == 0 then return 0 end
redis.call('LPUSH', KEYS[3], ARGV[1])
return 1
"""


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


def _lease_key(job_id: str) -> str:
    return f"repomind:lease:{job_id}"


def processing_name(queue_name: str) -> str:
    return f"{queue_name}:processing"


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

        job = {
            "job_id": job_id,
            "job_type": job_type.value,
            "payload": payload,
            "idempotency_key": idempotency_key,
            "enqueued_at": datetime.now(timezone.utc).isoformat(),
            "attempts": 0,
        }
        queue = QUEUE_MAP[job_type]

        if idempotency_key:
            return await client.eval(_ENQUEUE_ONCE, 3, f"repomind:dedup:{idempotency_key}", _job_key(job_id),
                                     queue, job_id, json.dumps(job), DEDUP_TTL_S, JOB_TTL_S)

        pipe = client.pipeline()
        pipe.set(_job_key(job_id), json.dumps(job), ex=JOB_TTL_S)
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
            "processing": sum([await client.llen(processing_name(q))
                               for q in (QueueNames.INDEX, QueueNames.REVIEW, QueueNames.DOCS)]),
        }

    async def close(self):
        if self._async_client:
            await self._async_client.aclose()


class SyncJobConsumer:
    """Blocking consumer for worker processes."""

    def __init__(self, queue_name: str, redis_url: str | None = None, *, client=None,
                 lease_ttl: int = LEASE_TTL_S, clock=time.monotonic):
        self.queue_name = queue_name
        self.processing = processing_name(queue_name)
        self.redis_url = redis_url or get_settings().redis_url
        self.client = client or sync_redis.from_url(self.redis_url, decode_responses=True)
        self.lease_ttl = lease_ttl
        self.clock = clock
        self._heartbeats: dict[str, threading.Event] = {}
        self._orphans: dict[str, float] = {}  # job_id -> when it was first seen without a lease

    def consume(self, timeout: int = 5) -> dict[str, Any] | None:
        self.recover_stale()
        job_id = self.client.blmove(self.queue_name, self.processing, timeout, "RIGHT", "LEFT")
        if not job_id:
            return None
        self.client.set(_lease_key(job_id), "1", ex=self.lease_ttl)
        raw = self.client.get(_job_key(job_id))
        if not raw:  # the job body expired; nothing left to run
            self.client.lrem(self.processing, 1, job_id)
            self.client.delete(_lease_key(job_id))
            return None
        job = json.loads(raw)
        job["attempts"] = job.get("attempts", 0) + 1
        self.client.set(_job_key(job_id), json.dumps(job), ex=JOB_TTL_S)
        self._start_heartbeat(job_id)
        return job

    def ack(self, job_id: str, result: dict | None = None):
        self._stop_heartbeat(job_id)
        pipe = self.client.pipeline()
        pipe.lrem(self.processing, 1, job_id)
        pipe.delete(_lease_key(job_id))
        pipe.sadd(QueueNames.PROCESSED, job_id)
        if result:
            pipe.set(f"repomind:job:result:{job_id}", json.dumps(result), ex=DEDUP_TTL_S)
        pipe.execute()

    def nack(self, job_id: str, error: str, requeue: bool = True):
        self._stop_heartbeat(job_id)
        raw = self.client.get(_job_key(job_id))
        job = json.loads(raw) if raw else None
        pipe = self.client.pipeline()  # MULTI/EXEC: leaving "processing" and re-queueing happen together
        pipe.lrem(self.processing, 1, job_id)
        pipe.delete(_lease_key(job_id))
        if job:
            job["last_error"] = error
            pipe.set(_job_key(job_id), json.dumps(job), ex=JOB_TTL_S)
            retry = requeue and job.get("attempts", 0) < MAX_ATTEMPTS
            pipe.lpush(self.queue_name if retry else QueueNames.DEAD_LETTER, job_id)
        pipe.execute()

    def recover_stale(self) -> int:
        """Re-queue jobs whose worker stopped renewing the lease. Returns how many were moved."""
        stuck = self.client.lrange(self.processing, 0, -1)
        self._orphans = {j: t for j, t in self._orphans.items() if j in stuck}
        moved, now = 0, self.clock()
        for job_id in stuck:
            if self.client.exists(_lease_key(job_id)):
                self._orphans.pop(job_id, None)
                continue
            # Wait one lease period: another consumer may have just taken the job and not set its lease yet.
            if now - self._orphans.setdefault(job_id, now) < self.lease_ttl:
                continue
            raw = self.client.get(_job_key(job_id))
            exhausted = not raw or json.loads(raw).get("attempts", 0) >= MAX_ATTEMPTS
            target = QueueNames.DEAD_LETTER if exhausted else self.queue_name
            if self.client.eval(_RECLAIM, 3, _lease_key(job_id), self.processing, target, job_id):
                logger.warning("recovered job %s from a dead worker -> %s", job_id, target)
                moved += 1
        return moved

    def _start_heartbeat(self, job_id: str) -> None:
        stop = self._heartbeats[job_id] = threading.Event()

        def beat() -> None:
            while not stop.wait(self.lease_ttl / 3):
                try:
                    self.client.set(_lease_key(job_id), "1", ex=self.lease_ttl)
                except Exception:
                    logger.warning("could not renew the lease of job %s", job_id)

        threading.Thread(target=beat, daemon=True).start()

    def _stop_heartbeat(self, job_id: str) -> None:
        stop = self._heartbeats.pop(job_id, None)
        if stop:
            stop.set()

    def get_depth(self) -> int:
        return self.client.llen(self.queue_name)
