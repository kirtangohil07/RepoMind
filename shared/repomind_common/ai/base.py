"""Provider interfaces. Application code depends only on these, never on a vendor SDK."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable

from repomind_common.errors import ProviderNotConfigured


@dataclass
class ChatMessage:
    role: str  # "user" | "assistant"
    content: str


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


@dataclass
class StreamEvent:
    type: str  # "delta" | "usage" | "done"
    text: str = ""
    usage: Usage | None = None
    finish_reason: str | None = None


@dataclass
class Completion:
    text: str
    usage: Usage = field(default_factory=Usage)
    finish_reason: str | None = None


class TransientHTTPError(Exception):
    """Raised by HTTP clients for retryable transport failures (timeouts, resets)."""


class LLMProvider(ABC):
    name: str = "base"
    model: str = ""
    generative: bool = True  # False => cannot write answers (extractive fallback is used instead)

    def check_configured(self) -> None:
        """Raise ProviderNotConfigured if required credentials are missing."""

    @abstractmethod
    def stream(self, messages: list[ChatMessage], *, system: str = "", max_tokens: int = 1500,
               temperature: float = 0.2, json_mode: bool = False) -> AsyncIterator[StreamEvent]:
        """Yield ``delta`` events as text arrives, then one ``usage`` and one ``done`` event."""

    async def complete(self, messages: list[ChatMessage], **kw) -> Completion:
        parts: list[str] = []
        usage = Usage()
        finish = None
        async for ev in self.stream(messages, **kw):
            if ev.type == "delta":
                parts.append(ev.text)
            elif ev.type == "usage" and ev.usage:
                usage.add(ev.usage)
            elif ev.type == "done":
                finish = ev.finish_reason
        return Completion("".join(parts), usage, finish)


class EmbeddingProvider(ABC):
    name: str = "base"
    model: str = ""
    dim: int = 384
    max_batch_size: int = 64

    def check_configured(self) -> None:
        """Raise ProviderNotConfigured if required credentials are missing."""

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed one batch. Output order matches input; every vector has length ``dim``."""


ClientFactory = Callable[[], object]
CancelCheck = Callable[[], "bool | Awaitable[bool]"]


def require_key(provider: str, key: str, env_name: str) -> None:
    if not key:
        raise ProviderNotConfigured(
            f"{provider} is selected but {env_name} is not set. Add it to your .env file, "
            "or choose another provider (AI_PROVIDER=local | hash).")
