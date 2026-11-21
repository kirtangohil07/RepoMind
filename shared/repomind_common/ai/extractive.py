"""Fallback "LLM" used when no chat model is configured.

It never writes prose of its own. The chat engine detects ``generative = False`` and instead
renders the retrieved evidence verbatim with citations (see ``prompts.build_extractive_answer``).
"""

from __future__ import annotations

from typing import AsyncIterator

from repomind_common.ai.base import LLMProvider, StreamEvent
from repomind_common.errors import ProviderNotConfigured

NOT_CONFIGURED = (
    "No chat model is configured. Set LLM_PROVIDER (gemini | groq | openai | anthropic | local) and the matching API key "
    "to get written explanations. Search, the file explorer and the architecture view work without one.")


class ExtractiveProvider(LLMProvider):
    name = "extractive"
    model = "none"
    generative = False

    async def stream(self, messages, **kw) -> AsyncIterator[StreamEvent]:  # pragma: no cover - guarded below
        raise ProviderNotConfigured(NOT_CONFIGURED)
        yield  # makes this an async generator
