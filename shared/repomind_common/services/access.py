"""Who may see a repository. ``user_id`` is None when sign-in is disabled (single-user mode): no restrictions."""

from __future__ import annotations

from repomind_common.errors import Conflict, NotFound
from repomind_common.services.validation import parse_uuid


async def ensure_access(store, repo_id: str, user_id: str | None) -> str:
    """Return the normalised repository id, or raise NotFound.

    A repository the user has not added looks exactly like one that does not exist, so ids cannot be probed.
    """
    rid = parse_uuid(repo_id, "repository")
    if user_id is not None and not await store.is_member(rid, user_id):
        raise NotFound("Repository not found.")
    return rid


async def ensure_not_shared(store, repo_id: str, user_id: str | None, action: str) -> None:
    """Refuse changes that would alter what other members of a shared repository see."""
    if user_id is not None and await store.has_other_members(repo_id, user_id):
        raise Conflict(f"Other people also use this repository, so you cannot {action}.")
