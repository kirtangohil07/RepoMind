"""Anthropic Messages API (chat only - Anthropic has no embeddings endpoint)."""

from __future__ import annotations

import json
from typing import AsyncIterator

from repomind_common.ai.base import ChatMessage, ClientFactory, LLMProvider, StreamEvent, Usage, require_key
from repomind_common.ai.http import default_client_factory, open_stream
from repomind_common.errors import LLMError

API_VERSION = "2023-06-01"


def normalize_messages(messages: list[ChatMessage]) -> list[dict]:
    """The API requires alternating roles starting with ``user``: merge runs, drop empties."""
    out: list[dict] = []
    for m in messages:
        role = "assistant" if m.role == "assistant" else "user"
        text = (m.content or "").strip()
        if not text:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n\n" + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


class AnthropicChat(LLMProvider):
    name = "anthropic"

    def __init__(self, *, api_key: str, model: str, base_url: str = "https://api.anthropic.com",
                 client_factory: ClientFactory | None = None):
        self.api_key, self.model = api_key, model
        self.base_url = base_url.rstrip("/")
        self._factory = client_factory or default_client_factory

    def check_configured(self) -> None:
        require_key("Anthropic", self.api_key, "ANTHROPIC_API_KEY")

    def build_payload(self, messages, system: str, max_tokens: int, temperature: float) -> dict:
        # ``temperature`` is accepted for interface parity but not sent: current Claude models reject
        # non-default sampling parameters with a 400.
        body: dict = {"model": self.model, "max_tokens": max_tokens,
                      "messages": normalize_messages(messages), "stream": True}
        if system:
            body["system"] = system
        return body

    async def stream(self, messages, *, system: str = "", max_tokens: int = 1500, temperature: float = 0.2,
                     json_mode: bool = False) -> AsyncIterator[StreamEvent]:
        self.check_configured()
        if json_mode:  # no native JSON mode: nudge via system prompt, callers still parse defensively
            system = (system + "\n\nRespond with a single valid JSON object and nothing else.").strip()
        body = self.build_payload(messages, system, max_tokens, temperature)
        if not body["messages"]:
            raise LLMError("anthropic: no user message to send")
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        usage = Usage()
        finish = None
        client = self._factory()
        try:
            async for event, data in open_stream(client, f"{self.base_url}/v1/messages", json_body=body,
                                                 headers=headers, error_cls=LLMError, provider=self.name):
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                kind = event or obj.get("type")
                if kind == "message_start":
                    usage.input_tokens = (obj.get("message", {}).get("usage") or {}).get("input_tokens", 0)
                elif kind == "content_block_delta":
                    delta = obj.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield StreamEvent("delta", text=delta["text"])
                elif kind == "message_delta":
                    usage.output_tokens = (obj.get("usage") or {}).get("output_tokens", usage.output_tokens)
                    finish = (obj.get("delta") or {}).get("stop_reason") or finish
                elif kind == "error":
                    msg = (obj.get("error") or {}).get("message", "stream error")
                    raise LLMError(f"anthropic: {msg}"[:300])
                elif kind == "message_stop":
                    break
        finally:
            close = getattr(client, "aclose", None)
            if close:
                await close()
        if finish == "refusal":
            raise LLMError("anthropic: the model declined to answer this question.")
        yield StreamEvent("usage", usage=usage)
        yield StreamEvent("done", finish_reason=finish)
