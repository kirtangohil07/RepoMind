"""Build providers from configuration. Swapping vendors is an environment-variable change."""

from __future__ import annotations

from repomind_common.ai.anthropic_provider import AnthropicChat
from repomind_common.ai.base import EmbeddingProvider, LLMProvider
from repomind_common.ai.extractive import ExtractiveProvider
from repomind_common.ai.fallback import FallbackChat
from repomind_common.ai.hashing import HashingEmbedder
from repomind_common.ai.openai_provider import OpenAIChat, OpenAIEmbeddings
from repomind_common.config import Settings, get_settings
from repomind_common.errors import ProviderNotConfigured

LLM_PROVIDERS = ("gemini", "groq", "openai", "anthropic", "local", "extractive")
EMBEDDING_PROVIDERS = ("openai", "local", "hash")


FALLBACK_TIMEOUT_S = 45  # a busy model gets this long before the next fallback model takes over


def _fast_fail_client():
    import httpx
    return httpx.AsyncClient(timeout=httpx.Timeout(FALLBACK_TIMEOUT_S, connect=10))


def _with_fallbacks(build, chosen: str, fallbacks: list[str], kw: dict) -> LLMProvider:
    """``build(model, **kw)`` makes one OpenAI-compatible chat provider. Adds fallback models if configured."""
    models = list(dict.fromkeys([chosen, *fallbacks]))  # de-duplicated, order kept
    if len(models) == 1:
        return build(chosen, **kw)
    chain = []
    for i, m in enumerate(models):
        last = i == len(models) - 1
        extra = dict(kw)
        if not last:  # fail fast: the next model is the retry
            extra.setdefault("max_retries", 0)
            extra.setdefault("client_factory", _fast_fail_client)
        chain.append(build(m, **extra))
    return FallbackChat(chain)


def get_llm_provider(settings: Settings | None = None, *, model: str | None = None, **kw) -> LLMProvider:
    s = settings or get_settings()
    name = (s.llm_provider or "").strip().lower()
    chosen = model or s.llm_model
    fallbacks = [] if model else s.llm_fallback_models  # an explicit model (e.g. REVIEW_MODEL) is used as-is
    if name == "openai":
        return _with_fallbacks(lambda m, **k: OpenAIChat(api_key=s.openai_api_key, model=m,
                                                         base_url=s.openai_base_url, **k), chosen, fallbacks, kw)
    if name == "anthropic":
        return AnthropicChat(api_key=s.anthropic_api_key, model=chosen, **kw)
    if name == "groq":
        # Groq's free tier, via its OpenAI-compatible endpoint. gpt-oss models reason before answering;
        # "low" effort keeps reasoning tokens inside the free tokens-per-minute budget.
        def groq(m, **k):
            extra = {"reasoning_effort": "low"} if m.startswith("openai/gpt-oss") else {}
            return OpenAIChat(api_key=s.groq_api_key, model=m, base_url=s.groq_base_url, name="groq",
                              key_label="Groq", key_env="GROQ_API_KEY", extra_body=extra, **k)
        return _with_fallbacks(groq, chosen, fallbacks, kw)
    if name == "gemini":
        # Google Gemini via its OpenAI-compatible endpoint. Gemini 3+ always thinks; "low" keeps answers fast
        # and leaves most of LLM_MAX_TOKENS for the answer itself.
        return _with_fallbacks(
            lambda m, **k: OpenAIChat(api_key=s.gemini_api_key, model=m, base_url=s.gemini_base_url, name="gemini",
                                      key_label="Gemini", key_env="GEMINI_API_KEY",
                                      extra_body={"reasoning_effort": "low"}, **k),
            chosen, fallbacks, kw)
    if name == "local":
        return OpenAIChat(api_key="", model=chosen, base_url=s.local_base_url, name="local", requires_key=False, **kw)
    if name in ("", "mock", "extractive", "none"):
        return ExtractiveProvider()
    raise ProviderNotConfigured(f"Unknown LLM_PROVIDER '{name}'. Use one of: {', '.join(LLM_PROVIDERS)}.")


def get_embedding_provider(settings: Settings | None = None, **kw) -> EmbeddingProvider:
    s = settings or get_settings()
    name = (s.embedding_provider or "").strip().lower()
    if name == "openai":
        return OpenAIEmbeddings(api_key=s.openai_api_key, model=s.embedding_model, dim=s.embedding_dim,
                                base_url=s.openai_base_url, **kw)
    if name == "local":
        return OpenAIEmbeddings(api_key="", model=s.embedding_model, dim=s.embedding_dim, base_url=s.local_base_url,
                                name="local", requires_key=False, max_batch_size=32, **kw)
    if name in ("", "mock", "hash"):
        return HashingEmbedder(s.embedding_dim)
    if name in ("anthropic", "claude"):
        raise ProviderNotConfigured(
            "Anthropic does not offer an embeddings API. Set EMBEDDING_PROVIDER to openai, local or hash "
            "(LLM_PROVIDER=anthropic still works for chat).")
    raise ProviderNotConfigured(f"Unknown EMBEDDING_PROVIDER '{name}'. Use one of: {', '.join(EMBEDDING_PROVIDERS)}.")
