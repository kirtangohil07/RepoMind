"""Model fallback: when a model is overloaded or rate limited, answer with the next one.

Free tiers (Gemini especially) regularly return 503 "high demand" or 429 for one model while others
are fine. A fallback only happens *before* any answer text has streamed, so a reply is never a
mix of two models.
"""

from __future__ import annotations

import logging
from typing import AsyncIterator

from repomind_common.ai.base import LLMProvider, StreamEvent
from repomind_common.errors import LLMError

logger = logging.getLogger(__name__)

FALLBACK_STATUS = {408, 429, 500, 502, 503, 504, 529}


def should_fall_back(exc: LLMError) -> bool:
    status = (exc.details or {}).get("status")
    if status is not None:
        return status in FALLBACK_STATUS
    msg = exc.message or ""
    return "connection lost" in msg or "network error" in msg


class FallbackChat(LLMProvider):
    """Tries each provider in order; the first one is the primary model."""

    def __init__(self, providers: list[LLMProvider]):
        if not providers:
            raise ValueError("FallbackChat needs at least one provider")
        self.providers = providers
        primary = providers[0]
        self.name, self.model = primary.name, primary.model
        self.generative = primary.generative
        self.fallback_models = [p.model for p in providers[1:]]

    def check_configured(self) -> None:
        self.providers[0].check_configured()

    async def stream(self, messages, **kw) -> AsyncIterator[StreamEvent]:
        last = len(self.providers) - 1
        for i, provider in enumerate(self.providers):
            started = False
            if i:  # tell the caller which model actually answers
                yield StreamEvent("model", text=provider.model)
            try:
                async for ev in provider.stream(messages, **kw):
                    if ev.type == "delta":
                        started = True
                    yield ev
                return
            except LLMError as exc:
                if started or i == last or not should_fall_back(exc):
                    raise
                logger.warning("%s unavailable (%s); falling back to %s",
                               provider.model, exc.message[:160], self.providers[i + 1].model)
