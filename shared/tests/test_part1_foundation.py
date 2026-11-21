import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.analyzer import analyze_project, parse_package_json, parse_requirements, parse_go_mod
from repomind_common.errors import InvalidGitHubUrl, RepositoryTooLarge, UnsafeArchive
from repomind_common.git_utils import normalize_repo_input
from repomind_common.github import parse_github_url, safe_extract_zip, safe_join, strip_single_root
from repomind_common.ignore import IgnoreRules, looks_binary
from repomind_common.languages import detect_language
from repomind_common.secrets_scan import find_secrets, is_secret_file, redact_secrets


class GitHubUrlTests(unittest.TestCase):
    def test_valid_forms(self):
        for raw in ("https://github.com/pallets/click", "http://www.github.com/pallets/click/",
                    "github.com/pallets/click.git", "pallets/click", "  https://github.com/pallets/click  "):
            p = parse_github_url(raw)
            self.assertEqual((p.owner, p.name), ("pallets", "click"), raw)
            self.assertEqual(p.clone_url, "https://github.com/pallets/click.git")

    def test_tree_ref(self):
        p = parse_github_url("https://github.com/o/r/tree/feature/login")
        self.assertEqual(p.ref, "feature/login")

    def test_dotted_repo_names(self):
        self.assertEqual(parse_github_url("https://github.com/vercel/next.js").name, "next.js")

    def test_rejects_bad_input(self):
        bad = ["", "   ", "https://gitlab.com/a/b", "https://github.com/a", "https://github.com/",
               "https://u:p@github.com/a/b", "javascript:alert(1)", "ftp://github.com/a/b",
               "https://github.com/a/..", "https://github.com.evil.io/a/b", "https://evil.io/github.com/a/b",
               "https://github.com/-bad/repo", "https://github.com/a/b c", "https://github.com/a/b/tree/../../etc",
               "https://github.com:8080/a/b", None, 123]
        for raw in bad:
            with self.assertRaises(InvalidGitHubUrl, msg=str(raw)):
                parse_github_url(raw)  # type: ignore[arg-type]

    def test_normalize_repo_input_shim(self):
        self.assertEqual(normalize_repo_input(url="o/r", default_branch="dev")[:3],
                         ("o", "r", "https://github.com/o/r.git"))
        self.assertEqual(normalize_repo_input(owner="o", name="r")[3], "main")
        with self.assertRaises(InvalidGitHubUrl):
            normalize_repo_input()


class SecretsTests(unittest.TestCase):
    def test_detects_and_redacts(self):
        text = ('AWS = "AKIAIOSFODNN7EXAMPLE"\n'
                'token = "ghp_' + "a" * 36 + '"\n'
                'db = "postgres://admin:s3cretpass@db.local/app"\n'
                'api_key = "abcd1234efgh5678"\n'
                '-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----\n')
        clean, findings = redact_secrets(text)
        kinds = {f.kind for f in findings}
        self.assertTrue({"aws_access_key", "github_token", "url_credentials", "generic_assignment", "private_key"} <= kinds)
        for leaked in ("AKIAIOSFODNN7EXAMPLE", "s3cretpass", "abcd1234efgh5678", "MIIEow"):
            self.assertNotIn(leaked, clean)
        self.assertIn("postgres://admin:", clean)  # structure preserved

    def test_ignores_placeholders_and_env_lookups(self):
        text = 'password = "changeme"\nkey = os.environ["API_KEY"]\napi_key = "<your-key>"\nsecret = "${SECRET}"'
        self.assertEqual(find_secrets(text), [])

    def test_secret_files(self):
        self.assertTrue(is_secret_file(".env"))
        self.assertTrue(is_secret_file("config/.env.production"))
        self.assertTrue(is_secret_file("keys/server.pem"))
        self.assertFalse(is_secret_file(".env.example"))
        self.assertFalse(is_secret_file("src/env.ts"))


class IgnoreTests(unittest.TestCase):
    def setUp(self):
        self.r = IgnoreRules()

    def test_default_skips(self):
        cases = {
            "node_modules/x/index.js": "ignored_dir", "dist/app.js": "ignored_dir", ".next/server.js": "ignored_dir",
            "logo.png": "binary", "yarn.lock": "ignored_pattern", "package-lock.json": "ignored_pattern",
            "app.min.js": "ignored_pattern", ".env": "secret_file", "notes.xyz": "unsupported_type",
        }
        for path, reason in cases.items():
            self.assertEqual(self.r.skip_reason(path, 100), reason, path)
        self.assertIsNone(self.r.skip_reason("src/app.ts", 100))
        self.assertIsNone(self.r.skip_reason(".env.example", 100))
        self.assertIsNone(self.r.skip_reason("Dockerfile", 100))
        self.assertEqual(self.r.skip_reason("src/a.ts", 10 * 1024 * 1024), "too_large")
        self.assertEqual(self.r.skip_reason("src/a.ts", 0), "empty")

    def test_overrides_are_configurable(self):
        self.r.apply_overrides({"ignored_dirs": ["legacy"], "ignored_globs": ["*.md"], "max_file_size_kb": 1,
                                "include_globs": ["src/*"], "bogus": 1})
        self.assertEqual(self.r.skip_reason("legacy/a.py", 10), "ignored_dir")
        self.assertEqual(self.r.skip_reason("README.md", 10), "ignored_pattern")
        self.assertEqual(self.r.skip_reason("src/a.py", 5000), "too_large")
        self.assertEqual(self.r.skip_reason("lib/a.py", 10), "not_included")
        self.assertIsNone(self.r.skip_reason("src/a.py", 10))
        self.assertIn("legacy", self.r.to_dict()["ignored_dirs"])

    def test_generated_and_binary_sniffing(self):
        self.assertTrue(self.r.is_generated("// Code generated by protoc. DO NOT EDIT."))
        self.assertFalse(self.r.is_generated("def main(): pass"))
        self.assertTrue(looks_binary(b"\x89PNG\r\n\x1a\n\x00\x00"))
        self.assertFalse(looks_binary(b"print('hello')\n"))

    def test_language_detection(self):
        self.assertEqual(detect_language("a/b.py"), "python")
        self.assertEqual(detect_language("Dockerfile"), "dockerfile")
        self.assertEqual(detect_language("x.tsx"), "tsx")
        self.assertIsNone(detect_language("a.unknownext"))


def _make_zip(path: Path, entries: list[tuple[str, bytes, int | None]]):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            if mode is not None:
                info.external_attr = mode << 16
            zf.writestr(info, data)


class ArchiveSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_extracts_normal_archive(self):
        z = self.tmp / "ok.zip"
        _make_zip(z, [("repo-main/src/a.py", b"print(1)", None), ("repo-main/README.md", b"# hi", None)])
        n = safe_extract_zip(z, self.tmp / "out", max_total_bytes=10_000, max_files=100)
        self.assertEqual(n, 2)
        root = strip_single_root(self.tmp / "out")
        self.assertEqual(root.name, "repo-main")
        self.assertTrue((root / "src" / "a.py").exists())

    def test_rejects_path_traversal(self):
        for evil in ("../escape.txt", "repo/../../escape.txt", "/etc/passwd", "C:/Windows/x.txt"):
            z = self.tmp / "evil.zip"
            _make_zip(z, [(evil, b"x", None)])
            with self.assertRaises(UnsafeArchive, msg=evil):
                safe_extract_zip(z, self.tmp / "out2", max_total_bytes=10_000, max_files=100)
        self.assertFalse((self.tmp / "escape.txt").exists())

    def test_symlinks_are_not_materialized(self):
        z = self.tmp / "sym.zip"
        _make_zip(z, [("repo/link", b"/etc/passwd", stat.S_IFLNK | 0o777), ("repo/a.py", b"x=1", None)])
        n = safe_extract_zip(z, self.tmp / "out3", max_total_bytes=10_000, max_files=100)
        self.assertEqual(n, 1)
        self.assertFalse(os.path.lexists(self.tmp / "out3" / "repo" / "link"))

    def test_size_and_count_limits(self):
        z = self.tmp / "big.zip"
        _make_zip(z, [("r/a.txt", b"x" * 5000, None), ("r/b.txt", b"x" * 5000, None)])
        with self.assertRaises(RepositoryTooLarge):
            safe_extract_zip(z, self.tmp / "out4", max_total_bytes=6000, max_files=100)

    def test_corrupt_archive(self):
        z = self.tmp / "bad.zip"
        z.write_bytes(b"not a zip")
        with self.assertRaises(UnsafeArchive):
            safe_extract_zip(z, self.tmp / "out5", max_total_bytes=10_000, max_files=100)

    def test_safe_join_blocks_traversal(self):
        root = self.tmp / "repo"
        root.mkdir()
        (root / "a.txt").write_text("x")
        self.assertEqual(safe_join(root, "a.txt"), (root / "a.txt").resolve())
        self.assertEqual(safe_join(root, "/a.txt"), (root / "a.txt").resolve())
        for bad in ("../x", "a/../../x", "/../../etc/passwd"):
            with self.assertRaises(UnsafeArchive, msg=bad):
                safe_join(root, bad)


class ManifestParserTests(unittest.TestCase):
    def test_package_json(self):
        deps, dev, scripts, name = parse_package_json(json.dumps(
            {"name": "x", "dependencies": {"next": "1", "react": "1"}, "devDependencies": {"jest": "1"}, "scripts": {"build": "next build"}}))
        self.assertEqual((deps, dev, name), (["next", "react"], ["jest"], "x"))
        self.assertEqual(scripts["build"], "next build")
        self.assertEqual(parse_package_json("{not json"), ([], [], {}, None))

    def test_requirements(self):
        self.assertEqual(parse_requirements("FastAPI==0.1\n# c\nsqlalchemy[asyncio]>=2\n-r other.txt\nPyJWT\n"),
                         ["fastapi", "pyjwt", "sqlalchemy"])

    def test_go_mod(self):
        self.assertEqual(parse_go_mod("module x\nrequire (\n\tgithub.com/gin-gonic/gin v1.9\n)\nrequire github.com/a/b v1\n"),
                         ["github.com/a/b", "github.com/gin-gonic/gin"])


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

        def w(rel, content="x = 1\n"):
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)

        w("package.json", json.dumps({"dependencies": {"next": "15", "react": "19", "express": "4"},
                                      "devDependencies": {"jest": "29", "typescript": "5"},
                                      "scripts": {"build": "next build"}}))
        w("pnpm-lock.yaml", "lock")
        w("README.md", "# Demo")
        w("Dockerfile", "FROM node:20")
        w("next.config.js", "module.exports = {}")
        w("src/components/Button.tsx", "export const Button = () => null\n")
        w("src/routes/auth.ts", "export function login() {}\n")
        w("src/services/auth.ts", "export function authenticate() {}\n")
        w("src/middleware/auth.ts", "export const guard = (a) => a\n")
        w("src/models/user.ts", "export interface User {}\n")
        w("src/index.ts", "console.log(1)\n")
        w("tests/auth.test.ts", "test('x', () => {})\n")
        w("examples/demo/package.json", "{}")
        w("node_modules/dep/index.js", "module.exports = 1\n")
        w(".env", "SECRET=abc\n")
        w(".env.example", "SECRET=\n")
        w(".github/workflows/ci.yml", "name: ci\n")
        (self.root / "logo.png").write_bytes(b"\x89PNG\x00\x00")

    def test_analysis(self):
        a = analyze_project(self.root)
        self.assertEqual(a.primary_language, "typescript")
        names = {f["name"] for f in a.frameworks}
        self.assertTrue({"Next.js", "React", "Express", "Jest"} <= names)
        self.assertTrue(all("evidence" in f and "package.json" in f["evidence"] for f in a.frameworks))
        self.assertIn("pnpm", a.package_managers)
        self.assertEqual(a.manifests, ["package.json"])  # examples/ manifest ignored
        self.assertIn("src/index.ts", a.entry_points)
        self.assertEqual(a.test_file_count, 1)
        self.assertIn("README.md", a.docs)
        self.assertIn("Dockerfile", a.deploy_files)
        self.assertIn("next.config.js", a.config_files)
        self.assertIn(".github/workflows/ci.yml", a.ci_files)
        self.assertIn("full-stack web application", a.project_types)
        for role in ("frontend", "api", "services", "middleware", "data", "tests"):
            self.assertIn(role, a.roles, role)
        self.assertIn("src/services", a.roles["services"])
        self.assertTrue(any("next build" in b for b in a.build_systems))

    def test_never_counts_ignored_or_secret_files_as_source(self):
        a = analyze_project(self.root)
        self.assertEqual(a.skipped.get("secret_file"), 1)
        self.assertEqual(a.skipped.get("binary"), 1)
        self.assertNotIn("node_modules", " ".join(a.role_files.get("utils", [])))
        self.assertEqual(sum(a.languages.values()) > 0, True)


if __name__ == "__main__":
    unittest.main()
