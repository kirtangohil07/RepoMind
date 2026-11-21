"""Typed errors. Each carries a stable code, an HTTP status and a user-facing message."""

from __future__ import annotations


class RepoMindError(Exception):
    code = "internal_error"
    http_status = 500
    default_message = "Something went wrong."

    def __init__(self, message: str | None = None, *, details: dict | None = None):
        self.message = message or self.default_message
        self.details = details or {}
        super().__init__(self.message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


class InvalidGitHubUrl(RepoMindError):
    code = "invalid_github_url"
    http_status = 400
    default_message = "That doesn't look like a GitHub repository URL. Use https://github.com/owner/repository."


class RepositoryNotFound(RepoMindError):
    code = "repository_not_found"
    http_status = 404
    default_message = "Repository not found. Check the URL and make sure the repository is public."


class RepositoryAccessDenied(RepoMindError):
    code = "repository_inaccessible"
    http_status = 403
    default_message = "This repository cannot be accessed. It may be private or blocked."


class RepositoryEmpty(RepoMindError):
    code = "repository_empty"
    http_status = 422
    default_message = "This repository is empty."


class RepositoryTooLarge(RepoMindError):
    code = "repository_too_large"
    http_status = 413
    default_message = "This repository exceeds the configured size limit."


class UnsupportedRepository(RepoMindError):
    code = "unsupported_repository"
    http_status = 422
    default_message = "This repository has no supported source files to index."


class GitHubRateLimited(RepoMindError):
    code = "github_rate_limited"
    http_status = 429
    default_message = "GitHub rate limit reached. Try again later or configure GITHUB_TOKEN."


class NetworkError(RepoMindError):
    code = "network_error"
    http_status = 502
    default_message = "A network request failed. Please try again."


class UnsafeArchive(RepoMindError):
    code = "unsafe_archive"
    http_status = 422
    default_message = "The repository archive contains unsafe paths and was rejected."


class IndexingFailed(RepoMindError):
    code = "indexing_failed"
    http_status = 500
    default_message = "Indexing failed."


class IndexingCancelled(RepoMindError):
    code = "indexing_cancelled"
    http_status = 409
    default_message = "Indexing was cancelled."


class EmbeddingError(RepoMindError):
    code = "embedding_error"
    http_status = 502
    default_message = "Generating embeddings failed."


class LLMError(RepoMindError):
    code = "llm_error"
    http_status = 502
    default_message = "The AI provider returned an error."


class ProviderNotConfigured(RepoMindError):
    code = "provider_not_configured"
    http_status = 503
    default_message = "The selected AI provider is not configured (missing API key)."


class NotFound(RepoMindError):
    code = "not_found"
    http_status = 404
    default_message = "Not found."


class ConversationNotFound(NotFound):
    code = "conversation_not_found"
    default_message = "Conversation not found."


class FileNotFound(NotFound):
    code = "file_not_found"
    default_message = "That file is not part of the indexed repository."


class RepositoryNotReady(RepoMindError):
    code = "repository_not_ready"
    http_status = 409
    default_message = "This repository hasn't finished indexing yet."


class Conflict(RepoMindError):
    code = "conflict"
    http_status = 409
    default_message = "That action conflicts with the current state."


class ValidationFailed(RepoMindError):
    code = "validation_failed"
    http_status = 422
    default_message = "The request is not valid."


class RateLimited(RepoMindError):
    code = "rate_limited"
    http_status = 429
    default_message = "Too many requests. Please slow down and try again shortly."


class QueueUnavailable(RepoMindError):
    code = "queue_unavailable"
    http_status = 503
    default_message = "The background job queue is unavailable. Please try again in a moment."
