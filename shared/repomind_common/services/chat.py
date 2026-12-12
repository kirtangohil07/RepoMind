"""Repository chat: retrieval-grounded answers, streamed, persisted, stoppable and regenerable."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from repomind_common.ai.base import Usage
from repomind_common.ai.citations import ground_answer
from repomind_common.ai.prompts import BuiltPrompt, build_chat_prompt, build_extractive_answer
from repomind_common.config import Settings, get_settings
from repomind_common.errors import (
    ConversationNotFound, LLMError, NotFound, RepoMindError, RepositoryNotReady, ValidationFailed)
from repomind_common.services.validation import clean_path, jsonable, parse_uuid

logger = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 4000
MAX_SELECTION_CHARS = 8000
HISTORY_MESSAGES = 10


def _title(message: str) -> str:
    t = " ".join(message.split())
    return t[:60] + ("…" if len(t) > 60 else "")


def _clean_selection(sel: object) -> dict | None:
    if not sel:
        return None
    if not isinstance(sel, dict):
        raise ValidationFailed("Invalid selection.")
    text = sel.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    out = {"text": text[:MAX_SELECTION_CHARS]}
    if sel.get("file"):
        out["file"] = clean_path(sel["file"])
    for k in ("start_line", "end_line"):
        v = sel.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 10_000_000:
            out[k] = v
    return out


@dataclass
class ChatRun:
    """Everything decided before streaming starts; ``events()`` then produces the response."""
    service: "ChatService"
    repo: dict
    conversation: dict
    user_message: dict
    assistant_message: dict
    prompt: BuiltPrompt
    retrieval: object
    question: str
    warnings: list[str] = field(default_factory=list)

    @property
    def meta(self) -> dict:
        llm = self.service.llm
        return {"conversation_id": self.conversation["id"], "user_message_id": self.user_message["id"],
                "assistant_message_id": self.assistant_message["id"], "intent": self.prompt.intent,
                "model": getattr(llm, "model", ""), "provider": getattr(llm, "name", ""),
                "generative": bool(getattr(llm, "generative", False)), "warnings": list(self.warnings)}

    async def events(self) -> AsyncIterator[dict]:
        svc, store, msg_id = self.service, self.service.store, self.assistant_message["id"]
        t0 = time.monotonic()
        text: list[str] = []
        usage = Usage()
        finished = False
        yield {"event": "meta", "data": self.meta}
        chunks = self.retrieval.chunks
        yield {"event": "sources", "data": {
            "count": len(chunks), "degraded": self.retrieval.degraded,
            "sources": [{"id": s.id, "file": s.file_path, "start_line": s.start_line, "end_line": s.end_line,
                         "symbol": s.symbol, "kind": s.kind, "flagged": bool(s.flagged)} for s in self.prompt.sources]}}
        used_model = getattr(svc.llm, "model", None)
        try:
            sources = self.prompt.sources
            if not svc.llm.generative or not chunks:
                # No model, or nothing in the indexed repo matched: never let the model answer from
                # general knowledge. The extractive answer shows the evidence, or says nothing matched.
                answer, sources = build_extractive_answer(self.question, chunks)
                text.append(answer)
                yield {"event": "delta", "data": {"text": answer}}
            else:
                deadline = t0 + svc.s.chat_timeout_s
                async for ev in svc.llm.stream(self.prompt.messages, system=self.prompt.system,
                                               max_tokens=svc.s.llm_max_tokens, temperature=svc.s.llm_temperature):
                    if time.monotonic() > deadline:
                        raise LLMError("The AI provider took too long to answer. Please try again.")
                    if ev.type == "delta":
                        text.append(ev.text)
                        yield {"event": "delta", "data": {"text": ev.text}}
                    elif ev.type == "usage" and ev.usage:
                        usage.add(ev.usage)
                    elif ev.type == "model" and ev.text:  # a fallback model took over (primary overloaded)
                        used_model = ev.text
                        yield {"event": "model", "data": {"model": used_model}}
            raw = "".join(text)
            known = {f["path"] for f in await store.list_files(self.repo["id"])}
            grounded = ground_answer(raw, sources, known)
            warnings = list(self.warnings)
            if grounded["unverified_paths"]:
                warnings.append("unverified_paths")
            if chunks and not grounded["has_citations"] and svc.llm.generative:
                warnings.append("no_citations")
            if not chunks:
                warnings.append("no_sources")
            latency = int((time.monotonic() - t0) * 1000)
            await store.update_message(
                msg_id, content=grounded["answer"], citations=grounded["citations"],
                retrieval=[c.trace() for c in chunks], model=used_model, latency_ms=latency,
                tokens_in=usage.input_tokens or None, tokens_out=usage.output_tokens or None, status="complete")
            await store.touch_conversation(self.conversation["id"])
            finished = True
            yield {"event": "citations", "data": {
                "citations": grounded["citations"], "unknown_ids": grounded["unknown_citation_ids"],
                "unverified_paths": grounded["unverified_paths"],
                "answer": grounded["answer"] if grounded["answer"] != raw else None}}
            yield {"event": "done", "data": {"message_id": msg_id, "latency_ms": latency, "warnings": warnings,
                                             "usage": {"input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens}}}
            logger.info("chat repo=%s intent=%s sources=%d latency_ms=%d tokens=%d/%d", self.repo["id"],
                        self.prompt.intent, len(chunks), latency, usage.input_tokens, usage.output_tokens)
        except RepoMindError as exc:
            finished = True
            await svc._save_partial(msg_id, text, "error", exc.message)
            yield {"event": "error", "data": {"code": exc.code, "message": exc.message, "message_id": msg_id,
                                               "partial": bool(text)}}
        except Exception as exc:
            finished = True
            logger.exception("chat generation crashed")
            msg = f"Something went wrong while generating the answer ({type(exc).__name__})."
            await svc._save_partial(msg_id, text, "error", msg)
            yield {"event": "error", "data": {"code": "internal_error", "message": msg, "message_id": msg_id,
                                               "partial": bool(text)}}
        finally:
            if not finished:  # client disconnected / "stop generating": keep what was produced
                await asyncio.shield(svc._save_partial(msg_id, text, "stopped", None))


    async def collect(self) -> dict:
        """Run to completion without streaming; returns the final message payload or raises on error."""
        text, final, error = [], {}, None
        meta = self.meta
        async for ev in self.events():
            if ev["event"] == "delta":
                text.append(ev["data"]["text"])
            elif ev["event"] == "model":  # a fallback model answered
                meta = {**meta, "model": ev["data"]["model"]}
            elif ev["event"] == "citations":
                final["citations"] = ev["data"]
                if ev["data"].get("answer") is not None:
                    text = [ev["data"]["answer"]]
            elif ev["event"] == "done":
                final["done"] = ev["data"]
            elif ev["event"] == "error":
                error = ev["data"]
        if error:
            raise RepoMindError(error["message"], details={"code": error["code"]})
        return jsonable({"meta": meta, "answer": "".join(text), **final})


class ChatService:
    def __init__(self, store, retriever, llm, *, settings: Settings | None = None):
        self.store, self.retriever, self.llm = store, retriever, llm
        self.s = settings or get_settings()

    async def _save_partial(self, msg_id: str, text: list[str], status: str, error: str | None) -> None:
        try:
            await self.store.update_message(msg_id, content="".join(text), status=status, error=error)
        except Exception:
            logger.exception("could not persist partial message %s", msg_id)

    async def prepare(self, repo_id: str, message: str, *, conversation_id: str | None = None, file: str | None = None,
                      selection: dict | None = None, regenerate_message_id: str | None = None,
                      user_id: str | None = None) -> ChatRun:
        rid = parse_uuid(repo_id, "repository")
        repo = await self.store.get_repository(rid)
        if not repo:
            raise NotFound("Repository not found.")
        if repo["index_status"] not in ("ready", "stale"):
            raise RepositoryNotReady(f"This repository is {repo['index_status']}; chat is available once indexing finishes.")
        self.llm.check_configured()
        warnings = ["index_stale"] if repo["index_status"] == "stale" else []

        # Validate every user-supplied field before touching the database (no orphan conversations on bad input).
        sel = _clean_selection(selection)
        file_hint = clean_path(file) if file else None

        # --- conversation + the question
        if conversation_id:
            conv = await self.store.get_conversation(rid, parse_uuid(conversation_id, "conversation"), user_id)
            if not conv:
                raise ConversationNotFound()
        else:
            conv = None
        if regenerate_message_id:
            if not conv:
                raise ValidationFailed("Regenerating needs an existing conversation.")
            msgs = await self.store.list_messages(conv["id"], 200)
            last = msgs[-1] if msgs else None
            if not last or last["id"] != parse_uuid(regenerate_message_id, "message") or last["role"] != "assistant":
                raise ValidationFailed("Only the latest answer can be regenerated.")
            question_msg = next((m for m in reversed(msgs[:-1]) if m["role"] == "user"), None)
            if not question_msg:
                raise ValidationFailed("There is no question to regenerate an answer for.")
            await self.store.delete_message(last["id"])
            question = question_msg["content"]
            user_msg = question_msg
            history_src = [m for m in msgs[:-1] if m["id"] != question_msg["id"]]
        else:
            question = (message or "").strip()
            if not question:
                raise ValidationFailed("Type a question first.")
            if len(question) > MAX_MESSAGE_CHARS:
                raise ValidationFailed(f"Questions are limited to {MAX_MESSAGE_CHARS} characters.")
            if conv is None:
                conv = await self.store.create_conversation(rid, _title(question), user_id)
                history_src = []
            else:
                history_src = await self.store.list_messages(conv["id"], HISTORY_MESSAGES)
            user_msg = await self.store.add_message(conv["id"], "user", question)

        history = [{"role": m["role"], "content": m["content"], "citations": m.get("citations") or []}
                   for m in history_src[-HISTORY_MESSAGES:] if m.get("content") and m.get("status") in (None, "complete", "stopped")]
        retrieval = await self.retriever.retrieve(rid, question, history=history, file_hint=file_hint, selection=sel)
        prompt = build_chat_prompt(question, retrieval.chunks, repo=repo, history=history, selection=sel)
        if prompt.flagged_sources:
            logger.warning("instruction-like text in sources %s (repo %s)", prompt.flagged_sources, rid)
        assistant = await self.store.add_message(conv["id"], "assistant", "", status="streaming")
        return ChatRun(self, repo, conv, user_msg, assistant, prompt, retrieval, question, warnings)

    async def answer(self, *args, **kwargs) -> dict:
        """Non-streaming convenience: prepare and run to completion."""
        return await (await self.prepare(*args, **kwargs)).collect()

    # ---- conversations
    async def list_conversations(self, repo_id: str, *, user_id: str | None = None) -> dict:
        rid = await self._repo_id(repo_id)
        return {"conversations": jsonable(await self.store.list_conversations(rid, user_id=user_id))}

    async def get_conversation(self, repo_id: str, conv_id: str, *, user_id: str | None = None) -> dict:
        rid = await self._repo_id(repo_id)
        conv = await self.store.get_conversation(rid, parse_uuid(conv_id, "conversation"), user_id)
        if not conv:
            raise ConversationNotFound()
        return jsonable({"conversation": conv, "messages": await self.store.list_messages(conv["id"], 500)})

    async def rename_conversation(self, repo_id: str, conv_id: str, title: str, *, user_id: str | None = None) -> dict:
        rid = await self._repo_id(repo_id)
        title = " ".join((title or "").split())[:120]
        if not title:
            raise ValidationFailed("A title is required.")
        if not await self.store.rename_conversation(rid, parse_uuid(conv_id, "conversation"), title, user_id):
            raise ConversationNotFound()
        return {"ok": True, "title": title}

    async def delete_conversation(self, repo_id: str, conv_id: str, *, user_id: str | None = None) -> dict:
        rid = await self._repo_id(repo_id)
        if not await self.store.delete_conversation(rid, parse_uuid(conv_id, "conversation"), user_id):
            raise ConversationNotFound()
        return {"ok": True}

    async def _repo_id(self, repo_id: str) -> str:
        rid = parse_uuid(repo_id, "repository")
        if not await self.store.get_repository(rid):
            raise NotFound("Repository not found.")
        return rid
