import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.ast_parser import parse_file
from repomind_common.chunker import Chunk, ChunkConfig, chunk_file, chunk_source, split_windows
from repomind_common.imports import ImportResolver
from repomind_common.scanner import extract_imports, mask_code
from repomind_common.textsearch import build_search_text, identifier_tokens, query_terms, split_identifier


def syms(result):
    return {(s.kind, s.qualified_name): (s.start_line, s.end_line) for s in result.symbols}


PY = '''"""Module doc."""
import os, sys as s
from .utils import helper, other
from fastapi import APIRouter
MAX_RETRIES = 3
router = APIRouter()

@router.post("/api/users", status_code=201)
async def create_user(body: UserIn, db=Depends(get_db)) -> User:
    """Create a user.

    More detail."""
    return await svc.create(body)

class AuthService(Base):
    """Handles auth."""
    @staticmethod
    def hash(pw: str) -> str:
        return pw
    async def login(self, u): pass

if True:
    def conditional(): pass
'''

TS = '''import { a,
  b } from "./lib/x";
import React from 'react';
// import nope from "nope";
export class AuthService extends Base {
  private tokens = new Map();
  async login(user: string, pw: string): Promise<Token> {
    if (!user) { throw new Error("}") }
    return this.issue(user);
  }
  static create() { return new AuthService(); }
}
export const handler = async (req, res) => {
  res.json({ok: true});
};
export function verify(t: string) { return t.length > 0 }
interface User { id: number }
type Id = string | number;
router.post("/api/users", createUser);
const x = cache.get("key");
const tpl = `{{ not code }`;
'''


class PythonParserTests(unittest.TestCase):
    def test_symbols_decorators_routes(self):
        r = parse_file("a.py", PY)
        self.assertEqual(r.parser, "ast")
        s = syms(r)
        self.assertEqual(s[("function", "create_user")], (8, 13))  # starts at the decorator line
        self.assertEqual(s[("class", "AuthService")], (15, 20))
        self.assertEqual(s[("method", "AuthService.hash")], (17, 19))
        self.assertIn(("method", "AuthService.login"), s)
        self.assertIn(("constant", "MAX_RETRIES"), s)
        self.assertIn(("function", "conditional"), s)
        route = next(x for x in r.symbols if x.name == "create_user").meta["route"]
        self.assertEqual(route, {"method": "POST", "path": "/api/users"})
        sig = next(x for x in r.symbols if x.name == "create_user").signature
        self.assertTrue(sig.startswith("async def create_user(") and sig.endswith("-> User"))
        self.assertEqual(next(x for x in r.symbols if x.name == "AuthService").doc, "Handles auth.")

    def test_imports(self):
        deps = {(d.target_name, tuple(d.names)) for d in parse_file("a.py", PY).dependencies}
        self.assertIn(("os", ()), deps)
        self.assertIn((".utils", ("helper", "other")), deps)
        self.assertIn(("fastapi", ("APIRouter",)), deps)

    def test_syntax_error_falls_back(self):
        r = parse_file("old.py", "print 'hi'\nclass A:\n    def f(self):\n        pass\n")
        self.assertEqual(r.parser, "scanner")
        self.assertIn("syntax error", r.error)
        self.assertEqual(syms(r)[("method", "A.f")], (3, 4))

    def test_flask_route_with_methods(self):
        r = parse_file("a.py", "@app.route('/x', methods=['GET', 'POST'])\ndef x(): pass\n")
        self.assertEqual(r.symbols[0].meta["route"], {"method": "GET/POST", "path": "/x"})


class ScannerTests(unittest.TestCase):
    def test_typescript(self):
        r = parse_file("a.ts", TS)
        s = syms(r)
        self.assertEqual(s[("class", "AuthService")][1], 12)
        self.assertEqual(s[("method", "AuthService.login")], (7, 10))  # "}" inside a string is ignored
        self.assertEqual(s[("method", "AuthService.create")], (11, 11))
        self.assertEqual(s[("function", "handler")], (13, 15))
        self.assertEqual(s[("function", "verify")], (16, 16))
        self.assertIn(("interface", "User"), s)
        self.assertIn(("type", "Id"), s)
        self.assertIn(("route", "POST /api/users"), s)
        self.assertNotIn(("route", "GET key"), s)  # cache.get("key") is not a route
        self.assertEqual({d.target_name for d in r.dependencies}, {"./lib/x", "react"})  # commented import ignored

    def test_go(self):
        r = parse_file("m.go", 'package main\nimport (\n "fmt"\n)\ntype S struct { a int }\n'
                               'func (s *S) Start() error {\n r.GET("/health", h)\n return nil\n}\nfunc main() { fmt.Println("}") }\n')
        s = syms(r)
        self.assertEqual(s[("method", "S.Start")], (6, 9))
        self.assertEqual(s[("route", "GET /health")], (7, 7))
        self.assertEqual(s[("function", "main")], (10, 10))
        self.assertEqual([d.target_name for d in r.dependencies], ["fmt"])

    def test_rust_lifetimes_and_impl(self):
        r = parse_file("l.rs", "use std::fmt;\nmod util;\npub struct C { a: u32 }\nimpl C {\n    pub fn new() -> Self { C { a: 1 } }\n"
                               "    fn h<'a>(&'a self, x: &'a str) -> &'a str { x }\n}\npub async fn serve() -> Result<(), E> {\n    let c = '}';\n    Ok(())\n}\n")
        s = syms(r)
        self.assertEqual(s[("impl", "C")], (4, 7))
        self.assertEqual(s[("method", "C.new")], (5, 5))
        self.assertEqual(s[("method", "C.h")], (6, 6))
        self.assertEqual(s[("function", "serve")], (8, 11))
        self.assertIn("mod::util", {d.target_name for d in r.dependencies})

    def test_java_and_csharp_nesting(self):
        j = parse_file("U.java", "package a;\nimport java.util.List;\n@RestController\npublic class U {\n    private final S s;\n"
                                 "    public U(S s) { this.s = s; }\n    @PostMapping(\"/users\")\n    public R<User> create(@RequestBody User u) {\n"
                                 "        if (u == null) { return null; }\n        return ok(u);\n    }\n    static class Inner { void x() {} }\n}\n")
        s = syms(j)
        self.assertEqual(s[("class", "U")], (3, 13))
        self.assertEqual(s[("method", "U.create")], (7, 11))
        self.assertEqual(s[("class", "U.Inner")], (12, 12))
        self.assertIn(("route", "POST /users"), s)
        c = parse_file("A.cs", "using System;\nnamespace App.Web {\n  public class Auth {\n    public async Task<bool> Login(string u) {\n      return true;\n    }\n  }\n}\n")
        self.assertIn(("method", "App.Web.Auth.Login"), syms(c))

    def test_ruby_c_sql(self):
        rb = parse_file("u.rb", "require 'json'\nclass User\n  def initialize(n)\n    @n = n\n  end\n  def self.find(id)\n    id\n  end\nend\n")
        self.assertEqual(syms(rb)[("method", "User.find")], (6, 8))
        self.assertEqual(syms(rb)[("class", "User")], (2, 9))
        c = parse_file("a.c", '#include "util.h"\nstruct point { int x; };\nstatic int add(int a, int b) {\n  return a + b;\n}\n')
        self.assertEqual(syms(c)[("function", "add")], (3, 5))
        q = parse_file("s.sql", "CREATE TABLE IF NOT EXISTS users (\n id int\n);\nCREATE INDEX idx_u ON users(id);\n")
        self.assertEqual(syms(q)[("table", "users")], (1, 3))

    def test_masking(self):
        m = mask_code('a = "{";  // }\n/* { */ b = `}`', "javascript")
        self.assertEqual(m.count("{"), 0)
        self.assertEqual(len(m), len('a = "{";  // }\n/* { */ b = `}`'))
        self.assertEqual(mask_code("let s: &'a str = x;", "rust").count("'"), 1)

    def test_extract_imports_variants(self):
        self.assertEqual([m for m, _ in extract_imports("import 'side-effect';\nconst a = require('./b');\nexport * from './c';\nimport('./d');\n", "javascript")],
                         ["side-effect", "./b", "./c", "./d"])
        self.assertEqual([m for m, _ in extract_imports('#include "util.h"\n#include <stdio.h>\n', "c")], ["./util.h", "stdio.h"])

    def test_hostile_input_never_raises(self):
        cases = ["\x00\x00{{{{(((", "{" * 50000, "(" * 3000 + "\n", "x" * 400_000, "'" * 1000, "`" * 999,
                 "/*" * 5000, "class A {" * 500, "\ufffd\ufffd" * 100, ""]
        for lang_file in ("a.ts", "a.go", "a.rs", "a.java", "a.py", "a.rb", "a.c", "a.sql", "a.php", "a.kt"):
            for text in cases:
                r = parse_file(lang_file, text)
                self.assertIsNotNone(r)

    def test_performance_on_large_file(self):
        big = "\n".join(f"export function fn{i}(a: number) {{\n  return a + {i};\n}}\n" for i in range(3000))
        t = time.time()
        r = parse_file("big.ts", big)
        self.assertEqual(len([s for s in r.symbols if s.kind == "function"]), 3000)
        self.assertLess(time.time() - t, 8)


class ChunkerTests(unittest.TestCase):
    def covered(self, content, chunks):
        lines = content.split("\n")
        missing = []
        for i, line in enumerate(lines, 1):
            if line.strip() and line.strip() not in ("}", "};", "end", ")"):
                if not any(c.start_line <= i <= c.end_line for c in chunks):
                    missing.append(i)
        return missing

    def test_symbol_chunks_and_coverage(self):
        r = parse_file("a.py", PY)
        chunks = chunk_file("a.py", PY, "python", r, ChunkConfig(max_chars=500, min_chars=0))
        self.assertEqual(self.covered(PY, chunks), [])
        by_symbol = {c.symbol: c for c in chunks}
        self.assertIn("create_user", by_symbol)
        c = by_symbol["create_user"]
        self.assertEqual((c.start_line, c.end_line), (8, 13))
        self.assertEqual(c.content, "\n".join(PY.split("\n")[7:13]))  # exact line fidelity
        self.assertEqual(c.metadata["routes"], ["POST /api/users"])
        self.assertEqual(c.symbol_kind, "function")

    def test_large_class_splits_per_method_and_large_method_into_windows(self):
        src = "class Big:\n    '''Doc.'''\n    def a(self):\n" + "".join(f"        x{i} = {i}\n" for i in range(120)) + "    def b(self):\n        return 1\n"
        r = parse_file("big.py", src)
        cfg = ChunkConfig(max_chars=600, min_chars=100, overlap_lines=3)
        chunks = chunk_file("big.py", src, "python", r, cfg)
        a_parts = [c for c in chunks if c.symbol == "Big.a"]
        self.assertGreater(len(a_parts), 2)
        self.assertTrue(all(len(c.content) <= 600 for c in chunks))
        self.assertEqual(a_parts[0].metadata["parts"], len(a_parts))
        for prev, nxt in zip(a_parts, a_parts[1:]):  # windows overlap by exactly overlap_lines
            self.assertEqual(prev.end_line - nxt.start_line + 1, 3)
        self.assertTrue(any(c.symbol == "Big.b" for c in chunks))
        self.assertEqual(self.covered(src, chunks), [])

    def test_small_symbols_are_merged(self):
        src = "def a(): return 1\n\ndef b(): return 2\n\ndef c(): return 3\n"
        chunks = chunk_file("m.py", src, "python", parse_file("m.py", src), ChunkConfig())
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].metadata["symbols"], ["a", "b", "c"])
        self.assertEqual(chunks[0].symbol_kind, "mixed")

    def test_secrets_redacted_with_stable_line_numbers(self):
        key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\nabcdef\n-----END RSA PRIVATE KEY-----"
        src = f'KEY = """{key}"""\nTOKEN = "ghp_{"a" * 36}"\n\ndef after():\n    return 1\n'
        chunks = chunk_file("c.py", src, "python", parse_file("c.py", src), ChunkConfig())
        text = "\n".join(c.content for c in chunks)
        for leaked in ("MIIEow", "ghp_aaaa", "abcdef"):
            self.assertNotIn(leaked, text)
        after = next(c for c in chunks if "def after" in c.content)
        self.assertLessEqual(after.start_line, 6)
        self.assertIn(6, range(after.start_line, after.end_line + 1))  # `def after` is still on line 6
        off = chunk_file("c.py", src, "python", None, ChunkConfig(redact=False))
        self.assertIn("MIIEow", "\n".join(c.content for c in off))

    def test_markdown_sections_ignore_fenced_hashes(self):
        md = "# Title\nintro\n\n## Install\n```bash\n# a comment, not a heading\nnpm i\n```\n\n## Usage\nrun it\n"
        chunks = chunk_file("README.md", md, "markdown", None, ChunkConfig(min_chars=0))
        self.assertEqual([c.symbol for c in chunks], ["Title", "Install", "Usage"])
        self.assertTrue(all(c.symbol_kind == "section" for c in chunks))
        self.assertIn("# a comment", chunks[1].content)

    def test_plain_text_windows(self):
        txt = "\n".join(f"line {i} " + "x" * 40 for i in range(200))
        chunks = chunk_file("data.yaml", txt, "yaml", None, ChunkConfig(max_chars=500))
        self.assertGreater(len(chunks), 5)
        self.assertEqual(chunks[0].start_line, 1)
        self.assertEqual(chunks[-1].end_line, 200)

    def test_route_metadata_for_typescript(self):
        chunks = chunk_file("r.ts", TS, "typescript", parse_file("r.ts", TS), ChunkConfig(max_chars=300, min_chars=0))
        self.assertTrue(any("POST /api/users" in c.metadata.get("routes", []) for c in chunks))

    def test_embedding_and_search_text(self):
        src = "def authenticate_user(name):\n    return check(name)\n"
        c = chunk_file("src/services/auth.py", src, "python", parse_file("a.py", src), ChunkConfig())[0]
        et = c.embedding_text()
        self.assertTrue(et.startswith("File: src/services/auth.py"))
        self.assertIn("authenticate_user", et)
        st = c.search_text()
        for word in ("authenticate", "user", "auth", "services"):
            self.assertIn(word, st.split())

    def test_limits_and_edge_cases(self):
        src = "".join(f"def f{i}(): return {i}\n\n" * 1 for i in range(100))
        chunks = chunk_file("m.py", src, "python", parse_file("m.py", src), ChunkConfig(max_chars=300, min_chars=0, max_chunks_per_file=10))
        self.assertEqual(len(chunks), 10)
        self.assertTrue(chunks[-1].metadata.get("truncated"))
        self.assertEqual(chunk_file("e.py", "", "python", None, ChunkConfig()), [])
        long_line = chunk_file("min.js", "x=" + "a" * 100_000, "javascript", None, ChunkConfig(max_chars=500))
        self.assertLessEqual(len(long_line[0].content), 1100)

    def test_config_overrides_are_validated(self):
        cfg = ChunkConfig()
        cfg.apply_overrides({"max_chars": 10, "overlap_lines": 999, "redact": "yes", "min_chars": 700, "max_chunks_per_file": True})
        self.assertEqual((cfg.max_chars, cfg.overlap_lines, cfg.redact), (1800, 3, True))
        cfg.apply_overrides({"max_chars": 1000, "min_chars": 900})
        self.assertEqual((cfg.max_chars, cfg.min_chars), (1000, 500))

    def test_legacy_api(self):
        chunks = chunk_source("\n".join(f"line {i}" for i in range(500)))
        self.assertTrue(chunks and isinstance(chunks[0], Chunk))
        self.assertEqual(chunks[0].symbol_name, None)
        self.assertEqual(split_windows(["a", "b", "c"], 0, 3, 1000, 1), [(0, 3)])


class TextSearchTests(unittest.TestCase):
    def test_identifier_splitting(self):
        self.assertEqual(split_identifier("authenticateUser"), ["authenticate", "user"])
        self.assertEqual(split_identifier("HTTPServer_v2"), ["http", "server", "v", "2"])
        toks = identifier_tokens("def getUserById(user_id): pass")
        for t in ("getuserbyid", "get", "user", "by", "id", "user_id"):
            self.assertIn(t, toks)

    def test_query_terms_drop_stop_words(self):
        self.assertEqual(query_terms("How does authentication work in this project?"), ["authentication"])
        self.assertIn("createuser", query_terms("Where is createUser defined?"))
        self.assertIn("create", query_terms("Where is createUser defined?"))

    def test_search_text_includes_path_and_symbol(self):
        st = build_search_text("api/app/routers/health.py", "check_health", "return ok")
        self.assertIn("routers", st.split())
        self.assertIn("health", st.split())


class ImportResolverTests(unittest.TestCase):
    FILES = {"shared/repomind_common/config.py", "shared/repomind_common/__init__.py", "api/app/main.py",
             "api/app/routers/health.py", "api/app/routers/__init__.py", "api/app/database.py",
             "web/src/lib/api.ts", "web/src/app/page.tsx", "web/src/components/index.ts", "web/src/components/Btn.tsx",
             "svc/internal/auth/auth.go", "svc/main.go", "src/main/java/com/x/UserService.java",
             "engine/src/lib.rs", "engine/src/util.rs", "engine/src/net/mod.rs"}

    def setUp(self):
        self.r = ImportResolver(self.FILES)

    def test_python(self):
        self.assertEqual(self.r.resolve("api/app/main.py", "repomind_common.config", "python"), {"shared/repomind_common/config.py"})
        self.assertEqual(self.r.resolve("api/app/main.py", "app.database", "python"), {"api/app/database.py"})
        self.assertIn("api/app/routers/health.py", self.r.resolve("api/app/main.py", ".routers", "python", ["health"]))
        self.assertEqual(self.r.resolve("api/app/routers/health.py", "..database", "python"), {"api/app/database.py"})
        self.assertEqual(self.r.resolve("api/app/main.py", "os", "python"), set())

    def test_javascript(self):
        self.assertEqual(self.r.resolve("web/src/app/page.tsx", "@/lib/api", "tsx"), {"web/src/lib/api.ts"})
        self.assertEqual(self.r.resolve("web/src/app/page.tsx", "../components", "tsx"), {"web/src/components/index.ts"})
        self.assertEqual(self.r.resolve("web/src/app/page.tsx", "react", "tsx"), set())

    def test_go_java_rust(self):
        self.assertEqual(self.r.resolve("svc/main.go", "github.com/o/r/internal/auth", "go"), {"svc/internal/auth/auth.go"})
        self.assertEqual(self.r.resolve("svc/main.go", "fmt", "go"), set())
        self.assertEqual(self.r.resolve("a/B.java", "com.x.UserService", "java"), {"src/main/java/com/x/UserService.java"})
        self.assertEqual(self.r.resolve("engine/src/lib.rs", "mod::util", "rust"), {"engine/src/util.rs"})
        self.assertEqual(self.r.resolve("engine/src/lib.rs", "crate::net", "rust"), {"engine/src/net/mod.rs"})

    def test_self_import_and_unknown_language(self):
        self.assertEqual(self.r.resolve("api/app/main.py", "app.main", "python"), set())
        self.assertEqual(self.r.resolve("x.lua", "foo", "lua"), set())


if __name__ == "__main__":
    unittest.main()
