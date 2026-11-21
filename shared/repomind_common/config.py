"""Central configuration. Every value comes from environment variables."""

from __future__ import annotations

import os
from functools import lru_cache


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default



def normalize_database_url(url: str) -> str:
    """Accept the URLs hosted Postgres providers hand out (``postgres://...?sslmode=require``)
    and turn them into what SQLAlchemy's asyncpg driver expects."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    url = (url or "").strip()
    if url.lower().startswith("psql "):  # pasted the psql command instead of the URL
        url = url[5:].strip()
    url = url.strip("'\"").strip()
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            url = "postgresql+asyncpg://" + url[len(prefix):]
            break
    parts = urlsplit(url)
    if not parts.query:
        return url
    params = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "sslmode":  # asyncpg calls it "ssl"
            params.append(("ssl", value))
        elif key in ("channel_binding", "options"):  # libpq-only options asyncpg rejects
            continue
        else:
            params.append((key, value))
    return urlunsplit(parts._replace(query=urlencode(params)))

def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _list(name: str) -> list[str]:
    return [p.strip() for p in os.getenv(name, "").split(",") if p.strip()]


class Settings:
    """Read lazily at construction so tests can override the environment."""

    def __init__(self) -> None:
        # --- Infrastructure ---
        self.database_url = normalize_database_url(os.getenv(
            "DATABASE_URL",
            "postgresql+asyncpg://repomind:repomind_secret@localhost:5432/repomind",
        ))
        self.redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.cache_dir = os.getenv("CACHE_DIR", "/app/cache")
        self.cors_origins = _list("CORS_ORIGINS") or ["http://localhost:3000"]
        self.enable_demo_webhook = _bool("ENABLE_DEMO_WEBHOOK", False)  # unsigned webhook simulator: dev only
        self.trust_proxy_headers = _bool("TRUST_PROXY_HEADERS", False)  # honour X-Forwarded-For for rate limits
        self.rate_limit_enabled = _bool("RATE_LIMIT_ENABLED", True)
        self.chat_timeout_s = _int("CHAT_TIMEOUT_S", 180)

        # --- GitHub ---
        # Public repos work without a token; a token only raises rate limits
        # and (later) unlocks private repositories.
        self.github_token = os.getenv("GITHUB_TOKEN", "")
        # Google sign-in. Leave GOOGLE_CLIENT_ID empty to run without sign-in (local development).
        self.google_client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
        self.session_secret = os.getenv("SESSION_SECRET", "")
        self.session_days = int(os.getenv("SESSION_DAYS", "14"))
        self.allowed_emails = [e.lower() for e in _list("ALLOWED_EMAILS")]  # empty = any verified Google account
        self.github_api_url = os.getenv("GITHUB_API_URL", "https://api.github.com")
        self.github_app_id = os.getenv("GITHUB_APP_ID", "")
        self.github_app_private_key = os.getenv("GITHUB_APP_PRIVATE_KEY", "")
        self.github_webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "dev-webhook-secret-change-me")

        # --- AI providers (chat and embeddings are configured independently) ---
        self.ai_provider = os.getenv("AI_PROVIDER", "mock")  # kept for backwards compatibility
        self.llm_provider = os.getenv("LLM_PROVIDER", self.ai_provider)
        self.embedding_provider = os.getenv("EMBEDDING_PROVIDER", self.ai_provider)
        self.openai_api_key = os.getenv("OPENAI_API_KEY", "")
        self.openai_base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
        self.anthropic_api_key = os.getenv("ANTHROPIC_API_KEY", "")
        self.groq_api_key = os.getenv("GROQ_API_KEY", "")
        self.groq_base_url = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
        self.gemini_api_key = os.getenv("GEMINI_API_KEY", "")
        self.gemini_base_url = os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai")
        self.local_base_url = os.getenv("LOCAL_LLM_BASE_URL", "http://localhost:11434/v1")
        self.embedding_dim = _int("EMBEDDING_DIM", 384)
        self.embedding_model = os.getenv("EMBEDDING_MODEL") or {
            "local": "nomic-embed-text"}.get(self.embedding_provider, "text-embedding-3-small")
        # Default chat model follows the provider unless LLM_MODEL is set explicitly.
        self.llm_model = os.getenv("LLM_MODEL") or os.getenv("REASONING_MODEL") or {
            "anthropic": "claude-opus-5-5", "gemini": "gemini-3.8-flash", "groq": "openai/gpt-oss-120b", "local": "qwen2.5-coder:3b"}.get(self.llm_provider, "gpt-4o-mini")
        # Tried in order when the main model is overloaded or rate limited (comma-separated; empty = none).
        default_fallbacks = {"gemini": "gemini-3.6-flash,gemini-3.5-flash-lite"}.get(self.llm_provider, "")
        self.llm_fallback_models = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", default_fallbacks).split(",")
                                    if m.strip()]
        self.reasoning_model = self.llm_model
        self.review_model = os.getenv("REVIEW_MODEL") or self.llm_model
        self.llm_max_tokens = _int("LLM_MAX_TOKENS", 1500)
        self.llm_temperature = float(os.getenv("LLM_TEMPERATURE", "0.2") or 0.2)

        # --- Retrieval ---
        self.retrieval_vector_k = _int("RETRIEVAL_VECTOR_K", 30)
        self.retrieval_keyword_k = _int("RETRIEVAL_KEYWORD_K", 30)
        self.retrieval_final_k = _int("RETRIEVAL_FINAL_K", 12)
        self.max_context_chars = _int("MAX_CONTEXT_CHARS", 24000)
        self.history_max_chars = _int("HISTORY_MAX_CHARS", 6000)
        self.embed_concurrency = _int("EMBED_CONCURRENCY", 2)

        # --- Indexing pipeline ---
        self.index_timeout_s = _int("INDEX_TIMEOUT_S", 3600)
        self.index_batch_files = _int("INDEX_BATCH_FILES", 40)
        self.index_file_concurrency = _int("INDEX_FILE_CONCURRENCY", 4)
        self.keep_workdir = _bool("KEEP_WORKDIR", False)
        self.embed_max_chars = _int("EMBED_MAX_CHARS", 8000)

        # --- Limits (fail gracefully when exceeded) ---
        self.indexer_concurrency = _int("INDEXER_CONCURRENCY", 2)
        self.reviewer_concurrency = _int("REVIEWER_CONCURRENCY", 1)
        self.max_repo_size_mb = _int("MAX_REPO_SIZE_MB", 200)
        self.max_extracted_mb = _int("MAX_EXTRACTED_MB", 600)
        self.max_file_size_kb = _int("MAX_FILE_SIZE_KB", 512)
        self.max_files = _int("MAX_FILES", 5000)
        self.max_chunks = _int("MAX_CHUNKS", 20000)
        self.embed_batch_size = _int("EMBED_BATCH_SIZE", 64)
        self.http_timeout_s = _int("HTTP_TIMEOUT_S", 60)
        self.http_max_retries = _int("HTTP_MAX_RETRIES", 3)

        # --- Filtering (extra ignore globs, comma separated) ---
        self.extra_ignore_patterns = _list("IGNORE_PATTERNS")
        self.redact_secrets = _bool("REDACT_SECRETS", True)

        # --- Observability ---
        self.log_level = os.getenv("LOG_LEVEL", "INFO")
        self.otel_enabled = _bool("OTEL_ENABLED", False)
        self.otel_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")


@lru_cache
def get_settings() -> Settings:
    return Settings()
