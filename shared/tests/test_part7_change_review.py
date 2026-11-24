import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.services.change_review import (  # noqa: E402
    build_prompt, deterministic_checks, normalise_review, parse_diff, parse_review_json, sort_findings)

DIFF = """diff --git a/api/db.py b/api/db.py
index 111..222 100644
--- a/api/db.py
+++ b/api/db.py
@@ -10,4 +10,7 @@ def connect():
     conn = pool.get()
-    return conn
+    try:
+        cur.execute(f"SELECT * FROM users WHERE name = '{name}'")
+    except:
+        pass
     return conn
diff --git a/web/new.ts b/web/new.ts
new file mode 100644
--- /dev/null
+++ b/web/new.ts
@@ -0,0 +1,2 @@
+const key = "AKIAABCDEFGHIJKLMNOP";
+console.log(key); // TODO remove
diff --git a/old.md b/old.md
deleted file mode 100644
--- a/old.md
+++ /dev/null
@@ -1 +0,0 @@
-gone
"""


class DiffParsingTests(unittest.TestCase):
    def test_files_status_and_new_line_numbers(self):
        files = parse_diff(DIFF)
        self.assertEqual([(f.path, f.status) for f in files],
                         [("api/db.py", "modified"), ("web/new.ts", "added"), ("old.md", "deleted")])
        db = files[0]
        self.assertEqual([n for n, _ in db.added], [11, 12, 13, 14])
        self.assertEqual(db.removed, 1)
        self.assertEqual(files[1].added[0], (1, 'const key = "AKIAABCDEFGHIJKLMNOP";'))


class StaticCheckTests(unittest.TestCase):
    def test_findings_point_at_real_lines(self):
        found = {(f["file"], f["line"], f["category"]) for f in deterministic_checks(parse_diff(DIFF))}
        self.assertIn(("api/db.py", 12, "security"), found)       # SQL via f-string
        self.assertIn(("api/db.py", 13, "error-handling"), found)  # bare except
        self.assertIn(("web/new.ts", 1, "secret"), found)
        self.assertIn(("web/new.ts", 2, "debugging"), found)
        self.assertIn(("web/new.ts", 2, "maintenance"), found)
        self.assertFalse(any(f[0] == "old.md" for f in found))

    def test_secrets_are_redacted_before_reaching_the_model(self):
        files = parse_diff(DIFF)
        _, user = build_prompt("o/r", "t", DIFF, files, "", deterministic_checks(files))
        self.assertNotIn("AKIAABCDEFGHIJKLMNOP", user)


class AiOutputTests(unittest.TestCase):
    def test_parses_fenced_or_wrapped_json(self):
        self.assertEqual(parse_review_json('```json\n{"summary": "ok"}\n```')["summary"], "ok")
        self.assertEqual(parse_review_json('Here: {"summary": "x"} done')["summary"], "x")
        self.assertEqual(parse_review_json("not json")["summary"], "not json")

    def test_findings_outside_the_diff_are_dropped(self):
        files = parse_diff(DIFF)
        out = normalise_review({"summary": "s", "risk": "extreme", "findings": [
            {"severity": "high", "file": "api/db.py", "line": 12, "message": "SQL injection"},
            {"severity": "weird", "file": "web/new.ts", "line": "2", "message": "m"},
            {"severity": "high", "file": "ghost.py", "line": 1, "message": "invented"},
        ], "test_gaps": [{"file": "ghost.py", "reason": "x"}, {"file": "api/db.py", "reason": "y"}]}, files)
        self.assertEqual([f["file"] for f in out["findings"]], ["api/db.py", "web/new.ts"])
        self.assertEqual(out["findings"][1]["severity"], "info")
        self.assertIsNone(out["findings"][1]["line"])
        self.assertEqual((out["risk"], out["dropped_findings"]), (None, 1))
        self.assertEqual(out["test_gaps"], [{"file": "api/db.py", "reason": "y"}])

    def test_sorted_by_severity(self):
        items = [{"severity": "low", "file": "a"}, {"severity": "critical", "file": "b"}, {"severity": "medium", "file": "a"}]
        self.assertEqual([i["severity"] for i in sort_findings(items)], ["critical", "medium", "low"])


class GitHubCacheTests(unittest.IsolatedAsyncioTestCase):
    """GitHub responses are cached, and a stale copy is served when GitHub refuses (rate limit)."""

    def setUp(self):
        import httpx
        from repomind_common.services import change_review as cr
        self.cr = cr
        cr._CACHE.clear()
        self.calls = []
        self.limited = False

        def handler(request):
            self.calls.append(request.url.path)
            if self.limited:
                return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"})
            if request.url.path.endswith("/commits"):
                return httpx.Response(200, json=[{"sha": "a" * 40, "html_url": "u", "author": {"login": "dev"},
                                                  "commit": {"message": "Fix bug\n\nbody", "author": {"date": "d"}}}])
            return httpx.Response(200, json=[])

        transport = httpx.MockTransport(handler)
        self._orig_client = cr._client
        cr._client = lambda: httpx.AsyncClient(transport=transport)

    def tearDown(self):
        self.cr._client = self._orig_client
        self.cr._CACHE.clear()

    async def test_second_call_uses_cache(self):
        first = await self.cr.list_changes("owner/repo")
        second = await self.cr.list_changes("Owner/Repo")  # case-insensitive key
        self.assertEqual(first, second)
        self.assertEqual(first["commits"][0]["title"], "Fix bug")
        self.assertEqual(len(self.calls), 2)  # commits + pulls, once

    async def test_stale_copy_served_when_rate_limited(self):
        await self.cr.list_changes("owner/repo")
        for key, (ts, val) in list(self.cr._CACHE.items()):  # expire the entry, but keep it as stale
            self.cr._CACHE[key] = (ts - self.cr.LIST_TTL_S - 1, val)
        self.limited = True
        again = await self.cr.list_changes("owner/repo")
        self.assertEqual(again["commits"][0]["sha"], "a" * 40)

    async def test_rate_limit_without_cache_explains_the_fix(self):
        from repomind_common.errors import GitHubRateLimited
        self.limited = True
        with self.assertRaises(GitHubRateLimited) as ctx:
            await self.cr.list_changes("owner/repo")
        self.assertIn("GITHUB_TOKEN", ctx.exception.message)
        self.assertNotIn(".env", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
