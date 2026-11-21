import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.ai.base import Completion, LLMProvider, Usage
from repomind_common.ai.hashing import HashingEmbedder
from repomind_common.ai.openai_provider import OpenAIEmbeddings
from repomind_common.chunker import ChunkConfig
from repomind_common.config import Settings
from repomind_common.errors import (
    EmbeddingError, NetworkError, ProviderNotConfigured, RepositoryNotFound, RepositoryTooLarge)
from repomind_common.github import RepoMetadata
from repomind_common.ignore import IgnoreRules
from repomind_common.indexing.architecture import assign_role, build_architecture, validate_ai_analysis
from repomind_common.indexing.models import make_fingerprint
from repomind_common.indexing.pipeline import IndexPipeline, process_file
from repomind_common.indexing.progress import ProgressTracker
from repomind_common.indexing.scan import preview_chunking, preview_filtering, priority, scan_repository
from repomind_common.indexing.store import MemoryIndexStore
from repomind_common.imports import ImportResolver

TOKEN = "ghp_" + "Q" * 36

PROJECT = {
    "README.md": "# Shop\nA small shop.\n\n## Setup\nRun it.\n",
    "package.json": json.dumps({"dependencies": {"next": "15", "react": "19"}, "scripts": {"build": "next build"}}),
    "api/requirements.txt": "fastapi\nsqlalchemy\n",
    "api/main.py": ('"""API entry."""\nfrom fastapi import FastAPI\nfrom app.routers.users import router\n\n'
                    'app = FastAPI()\napp.include_router(router)\n'),
    "api/app/__init__.py": "",
    "api/app/db.py": 'def get_session():\n    """Open a database session."""\n    return object()\n',
    "api/app/services/auth.py": ('from app.db import get_session\n\n\ndef authenticate(name: str, password: str) -> bool:\n'
                                 '    """Check credentials."""\n    session = get_session()\n    return bool(session and name and password)\n\n\n'
                                 'def make_token(name: str) -> str:\n    return "tok-" + name\n'),
    "api/app/routers/users.py": ('from fastapi import APIRouter\nfrom app.services.auth import authenticate, make_token\n\n'
                                 'router = APIRouter()\n\n\n@router.post("/api/users/login")\n'
                                 'async def login(name: str, password: str):\n    if not authenticate(name, password):\n'
                                 '        return {"error": "bad"}\n    return {"token": make_token(name)}\n'),
    "config.py": f'API_TOKEN = "{TOKEN}"\nDEBUG = True\n',
    "web/src/lib/api.ts": 'export async function login(n: string) {\n  return fetch("/api/users/login")\n}\n',
    "web/src/components/Button.tsx": 'export const Button = () => null\n',
    "web/src/app/page.tsx": ('import { login } from "@/lib/api";\nimport { Button } from "../components/Button";\n'
                             'export default function Page() {\n  login("x");\n  return Button()\n}\n'),
    ".env": "SECRET=abc\n",
    "node_modules/dep/index.js": "module.exports = 1\n",
    "logo.png": "\x89PNG\x00\x00",
}


def write_tree(root: Path, files: dict):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content)


class CountingEmbedder:
    name, model, dim, max_batch_size = "hash", "hash-test", 32, 64

    def __init__(self):
        self.inner = HashingEmbedder(32)
        self.texts_embedded = 0
        self.calls = 0
        self.on_call = None
        self.poison: set[str] = set()
        self.fatal = False
        self.delay = 0.0

    def check_configured(self):
        pass

    async def embed(self, texts):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fatal:
            e = EmbeddingError("bad key")
            e.details = {"status": 401}
            raise e
        if any(any(p in t for p in self.poison) for t in texts):
            raise EmbeddingError("input rejected")
        self.texts_embedded += len(texts)
        out = await self.inner.embed(texts)
        if self.on_call:
            self.on_call(self.calls)
        return out


class Harness:
    def __init__(self, tmp: Path, store=None, **setting_overrides):
        self.tmp = tmp
        self.store = store or MemoryIndexStore()
        self.repo_id = self.store.add_repository(owner="acme", name="shop", full_name="acme/shop",
                                                 github_url="https://github.com/acme/shop")
        self.src = tmp / "remote"
        write_tree(self.src, PROJECT)
        self.commit = "a" * 40
        self.fetch_calls = 0
        self.meta_error: Exception | None = None
        self.fetch_error: Exception | None = None
        self.size_kb = 120
        self.s = Settings()
        self.s.cache_dir = str(tmp / "cache")
        self.s.embed_batch_size = 4
        self.s.embed_concurrency = 1
        self.s.index_batch_files = 3
        for k, v in setting_overrides.items():
            setattr(self.s, k, v)
        self.embedder = CountingEmbedder()
        self.llm = None

    async def metadata(self, parsed):
        if self.meta_error:
            raise self.meta_error
        return RepoMetadata(owner="acme", name="shop", description="A shop", default_branch="main",
                            size_kb=self.size_kb, private=False, archived=False, fork=False, stars=3, language="Python",
                            topics=[], html_url="https://github.com/acme/shop", commit_sha=self.commit)

    async def fetch(self, parsed, ref, workdir):
        self.fetch_calls += 1
        if self.fetch_error:
            raise self.fetch_error
        shutil.rmtree(workdir, ignore_errors=True)
        dest = workdir / "src" / "shop-main"
        shutil.copytree(self.src, dest)
        return dest

    def pipeline(self):
        return IndexPipeline(self.store, embedder=self.embedder, llm=self.llm, fetcher=self.fetch,
                             metadata_fetcher=self.metadata, settings=self.s, workdir_root=self.tmp / "work")

    async def new_job(self, **job_settings):
        job, _ = await self.store.create_job(self.repo_id, settings=job_settings)
        return job["id"]

    async def run(self, **job_settings):
        jid = await self.new_job(**job_settings)
        res = await self.pipeline().run(jid)
        return res, self.store.jobs[jid]

    @property
    def repo(self):
        return self.store.repos[self.repo_id]

    def chunks(self):
        return self.store.chunks[self.repo_id]


class PipelineCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.h = Harness(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class FullRunTests(PipelineCase):
    async def test_happy_path_end_to_end(self):
        res, job = await self.h.run()
        self.assertEqual(res["status"], "completed")
        self.assertEqual((job["status"], job["progress"]), ("completed", 100))
        self.assertTrue(all(s["status"] == "done" for s in job["steps"]), job["steps"])
        repo = self.h.repo
        self.assertEqual(repo["index_status"], "ready")
        self.assertEqual(repo["indexed_commit_sha"], self.h.commit)
        self.assertEqual(repo["description"], "A shop")
        names = {f["name"] for f in repo["frameworks"]}
        self.assertTrue({"Next.js", "FastAPI", "SQLAlchemy"} <= names)
        self.assertIn("python", repo["languages"])
        self.assertEqual(repo["architecture"]["stats"]["components"] >= 3, True)
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertGreater(counts["total"], 8)
        self.assertEqual(counts["embedded"], counts["total"])
        self.assertEqual(repo["chunk_count"], counts["total"])
        self.assertEqual(repo["settings"]["index_fingerprint"], make_fingerprint(
            IgnoreRules.from_settings(), ChunkConfig.from_settings(), self.h.embedder))

    async def test_excluded_files_and_secrets(self):
        await self.h.run()
        paths = set(self.h.store.files[self.h.repo_id])
        self.assertNotIn(".env", paths)
        self.assertNotIn("node_modules/dep/index.js", paths)
        self.assertNotIn("logo.png", paths)
        self.assertIn("api/app/services/auth.py", paths)
        stored = self.h.store.files[self.h.repo_id]["config.py"]
        self.assertNotIn(TOKEN, stored["content"])
        self.assertEqual(stored["secret_count"], 1)
        every_chunk = "\n".join(c["content"] + c["search_text"] for c in self.h.chunks().values())
        self.assertNotIn(TOKEN, every_chunk)
        self.assertNotIn("SECRET=abc", every_chunk)
        self.assertEqual(self.h.store.jobs[next(iter(self.h.store.jobs))]["stats"]["files_with_secrets_redacted"], 1)
        self.assertEqual(self.h.store.jobs[next(iter(self.h.store.jobs))]["stats"]["files_skipped"]["secret_file"], 1)

    async def test_symbols_routes_and_import_graph(self):
        await self.h.run()
        syms = {s.qualified_name for ss in self.h.store.symbols[self.h.repo_id].values() for s in ss}
        self.assertTrue({"authenticate", "make_token", "login", "get_session"} <= syms)
        users = self.h.store.files[self.h.repo_id]["api/app/routers/users.py"]
        self.assertEqual(users["imports"], ["api/app/services/auth.py"])
        page = self.h.store.files[self.h.repo_id]["web/src/app/page.tsx"]
        self.assertEqual(sorted(page["imports"]), ["web/src/components/Button.tsx", "web/src/lib/api.ts"])
        route_chunks = [c for c in self.h.chunks().values() if "POST /api/users/login" in c["metadata"].get("routes", [])]
        self.assertTrue(route_chunks)
        deps = self.h.store.deps[self.h.repo_id]["api/app/services/auth.py"]
        self.assertTrue(any(d.internal and d.target_name == "api/app/db.py" for d in deps))

    async def test_architecture_is_derived_from_real_imports(self):
        await self.h.run()
        arch = self.h.repo["architecture"]
        roles = {n["id"] for n in arch["nodes"]}
        self.assertTrue({"api", "services", "frontend"} <= roles)
        edge = next(e for e in arch["edges"] if (e["from"], e["to"]) == ("api", "services"))
        self.assertIn({"from_file": "api/app/routers/users.py", "to_file": "api/app/services/auth.py"}, edge["evidence"])
        self.assertFalse(edge["inferred"])
        self.assertTrue(any(e["inferred"] and e["to"].startswith("ext_") for e in arch["edges"]))
        self.assertIn("flowchart TD", arch["mermaid"])
        self.assertEqual(arch["most_imported"][0]["path"], "api/app/services/auth.py")

    async def test_progress_is_monotonic_and_throttled(self):
        _, job = await self.h.run()
        seen = [u["progress"] for u in self.h.store.job_updates if "progress" in u]
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(seen[-1], 100)
        self.assertEqual([s["key"] for s in job["steps"]],
                         ["validate", "download", "scan", "parse", "embed", "architecture", "finalize"])
        self.assertTrue(all(s["started_at"] and s["finished_at"] for s in job["steps"]))
        self.assertIn("files analyzed", job["steps"][2]["detail"])
        self.assertFalse((self.tmp / "work" / self.h.repo_id).exists())  # workdir cleaned up


class CachingAndIncrementalTests(PipelineCase):
    async def test_same_commit_is_reused_without_any_work(self):
        await self.h.run()
        embedded, fetches = self.h.embedder.texts_embedded, self.h.fetch_calls
        res, job = await self.h.run()
        self.assertTrue(res["reused"])
        self.assertEqual((self.h.embedder.texts_embedded, self.h.fetch_calls), (embedded, fetches))
        self.assertEqual(job["status"], "completed")
        self.assertEqual(sum(s["status"] == "skipped" for s in job["steps"]), 5)
        self.assertEqual(self.h.repo["index_status"], "ready")

    async def test_force_rebuilds_everything(self):
        await self.h.run()
        first = self.h.embedder.texts_embedded
        res, _ = await self.h.run(force=True)
        self.assertNotIn("reused", res)
        self.assertEqual(self.h.embedder.texts_embedded, first * 2)

    async def test_new_commit_only_reprocesses_changed_files(self):
        await self.h.run()
        embedded_before = self.h.embedder.texts_embedded
        total_files = len(self.h.store.files[self.h.repo_id])
        write_tree(self.h.src, {"api/app/db.py": 'def get_session():\n    """Changed."""\n    return 1\n',
                                "api/app/services/billing.py": "def charge(a):\n    return a\n"})
        (self.h.src / "web/src/components/Button.tsx").unlink()
        self.h.commit = "b" * 40
        res, _ = await self.h.run()
        self.assertEqual((res["files_new"], res["files_updated"], res["files_deleted"]), (1, 1, 1))
        self.assertEqual(res["files_unchanged"], total_files - 2)
        files = self.h.store.files[self.h.repo_id]
        self.assertNotIn("web/src/components/Button.tsx", files)
        self.assertIn("api/app/services/billing.py", files)
        new_embeds = self.h.embedder.texts_embedded - embedded_before
        self.assertLessEqual(new_embeds, 4)  # only the changed/new files' chunks were embedded
        self.assertGreater(new_embeds, 0)
        self.assertEqual(self.h.repo["indexed_commit_sha"], "b" * 40)
        self.assertFalse(any(c["file_path"] == "web/src/components/Button.tsx" for c in self.h.chunks().values()))
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertEqual(counts["embedded"], counts["total"])

    async def test_changed_chunking_settings_trigger_full_reprocess(self):
        await self.h.run()
        first = self.h.embedder.texts_embedded
        res, _ = await self.h.run(chunking={"max_chars": 500})
        self.assertEqual(res["files_unchanged"], 0)
        self.assertGreater(self.h.embedder.texts_embedded, first)
        self.assertEqual(self.h.repo["settings"]["chunking"]["max_chars"], 500)
        self.assertTrue(all(len(c["content"]) <= 1000 for c in self.h.chunks().values()))

    async def test_changed_filters_remove_newly_excluded_files(self):
        await self.h.run()
        res, _ = await self.h.run(filters={"ignored_dirs": ["web", "node_modules", ".git"]})
        files = self.h.store.files[self.h.repo_id]
        self.assertFalse(any(p.startswith("web/") for p in files))
        self.assertEqual(res["files_deleted"], 3)

    async def test_changing_embedding_model_reprocesses(self):
        await self.h.run()
        self.h.embedder.model = "other-model"
        res, _ = await self.h.run()
        self.assertEqual(res["files_unchanged"], 0)


class CancellationAndResumeTests(PipelineCase):
    async def test_cancel_during_embedding_then_resume(self):
        jid = await self.h.new_job()
        self.h.embedder.on_call = lambda n: self.h.store.flag_cancel(jid) if n == 2 else None
        res = await self.h.pipeline().run(jid)
        self.assertEqual(res["status"], "cancelled")
        job = self.h.store.jobs[jid]
        self.assertEqual(job["status"], "cancelled")
        self.assertIsNone(job["error"])
        self.assertEqual(self.h.repo["index_status"], "cancelled")
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertTrue(0 < counts["embedded"] < counts["total"])
        already = self.h.embedder.texts_embedded
        self.h.embedder.on_call = None
        res2, job2 = await self.h.run()
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(res2["files_unchanged"], len(self.h.store.files[self.h.repo_id]))  # parse step was skipped work
        remaining = counts["total"] - counts["embedded"]
        self.assertEqual(self.h.embedder.texts_embedded - already, remaining)  # only the missing ones
        self.assertEqual(self.h.repo["index_status"], "ready")

    async def test_cancel_before_start_of_download(self):
        jid = await self.h.new_job()
        self.h.store.flag_cancel(jid)
        res = await self.h.pipeline().run(jid)
        self.assertEqual(res["status"], "cancelled")
        self.assertEqual(self.h.fetch_calls, 0)


class FailureTests(PipelineCase):
    async def assert_failed(self, code, repo_status="failed", fetch_calls=None):
        res, job = await self.h.run()
        self.assertEqual(res["status"], "failed", res)
        self.assertEqual((job["status"], job["error_code"]), ("failed", code))
        self.assertTrue(job["error"])
        self.assertEqual(self.h.repo["index_status"], repo_status)
        self.assertEqual(self.h.repo["error_code"], code)
        self.assertTrue(any(s["status"] == "failed" for s in job["steps"]))
        if fetch_calls is not None:
            self.assertEqual(self.h.fetch_calls, fetch_calls)
        return job

    async def test_repository_not_found(self):
        self.h.meta_error = RepositoryNotFound()
        job = await self.assert_failed("repository_not_found", fetch_calls=0)
        self.assertIn("not found", job["error"])

    async def test_too_large_is_rejected_before_downloading(self):
        self.h.size_kb = 900 * 1024
        await self.assert_failed("repository_too_large", fetch_calls=0)

    async def test_network_error_during_download(self):
        self.h.fetch_error = NetworkError("Download failed: ReadTimeout")
        job = await self.assert_failed("network_error")
        self.assertEqual(self.h.fetch_calls, 1)

    async def test_empty_repository(self):
        shutil.rmtree(self.h.src)
        self.h.src.mkdir()
        await self.assert_failed("repository_empty")

    async def test_nothing_indexable(self):
        shutil.rmtree(self.h.src)
        write_tree(self.h.src, {"logo.png": b"\x89PNG\x00", "data.bin": b"\x00\x01"})
        await self.assert_failed("unsupported_repository")

    async def test_unconfigured_embedding_provider_fails_before_download(self):
        self.h.embedder = OpenAIEmbeddings(api_key="", model="text-embedding-3-small", dim=32)
        await self.assert_failed("provider_not_configured", fetch_calls=0)

    async def test_unexpected_crash_never_leaks_internals(self):
        self.h.fetch_error = RuntimeError(f"boom with {TOKEN} inside")
        job = await self.assert_failed("internal_error")
        self.assertNotIn(TOKEN, job["error"])
        self.assertIn("RuntimeError", job["error"])

    async def test_failed_reindex_keeps_previous_index_serving(self):
        await self.h.run()
        self.h.commit = "c" * 40
        self.h.fetch_error = NetworkError("down")
        res, job = await self.h.run()
        self.assertEqual(job["status"], "failed")
        self.assertEqual(self.h.repo["index_status"], "ready")  # untouched index still usable
        self.assertEqual(self.h.repo["indexed_commit_sha"], "a" * 40)
        self.assertIn("down", self.h.repo["error_message"])
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertEqual(counts["embedded"], counts["total"])

    async def test_failure_after_modifying_index_marks_it_stale(self):
        await self.h.run()
        write_tree(self.h.src, {"api/app/db.py": "def get_session():\n    return 2\n"})
        self.h.commit = "d" * 40
        self.h.embedder.fatal = True
        res, job = await self.h.run()
        self.assertEqual(job["status"], "failed")
        self.assertEqual(self.h.repo["index_status"], "stale")

    async def test_partial_embedding_failures_complete_with_warning_and_retry_later(self):
        self.h.embedder.poison = {"make_token"}
        res, job = await self.h.run()
        self.assertEqual(res["status"], "completed")
        self.assertGreaterEqual(res["embedding"]["failed"], 1)
        self.assertIn("warnings", res)
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertEqual(counts["failed"], res["embedding"]["failed"])
        self.assertEqual(counts["embedded"] + counts["failed"], counts["total"])
        self.h.embedder.poison = set()
        res2, _ = await self.h.run()  # not "reused": failed chunks are retried
        self.assertNotIn("reused", res2)
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertEqual((counts["failed"], counts["embedded"]), (0, counts["total"]))

    async def test_mostly_failing_embeddings_fail_the_job(self):
        self.h.embedder.poison = {"a", "e"}  # matches nearly every chunk
        res, job = await self.h.run()
        self.assertEqual(job["error_code"], "indexing_failed")
        self.assertIn("Most chunks could not be embedded", job["error"])

    async def test_timeout(self):
        self.h.s.index_timeout_s = 0.3
        self.h.embedder.delay = 0.5
        res, job = await self.h.run()
        self.assertEqual(job["error_code"], "indexing_timeout")
        self.assertIn("timed out", job["error"])
        self.assertEqual(self.h.repo["index_status"], "failed")


class LimitTests(PipelineCase):
    async def test_file_limit_keeps_most_important_files(self):
        self.h.s.max_files = 4
        res, job = await self.h.run()
        self.assertEqual(res["status"], "completed")
        self.assertTrue(res["truncated"])
        paths = set(self.h.store.files[self.h.repo_id])
        self.assertEqual(len(paths), 4)
        self.assertIn("README.md", paths)
        self.assertIn("package.json", paths)
        self.assertIn("api/main.py", paths)
        self.assertGreater(res["files_skipped"]["over_file_limit"], 0)

    async def test_chunk_limit_stops_adding_files(self):
        self.h.s.max_chunks = 6
        res, _ = await self.h.run()
        counts = await self.h.store.chunk_counts(self.h.repo_id)
        self.assertLessEqual(counts["total"], 6)
        self.assertTrue(res["truncated_chunks"])
        self.assertGreater(res["files_skipped"]["chunk_limit"], 0)


class StageTests(PipelineCase):
    async def test_scan_stage_then_full_index_reuses_download(self):
        res, job = await self.h.run(stage="scan")
        self.assertEqual(res["status"], "completed")
        self.assertEqual([s["key"] for s in job["steps"]], ["validate", "download", "scan"])
        self.assertEqual(self.h.repo["index_status"], "pending")
        self.assertIn("scan", self.h.repo["analysis"])
        self.assertIn("python", self.h.repo["languages"])
        self.assertEqual(self.h.store.chunks.get(self.h.repo_id, {}), {})
        self.assertTrue((self.tmp / "work" / self.h.repo_id).exists())
        res2, _ = await self.h.run()
        self.assertEqual(res2["status"], "completed")
        self.assertEqual(self.h.fetch_calls, 1)  # the manual-mode scan download was reused


class FakeLLM(LLMProvider):
    name, model, generative = "fake", "fake-1", True

    def __init__(self, reply=None, error=None):
        self.reply, self.error = reply, error

    async def complete(self, messages, **kw):
        if self.error:
            raise self.error
        return Completion(self.reply, Usage(10, 5))

    async def stream(self, *a, **k):
        raise NotImplementedError
        yield


class EnrichmentTests(PipelineCase):
    async def test_llm_summary_keeps_only_verifiable_components(self):
        reply = json.dumps({"summary": "A shop.", "components": [
            {"name": "Auth", "role": "services", "files": ["api/app/services/auth.py", "ghost/made_up.py"], "evidence": "x"},
            {"name": "Phantom", "role": "api", "files": ["nope.py"]}],
            "flows": [{"name": "Login", "steps": ["page -> api"]}], "entry_points": ["api/main.py", "fake.py"]})
        self.h.llm = FakeLLM(reply)
        res, _ = await self.h.run()
        ai = self.h.repo["architecture"]["ai"]
        self.assertEqual([c["name"] for c in ai["components"]], ["Auth"])
        self.assertEqual(ai["components"][0]["files"], ["api/app/services/auth.py"])
        self.assertEqual((ai["entry_points"], ai["dropped_unverifiable"], ai["model"]), (["api/main.py"], 1, "fake-1"))
        self.assertTrue(res["architecture"]["ai_summary"])

    async def test_llm_failure_or_garbage_never_fails_indexing(self):
        for llm in (FakeLLM(error=RuntimeError("provider exploded")), FakeLLM("not json at all")):
            self.h.llm = llm
            res, job = await self.h.run(force=True)
            self.assertEqual(job["status"], "completed")
            self.assertNotIn("ai", self.h.repo["architecture"])

    async def test_non_generative_llm_is_skipped(self):
        self.h.llm = SimpleNamespace(generative=False)
        res, _ = await self.h.run()
        self.assertFalse(res["architecture"]["ai_summary"])


class ProcessFileTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.rules = IgnoreRules()
        self.cfg = ChunkConfig()
        self.resolver = ImportResolver(set())

    def call(self, rel, prev=None):
        return process_file(self.root, rel, prev, self.rules, self.cfg, self.resolver, {})

    def test_skips(self):
        write_tree(self.root, {"bin.py": b"\x00\x01\x02" * 50, "gen.py": "# Code generated by x. DO NOT EDIT.\nx=1\n",
                               "latin.py": b"\xff\xfe" * 200, "big.py": "x = 1\n" * 200_000})
        os.symlink(self.root / "gen.py", self.root / "link.py")
        self.assertEqual(self.call("bin.py")[:3], ("skip", "bin.py", "binary"))
        self.assertEqual(self.call("gen.py")[2], "generated")
        self.assertEqual(self.call("big.py")[2], "too_large")
        self.assertEqual(self.call("link.py")[2], "symlink")
        self.assertEqual(self.call("missing.py")[2], "unreadable")

    def test_unchanged_detection_and_redaction(self):
        write_tree(self.root, {"a.py": f'T = "{TOKEN}"\n\ndef f():\n    return 1\n'})
        tag, rec, syms, deps, chunks = self.call("a.py")
        self.assertEqual(tag, "ok")
        self.assertEqual(rec.secret_count, 1)
        self.assertNotIn(TOKEN, rec.content)
        self.assertTrue(any(s.name == "f" and s.start_line == 3 for s in syms))  # line numbers survive redaction
        self.assertEqual(self.call("a.py", prev=rec.content_hash)[0], "unchanged")
        self.assertEqual(self.call("a.py", prev="different")[0], "ok")

    def test_redaction_can_be_disabled_explicitly(self):
        write_tree(self.root, {"a.py": f'T = "{TOKEN}"\n'})
        self.cfg.redact = False
        tag, rec, *_ = self.call("a.py")
        self.assertIn(TOKEN, rec.content)

    def test_hostile_files_never_raise(self):
        write_tree(self.root, {"x.ts": "{" * 100000, "y.py": "def (:\n" * 1000, "z.go": "func " * 5000})
        for f in ("x.ts", "y.py", "z.go"):
            self.assertIn(self.call(f)[0], ("ok", "skip"))


class ScanAndPreviewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        write_tree(self.root, PROJECT)

    def test_scan_classifies_everything(self):
        r = scan_repository(self.root, IgnoreRules(), max_files=100)
        paths = {f.path for f in r.included}
        self.assertIn("api/main.py", paths)
        self.assertNotIn("node_modules/dep/index.js", paths)
        self.assertEqual(r.skipped["secret_file"], 1)
        self.assertEqual(r.skipped["binary"], 1)
        self.assertIn("node_modules", r.ignored_dirs)

    def test_priority_order(self):
        order = sorted(["z/deep/a.py", "README.md", "package.json", "a.json", "api/main.py", "x.py"], key=priority)
        self.assertEqual(order[:3], ["README.md", "package.json", "api/main.py"])
        self.assertEqual(order[3], "x.py")

    def test_scan_never_follows_symlinked_directories(self):
        outside = Path(tempfile.mkdtemp())
        write_tree(outside, {"secret.py": "x = 1\n"})
        os.symlink(outside, self.root / "linked")
        r = scan_repository(self.root, IgnoreRules(), max_files=100)
        self.assertFalse(any("secret.py" in f.path for f in r.included))

    def test_previews_for_manual_mode(self):
        pf = preview_filtering(self.root, IgnoreRules(), max_files=100)
        self.assertEqual(pf["excluded"]["secret_file"], 1)
        self.assertEqual(pf["excluded"]["ignored_dir"], 1)  # the file inside node_modules is counted, not just the folder
        self.assertEqual(pf["ignored_dir_files"], {"node_modules": 1})
        self.assertEqual(pf["total_files"], sum(pf["excluded"].values()) + pf["included"])  # the numbers add up
        big = self.root / "node_modules" / "pkg"
        big.mkdir(parents=True, exist_ok=True)
        for i in range(30):
            (big / f"f{i}.js").write_text("x")
        from repomind_common.indexing import scan as scan_mod
        capped = scan_mod.scan_repository(self.root, IgnoreRules(), max_files=100, count_ignored_dirs=True, count_cap=10)
        self.assertEqual(capped.ignored_dir_files["node_modules"], 10)  # bounded, so huge trees stay cheap
        self.assertEqual(scan_mod.scan_repository(self.root, IgnoreRules(), max_files=100).ignored_dir_files, {})  # off by default
        self.assertIn("python", pf["languages"])
        self.assertTrue(any(f["path"] == "api/main.py" for f in pf["files"]))
        loose = IgnoreRules()
        loose.apply_overrides({"ignored_dirs": ["web", "node_modules"]})
        self.assertLess(preview_filtering(self.root, loose, max_files=100)["included"], pf["included"])
        pc = preview_chunking(self.root, IgnoreRules(), ChunkConfig(max_chars=400), max_files=100)
        self.assertGreater(pc["chunks_in_sample"], 5)
        self.assertLessEqual(pc["max_chunk_chars"], 800)
        self.assertGreater(pc["estimated_total_chunks"], 0)
        self.assertTrue(pc["examples"])


class ArchitectureUnitTests(unittest.TestCase):
    def test_assign_role_file_name_fallback(self):
        self.assertEqual(assign_role("api/app/db.py", {}), "data")
        self.assertEqual(assign_role("src/models.ts", {}), "data")
        self.assertEqual(assign_role("src/auth.ts", {}), "auth")
        self.assertEqual(assign_role("src/settings.py", {}), "config")
        self.assertIsNone(assign_role("src/main.py", {}))
        self.assertIsNone(assign_role("tests/test_db.py", {}))  # a test about db is not the data layer
        self.assertEqual(assign_role("api/db.py", {"api": ["api"]}), "api")  # the file's own folder role wins
        self.assertEqual(assign_role("api/app/db.py", {"api": ["api"]}), "data")  # a higher-level folder does not
        self.assertEqual(assign_role("api/app/routers/auth.py", {"api": ["api", "api/app/routers"]}), "api")
        self.assertEqual(assign_role("api/app/services/auth.py", {"api": ["api"], "services": ["api/app/services"]}), "services")

    def test_assign_role_prefers_most_specific_directory(self):
        roles = {"frontend": ["web"], "services": ["web/src/services"], "api": ["api"]}
        self.assertEqual(assign_role("web/src/services/a.ts", roles), "services")
        self.assertEqual(assign_role("web/src/app/p.tsx", roles), "frontend")
        self.assertEqual(assign_role("webby/x.ts", roles), None)

    def test_graph_ignores_same_role_and_unknown_targets(self):
        files = [{"path": "a.py", "role": "api", "language": "python", "imports": ["b.py", "ghost.py", "a.py"], "line_count": 5},
                 {"path": "b.py", "role": "api", "language": "python", "imports": ["c.py"], "line_count": 5},
                 {"path": "c.py", "role": "data", "language": "python", "imports": [], "line_count": 5},
                 {"path": "notes.md", "role": "other", "language": "markdown", "imports": [], "line_count": 2}]
        arch = build_architecture({"frameworks": []}, files)
        self.assertEqual([(e["from"], e["to"], e["weight"]) for e in arch["edges"]], [("api", "data", 1)])
        self.assertEqual(arch["stats"]["internal_imports"], 1)
        self.assertNotIn("other", {n["id"] for n in arch["nodes"]})  # docs are not components
        self.assertEqual(arch["layers"][0], ["api"])

    def test_validate_ai_analysis_drops_fabrications(self):
        out = validate_ai_analysis({"components": [{"name": "X", "files": ["fake.py"]}, "junk", {"files": ["a.py"]}],
                                    "flows": [{"name": "f", "steps": ["a"]}, {"name": "bad"}], "notes": [1, "n"]}, {"a.py"})
        self.assertEqual(out["components"], [])
        self.assertEqual(len(out["flows"]), 1)
        self.assertEqual(out["dropped_unverifiable"], 2)  # unverifiable file + nameless entry


class ProgressTrackerTests(unittest.IsolatedAsyncioTestCase):
    async def test_weights_throttle_and_cancel(self):
        store = MemoryIndexStore()
        rid = store.add_repository(owner="o", name="r", full_name="o/r")
        job, _ = await store.create_job(rid)
        now = [0.0]
        tr = ProgressTracker(store, job["id"], throttle=1.0, cancel_poll=5.0, clock=lambda: now[0])
        await tr.begin("validate")
        await tr.done("validate")
        self.assertEqual(tr.percent(), 4)
        await tr.begin("parse")
        writes = len(store.job_updates)
        for i in range(10):
            now[0] += 0.05
            await tr.advance("parse", i / 10)
        self.assertEqual(len(store.job_updates), writes)  # throttled
        now[0] += 2
        await tr.advance("parse", 0.5)
        self.assertEqual(store.jobs[job["id"]]["progress"], 4 + int(30 * 0.5))
        store.flag_cancel(job["id"])
        now[0] += 10
        from repomind_common.errors import IndexingCancelled
        with self.assertRaises(IndexingCancelled):
            await tr.advance("parse", 0.6)


class StoreContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_one_active_job_per_repository(self):
        s = MemoryIndexStore()
        rid = s.add_repository(owner="o", name="r", full_name="o/r")
        j1, created1 = await s.create_job(rid)
        j2, created2 = await s.create_job(rid)
        self.assertEqual((created1, created2, j1["id"] == j2["id"]), (True, False, True))
        await s.update_job(j1["id"], status="completed")
        j3, created3 = await s.create_job(rid)
        self.assertTrue(created3 and j3["id"] != j1["id"])

    async def test_unknown_fields_are_rejected(self):
        s = MemoryIndexStore()
        rid = s.add_repository(owner="o", name="r", full_name="o/r")
        with self.assertRaises(ValueError):
            await s.update_repository(rid, evil="x")


class LoggingTests(unittest.TestCase):
    def test_secrets_never_reach_log_output_even_in_tracebacks(self):
        import io
        import logging
        from repomind_common.logging_utils import RedactingFormatter

        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.setFormatter(RedactingFormatter("%(levelname)s %(message)s"))
        log = logging.getLogger("redaction-test")
        log.addHandler(handler)
        log.propagate = False
        try:
            try:
                raise RuntimeError(f"boom with {TOKEN} and postgres://u:hunter2pass@db/x")
            except RuntimeError:
                log.exception("job crashed with token %s", TOKEN)
        finally:
            log.removeHandler(handler)
        out = stream.getvalue()
        self.assertIn("job crashed", out)
        self.assertIn("RuntimeError", out)  # the traceback is still useful...
        self.assertNotIn(TOKEN, out)       # ...but secrets are gone
        self.assertNotIn("hunter2pass", out)
        self.assertIn("[REDACTED_SECRET]", out)


if __name__ == "__main__":
    unittest.main()
