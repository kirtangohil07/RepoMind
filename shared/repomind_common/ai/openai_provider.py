"""OpenAI and OpenAI-compatible servers (Ollama, LM Studio, vLLM, Azure-style gateways)."""

from __future__ import annotations

import json
from typing import AsyncIterator

from repomind_common.ai.base import (
    ChatMessage, ClientFactory, EmbeddingProvider, LLMProvider, StreamEvent, Usage, require_key,
)
from repomind_common.ai.http import default_client_factory, open_stream, post_json
from repomind_common.errors import EmbeddingError, LLMError

_NEW_PARAM_PREFIXES = ("o1", "o3", "o4", "gpt-5")  # reasoning models: max_completion_tokens, no temperature


def _auth(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


class OpenAIChat(LLMProvider):
    def __init__(self, *, api_key: str, model: str, base_url: str = "https://api.openai.com/v1",
                 name: str = "openai", requires_key: bool = True, client_factory: ClientFactory | None = None,
                 key_label: str = "OpenAI", key_env: str = "OPENAI_API_KEY", extra_body: dict | None = None,
                 max_retries: int | None = None):
        self.name, self.model = name, model
        self.api_key, self.base_url = api_key, base_url.rstrip("/")
        self.requires_key = requires_key
        self.key_label, self.key_env = key_label, key_env
        self.extra_body = dict(extra_body or {})  # provider-specific request fields (e.g. reasoning_effort)
        self.max_retries = max_retries  # None = HTTP_MAX_RETRIES; 0 when a fallback model takes over instead
        self._factory = client_factory or default_client_factory

    def check_configured(self) -> None:
        if self.requires_key:
            require_key(self.key_label, self.api_key, self.key_env)

    def build_payload(self, messages: list[ChatMessage], system: str, max_tokens: int, temperature: float,
                      json_mode: bool) -> dict:
        msgs = ([{"role": "system", "content": system}] if system else []) + [
            {"role": m.role, "content": m.content} for m in messages]
        body: dict = {"model": self.model, "messages": msgs, "stream": True,
                      "stream_options": {"include_usage": True}}
        if self.model.startswith(_NEW_PARAM_PREFIXES):
            body["max_completion_tokens"] = max_tokens
        else:
            body["max_tokens"] = max_tokens
            body["temperature"] = temperature
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        body.update(self.extra_body)
        return body

    async def stream(self, messages, *, system: str = "", max_tokens: int = 1500, temperature: float = 0.2,
                     json_mode: bool = False) -> AsyncIterator[StreamEvent]:
        self.check_configured()
        body = self.build_payload(messages, system, max_tokens, temperature, json_mode)
        usage = Usage()
        finish = None
        client = self._factory()
        try:
            async for _event, data in open_stream(client, f"{self.base_url}/chat/completions", json_body=body,
                                                  headers=_auth(self.api_key), error_cls=LLMError, provider=self.name,
                                                  retries=self.max_retries):
                if data.strip() == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("error"):
                    raise LLMError(f"{self.name}: {obj['error'].get('message', 'stream error')}"[:300])
                if obj.get("usage"):
                    usage = Usage(obj["usage"].get("prompt_tokens", 0), obj["usage"].get("completion_tokens", 0))
                for choice in obj.get("choices") or []:
                    text = (choice.get("delta") or {}).get("content")
                    if text:
                        yield StreamEvent("delta", text=text)
                    finish = choice.get("finish_reason") or finish
        finally:
            close = getattr(client, "aclose", None)
            if close:
                await close()
        yield StreamEvent("usage", usage=usage)
        yield StreamEvent("done", finish_reason=finish)


class OpenAIEmbeddings(EmbeddingProvider):
    def __init__(self, *, api_key: str, model: str, dim: int, base_url: str = "https://api.openai.com/v1",
                 name: str = "openai", requires_key: bool = True, max_batch_size: int = 64,
                 client_factory: ClientFactory | None = None):
        self.name, self.model, self.dim = name, model, dim
        self.api_key, self.base_url = api_key, base_url.rstrip("/")
        self.requires_key, self.max_batch_size = requires_key, max_batch_size
        self._factory = client_factory or default_client_factory

    def check_configured(self) -> None:
        if self.requires_key:
            require_key("OpenAI", self.api_key, "OPENAI_API_KEY")

    def build_payload(self, texts: list[str]) -> dict:
        body: dict = {"model": self.model, "input": texts, "encoding_format": "float"}
        if self.model.startswith("text-embedding-3"):  # these models can return a shortened vector
            body["dimensions"] = self.dim
        return body

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        self.check_configured()
        client = self._factory()
        try:
            data = await post_json(client, f"{self.base_url}/embeddings", json_body=self.build_payload(texts),
                                   headers=_auth(self.api_key), error_cls=EmbeddingError, provider=self.name)
        finally:
            close = getattr(client, "aclose", None)
            if close:
                await close()
        items = sorted(data.get("data") or [], key=lambda d: d.get("index", 0))
        vectors = [d.get("embedding") for d in items]
        if len(vectors) != len(texts) or any(not isinstance(v, list) for v in vectors):
            raise EmbeddingError(f"{self.name}: expected {len(texts)} embeddings, received {len(vectors)}")
        got = len(vectors[0])
        if got != self.dim:
            e = EmbeddingError(
                f"Embedding model '{self.model}' returned {got}-dimensional vectors but EMBEDDING_DIM={self.dim}. "
                f"Set EMBEDDING_DIM={got} (the database vector column is rebuilt automatically on restart).")
            e.fatal = True  # type: ignore[attr-defined]
            raise e
        return vectors
