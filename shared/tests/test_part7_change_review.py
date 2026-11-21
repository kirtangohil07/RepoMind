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


if __name__ == "__main__":
    unittest.main()
