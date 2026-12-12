"""The ownership, webhook and docs SQL against a real Postgres with pgvector.

Skipped unless TEST_DATABASE_URL is set. Run it on its own, because the API reads its settings on import:

    TEST_DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/db python -m unittest tests.test_part10_postgres
"""

import hashlib
import hmac
import importlib.util
import json
import os
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "shared"), str(ROOT / "api")]

URL = os.environ.get("TEST_DATABASE_URL", "")
SECRET = "integration-webhook-secret"

if URL:
    os.environ.update(DATABASE_URL=URL, GOOGLE_CLIENT_ID="test-client", SESSION_SECRET="x" * 40,
                      RATE_LIMIT_ENABLED="false", GITHUB_WEBHOOK_SECRET=SECRET)


@unittest.skipUnless(URL, "set TEST_DATABASE_URL to run")
class PostgresTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.database import async_session, engine, init_db
        from app.deps import Services
        from app.main import app
        from repomind_common.services.ratelimit import RateLimiter
        from repomind_common.services.repositories import RepositoryService
        from repomind_common.services.store import PgApiStore

        await init_db()
        self.addAsyncCleanup(engine.dispose)
        self.sessions, self.app = async_session, app
        self.store = PgApiStore(async_session)
        self.queued: list[str] = []

        async def enqueue_index(*_):
            return None

        class Queue:
            async def enqueue(_, job_type, payload, idempotency_key=None):
                self.queued.append(job_type.value)
                return str(uuid.uuid4())

        app.state.queue = Queue()
        app.state.services = Services(store=self.store, repos=RepositoryService(self.store, enqueue_index), chat=None,
                                      limiter=RateLimiter(None, enabled=False), llm=None, embedder=None)

        self.tag = uuid.uuid4().hex[:8]
        self.alice, self.bob = await self.user("alice"), await self.user("bob")
        repo, _ = await self.store.create_repository(
            owner="acme", name="shop" + self.tag, github_url="https://github.com/acme/shop" + self.tag,
            default_branch="main", description=None, html_url=None, stars=0, size_kb=1, commit_sha="a" * 40,
            settings={})
        self.rid = repo["id"]
        await self.store.add_member(self.rid, self.alice)

    async def sql(self, statement, **params):
        from sqlalchemy import text

        async with self.sessions() as db:
            value = (await db.execute(text(statement), params)).scalar_one()
            await db.commit()
        return value

    async def user(self, name):
        return await self.sql("INSERT INTO users (google_sub, email) VALUES (:s, :e) RETURNING CAST(id AS text)",
                              s=name + self.tag, e=f"{name}{self.tag}@example.com")

    def client(self, user_id=None):
        import httpx
        from repomind_common.auth import COOKIE_NAME, sign_session

        cookies = {COOKIE_NAME: sign_session({"id": user_id, "email": user_id + "@example.com"})} if user_id else {}
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test", cookies=cookies)
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_membership_and_conversation_queries(self):
        store, rid, alice, bob = self.store, self.rid, self.alice, self.bob
        await store.add_member(rid, alice)  # adding twice is harmless
        self.assertTrue(await store.is_member(rid, alice))
        self.assertFalse(await store.is_member(rid, bob))
        self.assertFalse(await store.has_other_members(rid, alice))
        self.assertTrue(await store.has_other_members(rid, bob))
        self.assertEqual([r["id"] for r in await store.list_repositories(user_id=alice)], [rid])
        self.assertEqual(await store.list_repositories(user_id=bob), [])
        self.assertIn(rid, [r["id"] for r in await store.list_repositories()])

        cid = (await store.create_conversation(rid, "t", alice))["id"]
        await store.add_message(cid, "user", "hello")
        self.assertIsNotNone(await store.get_conversation(rid, cid, alice))
        self.assertIsNone(await store.get_conversation(rid, cid, bob))
        self.assertEqual(len(await store.list_conversations(rid, user_id=alice)), 1)
        self.assertEqual(await store.list_conversations(rid, user_id=bob), [])
        self.assertFalse(await store.rename_conversation(rid, cid, "x", bob))
        self.assertTrue(await store.rename_conversation(rid, cid, "x", alice))
        self.assertFalse(await store.delete_conversation(rid, cid, bob))
        await store.remove_member(rid, alice)
        self.assertIsNone(await store.get_conversation(rid, cid))

    async def test_nothing_is_restricted_when_sign_in_is_off(self):
        from repomind_common.config import get_settings

        settings = get_settings()
        self.addCleanup(setattr, settings, "google_client_id", settings.google_client_id)
        settings.google_client_id = ""
        anonymous = self.client()
        self.assertGreaterEqual((await anonymous.get("/api/auth/me")).json()["stats"]["repositories"], 1)
        self.assertEqual((await anonymous.get("/api/reviews")).status_code, 200)
        self.assertEqual((await anonymous.get(f"/api/docs/{self.rid}")).json(), [])

    async def test_webhook_is_recorded_once(self):
        body = json.dumps({"ref": "refs/heads/main", "after": "b" * 40,
                           "repository": {"full_name": "acme/shop" + self.tag, "default_branch": "main"}}).encode()
        headers = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "d-" + self.tag,
                   "X-Hub-Signature-256": "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()}
        anonymous = self.client()
        first = await anonymous.post("/webhooks/github", content=body, headers=headers)
        again = await anonymous.post("/webhooks/github", content=body, headers=headers)
        unsigned = await anonymous.post("/webhooks/github", content=body)
        self.assertEqual(first.json()["status"], "accepted", first.text)
        self.assertEqual(again.json()["status"], "duplicate")
        self.assertEqual(unsigned.status_code, 401)
        self.assertEqual(self.queued, ["index_repo", "generate_docs"])

    async def test_docs_and_reviews_follow_repository_access(self):
        spec = importlib.util.spec_from_file_location(  # the worker's package is also called "app"
            "docs_generator", ROOT / "worker" / "app" / "docs_generator.py")
        docs_generator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(docs_generator)

        class Gateway:
            async def complete(self, *args, **kwargs):
                return "draft"

        event = await self.sql("INSERT INTO webhook_events (delivery_id, event_type, payload) "
                               "VALUES (:d, 'push', '{}') RETURNING CAST(id AS text)", d="docs-" + self.tag)
        args = (self.sessions, Gateway(), uuid.UUID(self.rid), uuid.UUID(event), "acme/shop", ["changelog", "adr"])
        self.assertEqual(len((await docs_generator.write_docs(*args))["generated"]), 2)
        self.assertEqual((await docs_generator.write_docs(*args))["generated"], [])

        alice, bob = self.client(self.alice), self.client(self.bob)
        docs = (await alice.get(f"/api/docs/{self.rid}")).json()
        self.assertEqual(len(docs), 2)
        doc = docs[0]["id"]
        review = await self.sql(
            "INSERT INTO pull_request_reviews (repository_id, pr_number, head_sha, status) "
            "VALUES (CAST(:r AS uuid), 1, :h, 'completed') RETURNING CAST(id AS text)", r=self.rid, h="c" * 40)

        for response in (await bob.get(f"/api/docs/{self.rid}"), await bob.get(f"/api/docs/detail/{doc}"),
                         await bob.post(f"/api/docs/{doc}/approve", json={}),
                         await bob.get(f"/api/reviews/{review}"), await bob.delete(f"/api/reviews/{review}"),
                         await bob.get(f"/api/reviews/changes?repo_id={self.rid}")):
            self.assertEqual(response.status_code, 404, response.text)
        self.assertEqual((await bob.get("/api/reviews")).json(), [])
        self.assertEqual(set((await bob.get("/api/auth/me")).json()["stats"].values()), {0})

        await alice.post(f"/api/docs/{doc}/approve", json={"approved_by": "someone else"})
        self.assertEqual((await alice.get(f"/api/docs/detail/{doc}")).json()["approved_by"],
                         self.alice + "@example.com")
        self.assertEqual(len((await alice.get("/api/reviews")).json()), 1)
        stats = (await alice.get("/api/auth/me")).json()["stats"]
        self.assertEqual((stats["repositories"], stats["reviews"]), (1, 1))

        await self.store.add_member(self.rid, self.bob)
        self.assertEqual((await bob.delete(f"/api/reviews/{review}")).status_code, 409)
        await self.store.remove_member(self.rid, self.alice)
        self.assertEqual((await bob.delete(f"/api/reviews/{review}")).status_code, 200)


if __name__ == "__main__":
    unittest.main()
