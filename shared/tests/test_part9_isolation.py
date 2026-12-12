"""Per-user isolation, exercised through the real HTTP routes. Needs the API requirements installed."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))

try:
    import httpx
    from app.deps import Services
    from app.main import app
    from repomind_common.auth import COOKIE_NAME, sign_session
    from repomind_common.config import get_settings
except ImportError:  # the rest of the suite runs without any third-party package
    httpx = None

from repomind_common.ai.extractive import ExtractiveProvider
from repomind_common.services.chat import ChatService
from repomind_common.services.ratelimit import RateLimiter
from tests.test_part5_services import Fixture

ALICE = {"id": "00000000-0000-0000-0000-00000000000a", "email": "alice@example.com"}
BOB = {"id": "00000000-0000-0000-0000-00000000000b", "email": "bob@example.com"}
URL = "https://github.com/acme/shop"


@unittest.skipIf(httpx is None, "needs api/requirements.txt")
class IsolationTests(Fixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        s = get_settings()
        for name, value in (("google_client_id", "test-client"), ("session_secret", "x" * 40), ("allowed_emails", [])):
            self.addCleanup(setattr, s, name, getattr(s, name))
            setattr(s, name, value)
        llm = ExtractiveProvider()
        app.state.services = Services(
            store=self.store, repos=self.svc, chat=ChatService(self.store, self.svc.retriever, llm, settings=self.s),
            limiter=RateLimiter(None, enabled=False), llm=llm, embedder=None)
        self.alice, self.bob = self.client(ALICE), self.client(BOB)
        self.addAsyncCleanup(self.alice.aclose)
        self.addAsyncCleanup(self.bob.aclose)

    def client(self, user):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                 cookies={COOKIE_NAME: sign_session(user)})

    async def add(self, client, **body):
        """Add the fixture repository as this user and finish any indexing job it starts."""
        res = await client.post("/api/repositories", json={"url": URL, **body})
        if res.is_success and res.json()["job_started"]:
            await self.h.pipeline().run(res.json()["job"]["id"])
        return res

    async def ask(self, client, rid):
        res = await client.post(f"/api/repositories/{rid}/chat", json={"message": "how is auth done", "stream": False})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["meta"]["conversation_id"]

    async def names(self, client):
        return [r["full_name"] for r in (await client.get("/api/repositories")).json()["repositories"]]

    async def test_other_users_cannot_see_or_touch_a_repository(self):
        rid = (await self.add(self.alice)).json()["repository"]["id"]
        self.assertEqual(await self.names(self.bob), [])
        base = f"/api/repositories/{rid}"
        for method, path, body in (
                ("GET", base, None), ("DELETE", base, None), ("GET", base + "/files", None),
                ("GET", base + "/files/README.md", None), ("GET", base + "/architecture", None),
                ("POST", base + "/search", {"query": "auth"}), ("POST", base + "/index", {}),
                ("POST", base + "/scan", {}), ("POST", base + "/index/cancel", None),
                ("GET", base + "/index/status", None), ("GET", base + "/conversations", None),
                ("POST", base + "/chat", {"message": "hi"})):
            res = await self.bob.request(method, path, json=body)
            self.assertEqual(res.status_code, 404, f"{method} {path} -> {res.status_code}")
        self.assertEqual(await self.names(self.alice), ["acme/shop"])

    async def test_shared_repository_keeps_conversations_private(self):
        rid = (await self.add(self.alice)).json()["repository"]["id"]
        self.assertTrue((await self.add(self.bob)).is_success)
        self.assertEqual(await self.names(self.bob), ["acme/shop"])
        conv = await self.ask(self.alice, rid)
        path = f"/api/repositories/{rid}/conversations"
        self.assertEqual((await self.bob.get(path)).json()["conversations"], [])
        self.assertEqual((await self.bob.get(f"{path}/{conv}")).status_code, 404)
        self.assertEqual((await self.bob.patch(f"{path}/{conv}", json={"title": "mine"})).status_code, 404)
        self.assertEqual((await self.bob.delete(f"{path}/{conv}")).status_code, 404)
        res = await self.bob.post(f"/api/repositories/{rid}/chat",
                                  json={"message": "and?", "conversation_id": conv, "stream": False})
        self.assertEqual(res.status_code, 404)
        self.assertEqual((await self.alice.get(f"{path}/{conv}")).status_code, 200)

    async def test_a_member_cannot_change_what_others_see(self):
        rid = (await self.add(self.alice)).json()["repository"]["id"]
        await self.add(self.bob)
        base = f"/api/repositories/{rid}"
        res = await self.bob.post(base + "/index", json={"settings": {"filters": {"max_file_size_kb": 1}}})
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual((await self.bob.post(base + "/scan", json={})).status_code, 409)
        res = await self.bob.post("/api/repositories", json={"url": URL + "/tree/other-branch"})
        self.assertEqual(res.status_code, 409, res.text)

    async def test_refused_add_does_not_grant_access(self):
        rid = (await self.add(self.alice)).json()["repository"]["id"]
        await self.bob.post("/api/repositories", json={"url": URL + "/tree/other-branch"})
        self.assertEqual((await self.bob.get(f"/api/repositories/{rid}")).status_code, 404)

    async def test_delete_removes_only_your_copy_until_you_are_the_last(self):
        rid = (await self.add(self.alice)).json()["repository"]["id"]
        await self.add(self.bob)
        await self.ask(self.bob, rid)
        self.assertEqual((await self.bob.delete(f"/api/repositories/{rid}")).status_code, 200)
        self.assertEqual(await self.names(self.bob), [])
        self.assertEqual(await self.names(self.alice), ["acme/shop"])
        self.assertEqual(self.store.conversations, {})
        self.assertEqual((await self.alice.delete(f"/api/repositories/{rid}")).status_code, 200)
        self.assertEqual(self.store.repos, {})

    async def test_signed_out_requests_are_rejected(self):
        anonymous = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(anonymous.aclose)
        self.assertEqual((await anonymous.get("/api/repositories")).status_code, 401)


del Fixture  # so unittest does not collect the imported base class again

if __name__ == "__main__":
    unittest.main()
