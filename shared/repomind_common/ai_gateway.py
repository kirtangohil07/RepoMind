"""Backwards-compatible facade over the provider layer (``repomind_common.ai``).

Existing callers (worker docs generator, reviewer, architecture router) keep using
``get_model_gateway().embed(...) / .complete(...)``. Unlike the old MockGateway this never
invents answers: with no chat model configured, ``complete`` raises ProviderNotConfigured.
"""

from __future__ import annotations

from repomind_common.ai.base import ChatMessage
from repomind_common.ai.embedding_pipeline import embed_texts
from repomind_common.ai.extractive import NOT_CONFIGURED
from repomind_common.ai.factory import get_embedding_provider, get_llm_provider
from repomind_common.config import get_settings
from repomind_common.errors import EmbeddingError, ProviderNotConfigured

__all__ = ["ModelGateway", "get_model_gateway"]


class ModelGateway:
    def __init__(self) -> None:
        self._settings = get_settings()
        self._embedder = get_embedding_provider(self._settings)
        self._llm = get_llm_provider(self._settings)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors, stats = await embed_texts(
            self._embedder, texts, concurrency=self._settings.embed_concurrency,
            max_chars=self._settings.embed_max_chars)
        if stats.failed or any(v is None for v in vectors):
            raise EmbeddingError(f"{stats.failed} of {len(texts)} texts could not be embedded: "
                                 f"{(stats.errors or ['unknown error'])[0]}")
        return vectors  # type: ignore[return-value]

    async def complete(self, prompt: str, system: str = "", model: str | None = None,
                       json_schema: dict | None = None) -> str:
        llm = get_llm_provider(self._settings, model=model) if model else self._llm
        if not llm.generative:
            raise ProviderNotConfigured(NOT_CONFIGURED)
        result = await llm.complete(
            [ChatMessage("user", prompt)], system=system or "You are a senior software architect.",
            max_tokens=self._settings.llm_max_tokens, temperature=self._settings.llm_temperature,
            json_mode=bool(json_schema))
        return result.text


def get_model_gateway() -> ModelGateway:
    return ModelGateway()
