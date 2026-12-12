"""Repository intelligence API: ingest, index, explore, architecture, search and chat.

Routers are intentionally thin: validation (pydantic), rate limiting, then a call into the tested service layer.
Typed errors raised by the services are turned into JSON responses by the handlers in app.main.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.deps import current_user_id, rate_limit, require_repo_access, services
from repomind_common.services.sse import sse_stream

router = APIRouter(dependencies=[Depends(require_repo_access)])


# ----------------------------------------------------------------------------- request models
class CreateRepositoryBody(BaseModel):
    url: str = Field(min_length=3, max_length=300, description="https://github.com/owner/repository")
    mode: Literal["auto", "manual"] = "auto"
    force: bool = False
    settings: dict | None = Field(default=None, description="Manual-mode filters / chunking overrides")


class IndexBody(BaseModel):
    force: bool = False
    settings: dict | None = None


class ScanBody(BaseModel):
    settings: dict | None = None


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(default=10, ge=1, le=30)


class SelectionBody(BaseModel):
    text: str = Field(max_length=8000)
    file: str | None = Field(default=None, max_length=1000)
    start_line: int | None = Field(default=None, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class ChatBody(BaseModel):
    message: str = Field(default="", max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64)
    file: str | None = Field(default=None, max_length=1000)
    selection: SelectionBody | None = None
    regenerate_message_id: str | None = Field(default=None, max_length=64)
    stream: bool = True


class RenameBody(BaseModel):
    title: str = Field(min_length=1, max_length=120)


# ----------------------------------------------------------------------------- repositories
@router.post("", status_code=200)
async def create_repository(body: CreateRepositoryBody, request: Request, response: Response):
    """Validate the GitHub URL, confirm the repository exists, and (auto mode) start indexing."""
    await rate_limit(request, "create", 10)
    out = await services(request).repos.create(body.url, mode=body.mode, force=body.force, settings=body.settings,
                                               user_id=current_user_id(request))
    response.status_code = 201 if out["created"] else 200
    return out


@router.get("")
async def list_repositories(request: Request):
    await rate_limit(request, "read", 300)
    return {"repositories": await services(request).repos.list(current_user_id(request))}


@router.get("/{repo_id}")
async def get_repository(repo_id: str, request: Request):
    await rate_limit(request, "read", 300)
    return await services(request).repos.get(repo_id)


@router.delete("/{repo_id}")
async def delete_repository(repo_id: str, request: Request):
    await rate_limit(request, "write", 30)
    await services(request).repos.delete(repo_id, user_id=current_user_id(request))
    return {"ok": True}


# ----------------------------------------------------------------------------- indexing
@router.post("/{repo_id}/index", status_code=202)
async def start_index(repo_id: str, body: IndexBody, request: Request):
    await rate_limit(request, "index", 10)
    return await services(request).repos.start_index(repo_id, force=body.force, settings=body.settings,
                                                  user_id=current_user_id(request))


@router.get("/{repo_id}/index/status")
async def index_status(repo_id: str, request: Request, job_id: str | None = Query(default=None, max_length=64)):
    await rate_limit(request, "poll", 600)
    return await services(request).repos.status(repo_id, job_id)


@router.get("/{repo_id}/index/jobs")
async def index_jobs(repo_id: str, request: Request, limit: int = Query(default=20, ge=1, le=50)):
    await rate_limit(request, "read", 300)
    return await services(request).repos.jobs(repo_id, limit)


@router.post("/{repo_id}/index/cancel")
async def cancel_index(repo_id: str, request: Request):
    await rate_limit(request, "write", 30)
    return await services(request).repos.cancel(repo_id, user_id=current_user_id(request))


# manual mode ------------------------------------------------------------------
@router.post("/{repo_id}/scan", status_code=202)
async def scan_repository(repo_id: str, body: ScanBody, request: Request):
    """Download + analyze + preview filtering/chunking for the given settings, without indexing."""
    await rate_limit(request, "index", 10)
    return await services(request).repos.scan(repo_id, body.settings, user_id=current_user_id(request))


@router.get("/{repo_id}/preview")
async def preview(repo_id: str, request: Request):
    await rate_limit(request, "read", 300)
    return await services(request).repos.preview(repo_id)


# ----------------------------------------------------------------------------- explorer
@router.get("/{repo_id}/files")
async def list_files(repo_id: str, request: Request, q: str | None = Query(default=None, max_length=200)):
    await rate_limit(request, "read", 300)
    return await services(request).repos.file_tree(repo_id, q=q)


@router.get("/{repo_id}/files/{path:path}")
async def get_file(repo_id: str, path: str, request: Request, start: int | None = Query(default=None, ge=1),
                   end: int | None = Query(default=None, ge=1)):
    await rate_limit(request, "read", 300)
    return await services(request).repos.file(repo_id, path, start=start, end=end)


# ----------------------------------------------------------------------------- architecture & search
@router.get("/{repo_id}/architecture")
async def get_architecture(repo_id: str, request: Request):
    await rate_limit(request, "read", 300)
    return await services(request).repos.architecture(repo_id)


@router.get("/{repo_id}/architecture/nodes/{node_id}")
async def get_architecture_node(repo_id: str, node_id: str, request: Request):
    await rate_limit(request, "read", 300)
    return await services(request).repos.architecture_node(repo_id, node_id)


@router.post("/{repo_id}/search")
async def search(repo_id: str, body: SearchBody, request: Request):
    await rate_limit(request, "search", 60)
    return await services(request).repos.search(repo_id, body.query, k=body.k)


# ----------------------------------------------------------------------------- chat
@router.post("/{repo_id}/chat")
async def chat(repo_id: str, body: ChatBody, request: Request):
    """Ask a question. Streams Server-Sent Events (meta, sources, delta*, citations, done | error) by default;
    ``stream=false`` returns the finished answer as JSON. Closing the connection stops generation."""
    await rate_limit(request, "chat", 30)
    run = await services(request).chat.prepare(
        repo_id, body.message, conversation_id=body.conversation_id, file=body.file,
        selection=body.selection.model_dump(exclude_none=True) if body.selection else None,
        regenerate_message_id=body.regenerate_message_id, user_id=current_user_id(request))
    if not body.stream:
        return JSONResponse(await run.collect())
    return StreamingResponse(
        sse_stream(run.events()), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


@router.get("/{repo_id}/conversations")
async def list_conversations(repo_id: str, request: Request):
    await rate_limit(request, "read", 300)
    return await services(request).chat.list_conversations(repo_id, user_id=current_user_id(request))


@router.get("/{repo_id}/conversations/{conversation_id}")
async def get_conversation(repo_id: str, conversation_id: str, request: Request):
    await rate_limit(request, "read", 300)
    return await services(request).chat.get_conversation(repo_id, conversation_id, user_id=current_user_id(request))


@router.patch("/{repo_id}/conversations/{conversation_id}")
async def rename_conversation(repo_id: str, conversation_id: str, body: RenameBody, request: Request):
    await rate_limit(request, "write", 30)
    return await services(request).chat.rename_conversation(repo_id, conversation_id, body.title,
                                                           user_id=current_user_id(request))


@router.delete("/{repo_id}/conversations/{conversation_id}")
async def delete_conversation(repo_id: str, conversation_id: str, request: Request):
    await rate_limit(request, "write", 30)
    return await services(request).chat.delete_conversation(repo_id, conversation_id, user_id=current_user_id(request))
