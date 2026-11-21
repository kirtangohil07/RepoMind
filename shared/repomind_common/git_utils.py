"""Backwards-compatible helpers. URL validation now lives in ``repomind_common.github``.

Repositories are fetched as zip archives and extracted safely - ``git clone`` is no longer used
because it can execute repository-controlled hooks/config and is harder to size-limit.
"""

from __future__ import annotations

from repomind_common.errors import InvalidGitHubUrl
from repomind_common.github import ParsedGitHubUrl, parse_github_url

__all__ = ["ParsedGitHubUrl", "parse_github_url", "normalize_repo_input"]


def normalize_repo_input(
    *,
    owner: str | None = None,
    name: str | None = None,
    clone_url: str | None = None,
    url: str | None = None,
    default_branch: str = "main",
) -> tuple[str, str, str, str]:
    """Resolve (owner, name, clone_url, branch) from flexible input. Raises InvalidGitHubUrl."""
    if url or clone_url:
        parsed = parse_github_url(url or clone_url or "")
        return parsed.owner, parsed.name, parsed.clone_url, parsed.ref or default_branch
    if owner and name:
        parsed = parse_github_url(f"{owner}/{name}")
        return parsed.owner, parsed.name, parsed.clone_url, default_branch
    raise InvalidGitHubUrl("Provide a GitHub URL, or an owner and repository name.")
