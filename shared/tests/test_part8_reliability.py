"""Job queue crash recovery and webhook processing. Queue tests need fakeredis[lua] (see requirements-dev.txt)."""

import hashlib
import hmac
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import fakeredis
    import lupa  # noqa: F401  (fakeredis needs it to run Lua scripts)
    from repomind_common import queue as q
    from repomind_common.errors import QueueUnavailable
    from repomind_common.services.webhooks import PLACEHOLDER_SECRET, plan_jobs, process_delivery, verify_signature
except ImportError:  # the rest of the suite runs without any third-party package
    fakeredis = None

needs_redis = unittest.skipIf(fakeredis is None, "needs redis and fakeredis[lua]")


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@needs_redis
class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server = fakeredis.FakeServer()
        self.redis = fakeredis.FakeRedis(server=server, decode_responses=True)
        self.queue = q.JobQueue("redis://unused")
        self.queue._async_client = fakeredis.FakeAsyncRedis(server=server, decode_responses=True)
        self.clock = Clock()

    def consumer(self):
        c = q.SyncJobConsumer(q.QueueNames.INDEX, "redis://unused", client=self.redis, clock=self.clock)
        self.addCleanup(lambda: [e.set() for e in c._heartbeats.values()])
        return c

    async def enqueue(self, key=None):
        return await self.queue.enqueue(q.JobType.INDEX_REPO, {"n": 1}, idempotency_key=key)

    def depth(self, name):
        return self.redis.llen(name)

    def kill(self, job_id):
        """What Redis looks like once a dead worker's lease has expired."""
        self.redis.delete(f"repomind:lease:{job_id}")

    async def test_idempotency_key_queues_one_job(self):
        first = await self.enqueue("push:abc")
        self.assertEqual(await self.enqueue("push:abc"), first)
        self.assertEqual(self.depth(q.QueueNames.INDEX), 1)

    async def test_job_stays_in_processing_until_acked(self):
        job_id = await self.enqueue()
        worker = self.consumer()
        self.assertEqual(worker.consume(timeout=1)["job_id"], job_id)
        self.assertEqual(self.redis.lrange(worker.processing, 0, -1), [job_id])
        worker.ack(job_id, {"ok": True})
        self.assertEqual(self.depth(worker.processing), 0)
        self.assertEqual(self.depth(q.QueueNames.INDEX), 0)

    async def test_crashed_workers_job_is_recovered_after_the_grace_period(self):
        job_id = await self.enqueue()
        self.consumer().consume(timeout=1)  # never acked: the worker "dies"
        self.kill(job_id)
        other = self.consumer()
        self.assertEqual(other.recover_stale(), 0)  # first sighting only
        self.clock.now += q.LEASE_TTL_S
        self.assertEqual(other.recover_stale(), 1)
        job = other.consume(timeout=1)
        self.assertEqual((job["job_id"], job["attempts"]), (job_id, 2))

    async def test_live_job_is_left_alone(self):
        await self.enqueue()
        self.consumer().consume(timeout=1)
        other = self.consumer()
        for _ in range(3):
            self.assertEqual(other.recover_stale(), 0)
            self.clock.now += q.LEASE_TTL_S

    async def test_job_that_keeps_killing_workers_is_dead_lettered(self):
        job_id = await self.enqueue()
        for _ in range(q.MAX_ATTEMPTS):
            worker = self.consumer()
            self.assertIsNotNone(worker.consume(timeout=1))
            self.kill(job_id)
            worker.recover_stale()
            self.clock.now += q.LEASE_TTL_S
            worker.recover_stale()
        self.assertEqual(self.redis.lrange(q.QueueNames.DEAD_LETTER, 0, -1), [job_id])
        self.assertEqual(self.depth(q.QueueNames.INDEX), 0)

    async def test_failures_retry_then_dead_letter(self):
        job_id = await self.enqueue()
        worker = self.consumer()
        for _ in range(q.MAX_ATTEMPTS):
            self.assertIsNotNone(worker.consume(timeout=1))
            worker.nack(job_id, "boom")
        self.assertEqual(self.redis.lrange(q.QueueNames.DEAD_LETTER, 0, -1), [job_id])
        self.assertEqual((self.depth(q.QueueNames.INDEX), self.depth(worker.processing)), (0, 0))


class Store:
    def __init__(self):
        self.events = {}

    async def get_event(self, delivery_id):
        return self.events.get(delivery_id)

    async def create_event(self, delivery_id, event_type, payload):
        self.events[delivery_id] = {"id": "e1", "processed": False, "repository_id": "r1",
                                    "full_name": "acme/shop", "default_branch": "main"}
        return self.events[delivery_id]

    async def mark_processed(self, delivery_id):
        self.events[delivery_id]["processed"] = True


class Queue:
    def __init__(self):
        self.keys, self.fail_after = [], None

    async def enqueue(self, job_type, payload, idempotency_key=None):
        if self.fail_after is not None and len(self.keys) >= self.fail_after:
            raise ConnectionError("redis down")
        if idempotency_key not in self.keys:
            self.keys.append(idempotency_key)
        return idempotency_key


def jobs(event_type, payload):
    planned = plan_jobs(event_type, payload, repo_id="r1", full_name="acme/shop", default_branch="main",
                        event_id="e1", delivery_id="d1")
    return [t.value for t, _, _ in planned]


@needs_redis
class WebhookTests(unittest.IsolatedAsyncioTestCase):
    def test_signature(self):
        sign = lambda secret: "sha256=" + hmac.new(secret.encode(), b"{}", hashlib.sha256).hexdigest()
        self.assertTrue(verify_signature(b"{}", sign("s3cret"), "s3cret"))
        self.assertFalse(verify_signature(b"{}", sign("other"), "s3cret"))
        self.assertFalse(verify_signature(b"{}", None, "s3cret"))
        self.assertFalse(verify_signature(b"{}", None, PLACEHOLDER_SECRET))
        self.assertFalse(verify_signature(b"{}", sign(PLACEHOLDER_SECRET), PLACEHOLDER_SECRET))
        self.assertFalse(verify_signature(b"{}", sign(""), ""))

    def test_event_to_jobs(self):
        push = {"ref": "refs/heads/main", "after": "abc"}
        self.assertEqual(jobs("push", push), ["index_repo", "generate_docs"])
        self.assertEqual(jobs("push", {**push, "ref": "refs/heads/feature"}), ["index_repo"])
        self.assertEqual(jobs("push", {**push, "ref": "refs/tags/v1"}), [])
        self.assertEqual(jobs("push", {**push, "deleted": True}), [])
        self.assertEqual(jobs("pull_request", {"action": "opened", "pull_request": {}}), ["review_pr"])
        self.assertEqual(jobs("pull_request", {"action": "closed"}), [])
        self.assertEqual(jobs("release", {"action": "published"}), ["generate_docs"])
        self.assertEqual(jobs("release", {"action": "edited"}), [])
        self.assertEqual(jobs("ping", {}), [])

    async def test_redelivery_after_a_failed_enqueue_completes_the_work(self):
        store, queue = Store(), Queue()
        call = lambda: process_delivery(store, queue, event_type="push", delivery_id="d1",
                                        payload={"ref": "refs/heads/main", "after": "abc"})
        queue.fail_after = 1  # the index job gets in, the docs job does not
        with self.assertRaises(QueueUnavailable):
            await call()
        self.assertFalse(store.events["d1"]["processed"])

        queue.fail_after = None
        self.assertEqual((await call())["status"], "accepted")
        self.assertEqual(queue.keys, ["push:r1:abc", "docs:e1"])  # nothing queued twice
        self.assertEqual((await call())["status"], "duplicate")


if __name__ == "__main__":
    unittest.main()
