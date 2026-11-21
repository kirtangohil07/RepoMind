"""Development / end-to-end test server.

Serves the REAL service layer (RepositoryService, ChatService, the indexing pipeline, the SSE stream) over plain HTTP so
the web UI can be exercised in a browser without Postgres, Redis, FastAPI, GitHub or an LLM key:

  * stores are in-memory, GitHub is replaced by a bundled sample repository (a few other URLs simulate GitHub errors),
  * the chat model is a deterministic stand-in that writes an answer from the retrieved sources (it cites them) and has
    hooks for UI tests: a question containing SLOW streams slowly, ERROR fails mid-stream, GHOST mentions a missing file.

NOT a production server. Run:  python -m tests.devserver --port 8000 --static ../web/tests/e2e/dist
"""

from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repomind_common.ai.base import LLMProvider, StreamEvent, Usage
from repomind_common.ai.hashing import HashingEmbedder
from repomind_common.ai.retriever import RetrievalResult, RetrievedChunk, plan_query
from repomind_common.config import Settings
from repomind_common.errors import (
    LLMError, RepoMindError, RepositoryEmpty, RepositoryNotFound, RepositoryAccessDenied, ValidationFailed)
from repomind_common.github import RepoMetadata
from repomind_common.indexing.pipeline import IndexPipeline
from repomind_common.logging_utils import configure_logging
from repomind_common.services.chat import ChatService
from repomind_common.services.config_info import describe_config
from repomind_common.services.ratelimit import RateLimiter
from repomind_common.services.repositories import RepositoryService
from repomind_common.services.sse import sse_stream
from repomind_common.services.store import MemoryApiStore
from repomind_common.textsearch import query_terms

SAMPLE = {
    "README.md": "# Shop\n\nA small demo shop with a FastAPI backend and a Next.js storefront.\n\n## Setup\n\n```bash\npip install -r api/requirements.txt\nuvicorn api.main:app\n```\n\n## Environment\n\nSet `JWT_SECRET` and `DATABASE_URL`.\n",
    "package.json": json.dumps({"name": "shop-web", "dependencies": {"next": "15", "react": "19"}, "devDependencies": {"jest": "29"}, "scripts": {"build": "next build", "test": "jest"}}),
    "Dockerfile": "FROM python:3.12-slim\nCOPY api /app\nCMD [\"uvicorn\", \"main:app\"]\n",
    ".env.example": "JWT_SECRET=\nDATABASE_URL=\n",
    "api/requirements.txt": "fastapi\nsqlalchemy\npyjwt\nuvicorn\n",
    "api/main.py": '"""Application entry point."""\nfrom fastapi import FastAPI\nfrom app.routers.users import router as users_router\nfrom app.middleware.auth import AuthMiddleware\n\napp = FastAPI(title="Shop API")\napp.add_middleware(AuthMiddleware)\napp.include_router(users_router)\n',
    "api/app/__init__.py": "",
    "api/app/config.py": 'import os\n\nJWT_SECRET = os.environ.get("JWT_SECRET", "dev-only-change-me")\nDATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///shop.db")\nTOKEN_TTL_SECONDS = 3600\n',
    "api/app/db.py": 'from sqlalchemy import create_engine\nfrom app.config import DATABASE_URL\n\nengine = create_engine(DATABASE_URL)\n\n\ndef get_session():\n    """Open a database session (the connection is initialized here)."""\n    return engine.connect()\n',
    "api/app/models.py": 'from dataclasses import dataclass\n\n\n@dataclass\nclass User:\n    id: int\n    email: str\n    password_hash: str\n',
    "api/app/services/auth.py": ('"""Authentication service: checks credentials and issues tokens."""\nimport time\nimport jwt\nfrom app.config import JWT_SECRET, TOKEN_TTL_SECONDS\nfrom app.db import get_session\n\n\n'
                                 'def authenticate(email: str, password: str) -> bool:\n    """Validate a user\'s credentials against the database."""\n    session = get_session()\n    return bool(session and email and password)\n\n\n'
                                 'def create_token(email: str) -> str:\n    """Generate a signed JWT for the user. The token is generated here."""\n    now = int(time.time())\n    payload = {"sub": email, "iat": now, "exp": now + TOKEN_TTL_SECONDS}\n    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")\n\n\n'
                                 'def verify_token(token: str) -> dict:\n    """Decode and verify a JWT."""\n    return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])\n'),
    "api/app/middleware/auth.py": 'from starlette.middleware.base import BaseHTTPMiddleware\nfrom app.services.auth import verify_token\n\n\nclass AuthMiddleware(BaseHTTPMiddleware):\n    """Reject requests without a valid bearer token."""\n\n    async def dispatch(self, request, call_next):\n        header = request.headers.get("authorization", "")\n        if header.startswith("Bearer "):\n            request.state.user = verify_token(header[7:])\n        return await call_next(request)\n',
    "api/app/routers/users.py": ('from fastapi import APIRouter, HTTPException\nfrom app.services.auth import authenticate, create_token\n\nrouter = APIRouter()\n\n\n'
                                 '@router.post("/api/users/login")\nasync def login(email: str, password: str):\n    """Login: check credentials, then return a token."""\n    if not authenticate(email, password):\n        raise HTTPException(status_code=401, detail="bad credentials")\n    return {"token": create_token(email)}\n\n\n'
                                 '@router.post("/api/users")\nasync def create_user(email: str, password: str):\n    """Create a user account."""\n    return {"email": email}\n'),
    "api/tests/test_auth.py": 'from app.services.auth import authenticate\n\n\ndef test_authenticate_requires_both_fields():\n    assert not authenticate("", "x")\n',
    "web/src/lib/api.ts": 'export async function login(email: string, password: string) {\n  const res = await fetch("/api/users/login", { method: "POST", body: JSON.stringify({ email, password }) });\n  return res.json();\n}\n',
    "web/src/components/LoginForm.tsx": 'import { login } from "@/lib/api";\n\nexport function LoginForm() {\n  return <form onSubmit={() => login("a", "b")}>Login</form>;\n}\n',
    "web/src/app/page.tsx": 'import { LoginForm } from "../components/LoginForm";\n\nexport default function Page() {\n  return <main><LoginForm /></main>;\n}\n',
}

CATALOG = {  # other URLs simulate GitHub failure modes
    ("nobody", "missing"): RepositoryNotFound(),
    ("private", "secret"): RepositoryAccessDenied("Private repositories are not supported without a GitHub token."),
    ("empty", "repo"): RepositoryEmpty(),
}


class DemoLLM(LLMProvider):
    """Deterministic stand-in: composes an answer from the <source> blocks in the prompt and cites them."""

    name, model, generative = "demo", "demo-model-1", True

    def __init__(self, delay: float = 0.012):
        self.delay = delay

    async def stream(self, messages, *, system="", **kw):
        user = messages[-1].content
        question = (re.search(r"<question>\s*(.*?)\s*</question>", user, re.S) or [None, ""])[1]
        sources = re.findall(r'<source id="(S\d+)" path="([^"]*)" lines="(\d+)-(\d+)"(?: symbol="([^"]*)")?[^>]*>\n(.*?)\n</source>', user, re.S)
        delay = self.delay * (6 if "SLOW" in question else 1)
        if not sources:
            text = "I couldn't find anything in the indexed repository that answers this question."
        else:
            sid, path, a, b, symbol, code = sources[0]
            lines = [f"Here is what the repository shows about **{' '.join(query_terms(question)[:3]) or 'this'}**.\n\n",
                     f"The most relevant code is `{symbol or path}` in `{path}` (lines {a}-{b}) [{sid}]:\n\n",
                     f"```python\n{code[:420]}\n```\n\n"]
            if len(sources) > 1:
                lines.append("Related code:\n\n")
                lines += [f"- `{p}` lines {x}-{y} [{i}]\n" for i, p, x, y, *_ in sources[1:4]]
            if "GHOST" in question:
                lines.append("\nSee also `src/ghost_module.py` for details.\n")
            if "BADCITE" in question:
                lines.append("\nThis is also covered elsewhere [S99].\n")
            text = "".join(lines)
        words = re.findall(r"\S+\s*|\n+", text)
        for i, w in enumerate(words):
            await asyncio.sleep(delay)
            if "ERROR" in question and i > 8:
                raise LLMError("The demo model failed on purpose (ERROR in the question).")
            yield StreamEvent("delta", text=w)
        yield StreamEvent("usage", usage=Usage(len(user) // 4, len(text) // 4))
        yield StreamEvent("done", finish_reason="stop")


class KeywordRetriever:
    """Keyword stand-in for HybridRetriever (the real one needs Postgres): same RetrievalResult contract."""

    def __init__(self, store):
        self.store = store

    async def retrieve(self, repository_id, question, *, history=None, file_hint=None, selection=None):
        terms = set(query_terms(question)) | ({file_hint.lower()} if file_hint else set())
        scored = []
        for cid, c in self.store.chunks.get(repository_id, {}).items():
            hay = (c["file_path"] + " " + (c["symbol"] or "") + " " + c["content"]).lower()
            hits = sum(1 for t in terms if t and t.lower() in hay)
            if file_hint and c["file_path"] == file_hint:
                hits += 3
            if hits:
                scored.append((hits, cid, c))
        scored.sort(key=lambda t: (-t[0], t[2]["file_path"], t[2]["start_line"]))
        chunks = [RetrievedChunk(id=cid, file_path=c["file_path"], start_line=c["start_line"], end_line=c["end_line"],
                                 content=c["content"], symbol=c["symbol"], symbol_kind=c["symbol_kind"], language=c["language"],
                                 score=float(h), sources=["keyword"], metadata=c["metadata"]) for h, cid, c in scored[:6]]
        return RetrievalResult(chunks, plan_query(question, history, file_hint), {"total": 1}, {"returned": len(chunks)})


class Demo:
    def __init__(self, *, index_delay: float = 0.25, token_delay: float = 0.012):
        self.tmp = Path(tempfile.mkdtemp(prefix="repomind-demo-"))
        self.remote = self.tmp / "remote"
        for rel, content in SAMPLE.items():
            p = self.remote / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        s = Settings()
        s.cache_dir, s.embed_batch_size, s.embed_concurrency, s.index_batch_files = str(self.tmp / "cache"), 6, 1, 4
        s.rate_limit_enabled = False
        self.settings = s
        self.store = MemoryApiStore()
        self.embedder = HashingEmbedder(s.embedding_dim)
        self.index_delay = index_delay
        self.llm = DemoLLM(token_delay)
        self.retriever = KeywordRetriever(self.store)
        self.tasks: set[asyncio.Task] = set()
        self.repos = RepositoryService(self.store, self.enqueue, retriever=self.retriever, metadata_fetcher=self.metadata,
                                       settings=s, workdir_root=self.tmp / "work")
        self.chat = ChatService(self.store, self.retriever, self.llm, settings=s)
        self.limiter = RateLimiter(enabled=False)

    async def metadata(self, parsed):
        err = CATALOG.get((parsed.owner.lower(), parsed.name.lower()))
        if err:
            raise err
        if parsed.name.lower() == "huge":
            from repomind_common.errors import RepositoryTooLarge
            raise RepositoryTooLarge("This repository is about 900 MB; the limit is 200 MB.")
        return RepoMetadata(owner=parsed.owner, name=parsed.name, description="A small demo shop: FastAPI backend, Next.js storefront.",
                            default_branch="main", size_kb=180, private=False, archived=False, fork=False, stars=1280, language="Python",
                            topics=[], html_url=f"https://github.com/{parsed.owner}/{parsed.name}", commit_sha="c0ffee1234567890" + "a" * 24)

    async def fetch(self, parsed, ref, workdir):
        shutil.rmtree(workdir, ignore_errors=True)
        dest = workdir / "src" / "shop-main"
        shutil.copytree(self.remote, dest)
        await asyncio.sleep(self.index_delay)
        return dest

    async def enqueue(self, job_id, repo_id):
        pipeline = IndexPipeline(self.store, embedder=_SlowEmbedder(self.embedder, self.index_delay / 3), llm=None, fetcher=self.fetch,
                                 metadata_fetcher=self.metadata, settings=self.settings, workdir_root=self.tmp / "work")
        task = asyncio.ensure_future(pipeline.run(job_id))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def config(self):
        return describe_config(self.settings, self.llm, self.embedder)


class _SlowEmbedder:
    def __init__(self, inner, delay):
        self.inner, self.delay = inner, delay
        self.name, self.model, self.dim, self.max_batch_size = inner.name, inner.model, inner.dim, inner.max_batch_size

    def check_configured(self):
        pass

    async def embed(self, texts):
        await asyncio.sleep(self.delay)
        return await self.inner.embed(texts)


# ------------------------------------------------------------------------------ HTTP layer
ID = r"(?P<repo_id>[^/]+)"
ROUTES: list[tuple[str, str, str]] = [
    ("POST", r"/api/repositories", "create"), ("GET", r"/api/repositories", "list"),
    ("GET", rf"/api/repositories/{ID}", "get"), ("DELETE", rf"/api/repositories/{ID}", "delete"),
    ("POST", rf"/api/repositories/{ID}/index", "start_index"), ("GET", rf"/api/repositories/{ID}/index/status", "index_status"),
    ("GET", rf"/api/repositories/{ID}/index/jobs", "index_jobs"), ("POST", rf"/api/repositories/{ID}/index/cancel", "cancel_index"),
    ("POST", rf"/api/repositories/{ID}/scan", "scan"), ("GET", rf"/api/repositories/{ID}/preview", "preview"),
    ("GET", rf"/api/repositories/{ID}/files", "list_files"), ("GET", rf"/api/repositories/{ID}/files/(?P<path>.+)", "get_file"),
    ("GET", rf"/api/repositories/{ID}/architecture", "architecture"),
    ("GET", rf"/api/repositories/{ID}/architecture/nodes/(?P<node_id>[^/]+)", "architecture_node"),
    ("POST", rf"/api/repositories/{ID}/search", "search"), ("POST", rf"/api/repositories/{ID}/chat", "chat"),
    ("GET", rf"/api/repositories/{ID}/conversations", "list_conversations"),
    ("GET", rf"/api/repositories/{ID}/conversations/(?P<cid>[^/]+)", "get_conversation"),
    ("PATCH", rf"/api/repositories/{ID}/conversations/(?P<cid>[^/]+)", "rename_conversation"),
    ("DELETE", rf"/api/repositories/{ID}/conversations/(?P<cid>[^/]+)", "delete_conversation"),
    ("GET", r"/api/config", "config"),
]
COMPILED = [(m, re.compile("^" + p + "$"), h) for m, p, h in ROUTES]
STATUS_TEXT = {200: "OK", 201: "Created", 202: "Accepted", 204: "No Content", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
               409: "Conflict", 413: "Payload Too Large", 422: "Unprocessable Entity", 429: "Too Many Requests", 500: "Internal Server Error",
               502: "Bad Gateway", 503: "Service Unavailable"}


class Server:
    def __init__(self, demo: Demo, static: Path | None):
        self.demo, self.static = demo, static

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        method, target, _ = lines[0].split(" ", 2)
        headers = {k.lower(): v for k, v in (ln.split(": ", 1) for ln in lines[1:] if ": " in ln)}
        body = b""
        if headers.get("content-length"):
            body = await reader.readexactly(int(headers["content-length"]))
        url = urlsplit(target)
        try:
            await self.dispatch(method, unquote(url.path), parse_qs(url.query), body, reader, writer)
        except (ConnectionError, asyncio.CancelledError):
            pass
        except Exception as exc:  # pragma: no cover
            await self.send_json(writer, 500, {"error": {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}})
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def send(self, writer, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        hdr = {"Content-Type": ctype, "Content-Length": str(len(body)), "Access-Control-Allow-Origin": "*",
               "Access-Control-Allow-Headers": "*", "Access-Control-Allow-Methods": "*", "Connection": "close", **(extra or {})}
        writer.write((f"HTTP/1.1 {status} {STATUS_TEXT.get(status, 'OK')}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdr.items()) + "\r\n").encode() + body)
        await writer.drain()

    async def send_json(self, writer, status: int, data) -> None:
        await self.send(writer, status, json.dumps(data, default=str).encode(), "application/json")

    async def dispatch(self, method, path, query, body, reader, writer) -> None:
        if method == "OPTIONS":
            return await self.send(writer, 204, b"", "text/plain")
        if not path.startswith("/api/"):
            return await self.serve_static(path, writer)
        for m, rx, name in COMPILED:
            hit = rx.match(path)
            if m == method and hit:
                args = hit.groupdict()
                payload = json.loads(body) if body else {}
                try:
                    if name == "chat":
                        return await self.chat(args["repo_id"], payload, reader, writer)
                    status, data = await getattr(self, "h_" + name)(args, payload, {k: v[0] for k, v in query.items()})
                except RepoMindError as exc:
                    headers = {"Retry-After": str(exc.details["retry_after"])} if "retry_after" in exc.details else None
                    return await self.send(writer, exc.http_status, json.dumps({"error": exc.to_dict(), "detail": exc.message}).encode(),
                                           "application/json", headers)
                return await self.send_json(writer, status, data)
        await self.send_json(writer, 404, {"error": {"code": "not_found", "message": "No such endpoint."}, "detail": "Not found"})

    async def serve_static(self, path: str, writer) -> None:
        if not self.static:
            return await self.send(writer, 404, b"no static dir", "text/plain")
        rel = path.lstrip("/") or "index.html"
        f = (self.static / rel).resolve()
        if self.static.resolve() not in f.parents or not f.is_file():
            f = self.static / "index.html"
        await self.send(writer, 200, f.read_bytes(), mimetypes.guess_type(str(f))[0] or "application/octet-stream")

    # ---- handlers (same calls as api/app/routers/repositories.py)
    async def h_create(self, a, b, q):
        if not isinstance(b.get("url"), str) or len(b["url"]) < 3 or len(b["url"]) > 300:
            raise ValidationFailed("A GitHub URL is required.")
        out = await self.demo.repos.create(b["url"], mode=b.get("mode", "auto"), force=bool(b.get("force")), settings=b.get("settings"))
        return (201 if out["created"] else 200), out

    async def h_list(self, a, b, q):
        return 200, {"repositories": await self.demo.repos.list()}

    async def h_get(self, a, b, q):
        return 200, await self.demo.repos.get(a["repo_id"])

    async def h_delete(self, a, b, q):
        await self.demo.repos.delete(a["repo_id"])
        return 200, {"ok": True}

    async def h_start_index(self, a, b, q):
        return 202, await self.demo.repos.start_index(a["repo_id"], force=bool(b.get("force")), settings=b.get("settings"))

    async def h_index_status(self, a, b, q):
        return 200, await self.demo.repos.status(a["repo_id"], q.get("job_id"))

    async def h_index_jobs(self, a, b, q):
        return 200, await self.demo.repos.jobs(a["repo_id"], int(q.get("limit", 20)))

    async def h_cancel_index(self, a, b, q):
        return 200, await self.demo.repos.cancel(a["repo_id"])

    async def h_scan(self, a, b, q):
        return 202, await self.demo.repos.scan(a["repo_id"], b.get("settings"))

    async def h_preview(self, a, b, q):
        return 200, await self.demo.repos.preview(a["repo_id"])

    async def h_list_files(self, a, b, q):
        return 200, await self.demo.repos.file_tree(a["repo_id"], q=q.get("q"))

    async def h_get_file(self, a, b, q):
        return 200, await self.demo.repos.file(a["repo_id"], a["path"], start=int(q["start"]) if "start" in q else None,
                                               end=int(q["end"]) if "end" in q else None)

    async def h_architecture(self, a, b, q):
        return 200, await self.demo.repos.architecture(a["repo_id"])

    async def h_architecture_node(self, a, b, q):
        return 200, await self.demo.repos.architecture_node(a["repo_id"], a["node_id"])

    async def h_search(self, a, b, q):
        return 200, await self.demo.repos.search(a["repo_id"], b.get("query", ""), k=int(b.get("k", 10)))

    async def h_list_conversations(self, a, b, q):
        return 200, await self.demo.chat.list_conversations(a["repo_id"])

    async def h_get_conversation(self, a, b, q):
        return 200, await self.demo.chat.get_conversation(a["repo_id"], a["cid"])

    async def h_rename_conversation(self, a, b, q):
        return 200, await self.demo.chat.rename_conversation(a["repo_id"], a["cid"], b.get("title", ""))

    async def h_delete_conversation(self, a, b, q):
        return 200, await self.demo.chat.delete_conversation(a["repo_id"], a["cid"])

    async def h_config(self, a, b, q):
        return 200, self.demo.config()

    async def chat(self, repo_id, b, reader, writer) -> None:
        sel = b.get("selection")
        try:
            run = await self.demo.chat.prepare(repo_id, b.get("message", ""), conversation_id=b.get("conversation_id"), file=b.get("file"),
                                               selection=sel, regenerate_message_id=b.get("regenerate_message_id"))
        except RepoMindError as exc:
            return await self.send(writer, exc.http_status, json.dumps({"error": exc.to_dict(), "detail": exc.message}).encode(), "application/json")
        if b.get("stream") is False:
            return await self.send_json(writer, 200, await run.collect())
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache, no-transform\r\n"
                     b"Access-Control-Allow-Origin: *\r\nConnection: close\r\n\r\n")
        await writer.drain()

        async def pump():
            async for frame in sse_stream(run.events(), heartbeat=5):
                writer.write(frame.encode())
                await writer.drain()

        pumping = asyncio.ensure_future(pump())
        watcher = asyncio.ensure_future(reader.read(1))  # returns b"" when the browser closes the connection (abort / stop)
        done, _ = await asyncio.wait({pumping, watcher}, return_when=asyncio.FIRST_COMPLETED)
        if pumping not in done:
            pumping.cancel()  # same effect as Starlette cancelling the response when the client disconnects
        watcher.cancel()
        await asyncio.gather(pumping, watcher, return_exceptions=True)


async def serve(port: int, static: Path | None, index_delay: float, token_delay: float) -> None:
    demo = Demo(index_delay=index_delay, token_delay=token_delay)
    server = Server(demo, static)
    srv = await asyncio.start_server(server.handle, "127.0.0.1", port)
    print(f"RepoMind dev server on http://127.0.0.1:{port} (sample repo: github.com/demo/shop)", flush=True)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    configure_logging("WARNING", "devserver")
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--static", type=Path, default=None)
    ap.add_argument("--index-delay", type=float, default=0.25)
    ap.add_argument("--token-delay", type=float, default=0.012)
    a = ap.parse_args()
    try:
        asyncio.run(serve(a.port, a.static, a.index_delay, a.token_delay))
    except KeyboardInterrupt:
        pass
