"""Read-only description of the server configuration for the UI (never includes secrets)."""

from __future__ import annotations

from repomind_common.chunker import ChunkConfig
from repomind_common.config import Settings
from repomind_common.ignore import IgnoreRules


def describe_config(s: Settings, llm, embedder) -> dict:
    def configured(p) -> bool:
        try:
            p.check_configured()
            return True
        except Exception:
            return False

    rules = IgnoreRules.from_settings()
    return {
        "llm": {"provider": getattr(llm, "name", ""), "model": getattr(llm, "model", ""),
                "generative": bool(getattr(llm, "generative", False)), "configured": configured(llm)},
        "embeddings": {"provider": getattr(embedder, "name", ""), "model": getattr(embedder, "model", ""),
                       "dim": getattr(embedder, "dim", s.embedding_dim), "configured": configured(embedder),
                       "semantic": getattr(embedder, "name", "") != "hash"},
        "limits": {"max_repo_size_mb": s.max_repo_size_mb, "max_file_size_kb": s.max_file_size_kb,
                   "max_files": s.max_files, "max_chunks": s.max_chunks, "embed_batch_size": s.embed_batch_size},
        "defaults": {"filters": rules.to_dict(), "chunking": ChunkConfig().to_dict()},
        "features": {"github_token": bool(s.github_token), "rate_limit": s.rate_limit_enabled},
    }
