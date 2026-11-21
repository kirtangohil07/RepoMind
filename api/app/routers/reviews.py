"""Code reviews of real commits and pull requests of indexed repositories."""

import uuid

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from app.database import async_session
from app.models.db_models import PullRequestReview, Repository
from repomind_common.errors import NotFound, ValidationFailed
from repomind_common.services.change_review import list_changes, review_change

router = APIRouter()


class ReviewRequest(BaseModel):
    repository_id: str
    kind: str = Field(pattern="^(commit|pr)$")
    ref: str = Field(min_length=1, max_length=64)


def _uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except (ValueError, TypeError):
        raise ValidationFailed(f"Invalid {what} id.") from None


async def _repo(repo_id: str) -> Repository:
    async with async_session() as session:
        repo = (await session.execute(select(Repository).where(Repository.id == _uuid(repo_id, "repository")))).scalar_one_or_none()
    if not repo:
        raise NotFound("Repository not found.")
    return repo


def _summary(r: PullRequestReview) -> dict:
    signals = r.deterministic_signals or {}
    return {
        "id": str(r.id), "repository_id": str(r.repository_id),
        "kind": signals.get("kind") or ("commit" if r.pr_number == 0 else "pr"),
        "pr_number": r.pr_number, "pr_title": r.pr_title, "pr_url": r.pr_url, "head_sha": r.head_sha,
        "status": r.status, "summary": r.summary, "risk": signals.get("risk"),
        "findings_count": len(r.findings or []), "security_count": len(r.security_findings or []),
        "files_count": len(signals.get("files") or []), "model_used": r.model_used,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "updated_at": r.updated_at.isoformat() if r.updated_at else None,
    }


@router.get("")
async def list_reviews(repo_id: str | None = None, limit: int = 50):
    async with async_session() as session:
        q = select(PullRequestReview).order_by(PullRequestReview.updated_at.desc()).limit(min(max(limit, 1), 200))
        if repo_id:
            q = q.where(PullRequestReview.repository_id == _uuid(repo_id, "repository"))
        rows = (await session.execute(q)).scalars().all()
    return [_summary(r) for r in rows]


@router.get("/changes")
async def changes(repo_id: str):
    """Recent commits and pull requests of the repository, straight from GitHub."""
    repo = await _repo(repo_id)
    return await list_changes(repo.full_name)


@router.post("")
async def create_review(body: ReviewRequest):
    """Review one commit or pull request now (takes a few seconds) and return the stored review."""
    repo = await _repo(body.repository_id)
    created = await review_change(async_session, {"id": repo.id, "full_name": repo.full_name}, body.kind, body.ref.strip())
    return await get_review(created["id"])


@router.get("/{review_id}")
async def get_review(review_id: str):
    async with async_session() as session:
        r = (await session.execute(select(PullRequestReview).where(PullRequestReview.id == _uuid(review_id, "review")))).scalar_one_or_none()
    if not r:
        raise NotFound("Review not found.")
    return {**_summary(r), "findings": r.findings or [], "security_findings": r.security_findings or [],
            "test_gaps": r.test_gaps or [], "breaking_changes": r.breaking_changes or [],
            "signals": r.deterministic_signals or {}, "latency_ms": r.latency_ms}


@router.delete("/{review_id}")
async def delete_review(review_id: str):
    async with async_session() as session:
        res = await session.execute(delete(PullRequestReview).where(PullRequestReview.id == _uuid(review_id, "review")))
        await session.commit()
    if not res.rowcount:
        raise NotFound("Review not found.")
    return {"ok": True}
