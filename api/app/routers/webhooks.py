"""GitHub webhook handler with replay-safe idempotent processing."""

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import async_session
from app.models.db_models import Repository, WebhookEvent
from repomind_common.config import get_settings
from repomind_common.queue import JobQueue, JobType

router = APIRouter()
settings = get_settings()


def verify_signature(payload: bytes, signature: str | None) -> bool:
    if not signature:
        return settings.github_webhook_secret == "dev-webhook-secret-change-me"
    expected = "sha256=" + hmac.new(
        settings.github_webhook_secret.encode(),
        payload,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


async def upsert_repository(payload: dict) -> Repository:
    repo_data = payload.get("repository", {})
    full_name = repo_data.get("full_name", "unknown/unknown")
    owner, name = full_name.split("/", 1) if "/" in full_name else ("unknown", full_name)

    async with async_session() as session:
        result = await session.execute(
            select(Repository).where(Repository.full_name == full_name)
        )
        repo = result.scalar_one_or_none()
        if not repo:
            repo = Repository(
                id=uuid.uuid4(),
                github_id=repo_data.get("id"),
                owner=owner,
                name=name,
                full_name=full_name,
                default_branch=repo_data.get("default_branch", "main"),
                clone_url=repo_data.get("clone_url"),
            )
            session.add(repo)
        else:
            repo.default_branch = repo_data.get("default_branch", repo.default_branch)
            repo.clone_url = repo_data.get("clone_url", repo.clone_url)
        await session.commit()
        await session.refresh(repo)
        return repo


@router.post("/github")
async def github_webhook(
    request: Request,
    x_github_event: str = Header(None, alias="X-GitHub-Event"),
    x_github_delivery: str = Header(None, alias="X-GitHub-Delivery"),
    x_hub_signature_256: str = Header(None, alias="X-Hub-Signature-256"),
):
    body = await request.body()

    if not verify_signature(body, x_hub_signature_256):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    payload = json.loads(body)
    delivery_id = x_github_delivery or str(uuid.uuid4())
    event_type = x_github_event or "unknown"
    action = payload.get("action")

    async with async_session() as session:
        existing = await session.execute(
            select(WebhookEvent).where(WebhookEvent.delivery_id == delivery_id)
        )
        if existing.scalar_one_or_none():
            return {"status": "duplicate", "delivery_id": delivery_id}

        repo = None
        if "repository" in payload:
            repo = await upsert_repository(payload)

        event = WebhookEvent(
            id=uuid.uuid4(),
            delivery_id=delivery_id,
            event_type=event_type,
            action=action,
            repository_id=repo.id if repo else None,
            payload=payload,
        )
        session.add(event)
        await session.commit()
        event_id = str(event.id)
        repo_id = str(repo.id) if repo else None

    queue = JobQueue()
    jobs_enqueued = []

    if event_type == "push" and repo_id:
        ref = payload.get("ref", "")
        branch = ref.replace("refs/heads/", "")
        job_id = await queue.enqueue(
            JobType.INDEX_REPO,
            {
                "repository_id": repo_id,
                "full_name": repo.full_name if repo else "",
                "branch": branch,
                "commits": [c.get("id") for c in payload.get("commits", [])],
                "event_id": event_id,
            },
            idempotency_key=f"push:{repo_id}:{payload.get('after', delivery_id)}",
        )
        jobs_enqueued.append({"type": "index_repo", "job_id": job_id})

    elif event_type == "pull_request" and repo_id and action in ("opened", "synchronize", "reopened"):
        pr = payload.get("pull_request", {})
        job_id = await queue.enqueue(
            JobType.REVIEW_PR,
            {
                "repository_id": repo_id,
                "full_name": repo.full_name if repo else "",
                "pr_number": pr.get("number"),
                "pr_title": pr.get("title"),
                "pr_url": pr.get("html_url"),
                "head_sha": pr.get("head", {}).get("sha"),
                "base_sha": pr.get("base", {}).get("sha"),
                "event_id": event_id,
            },
            idempotency_key=f"pr:{repo_id}:{pr.get('number')}:{pr.get('head', {}).get('sha')}",
        )
        jobs_enqueued.append({"type": "review_pr", "job_id": job_id})

    elif event_type in ("release", "push") and repo_id:
        job_id = await queue.enqueue(
            JobType.GENERATE_DOCS,
            {
                "repository_id": repo_id,
                "full_name": repo.full_name if repo else "",
                "doc_types": ["changelog", "adr"],
                "event_id": event_id,
            },
            idempotency_key=f"docs:{event_id}",
        )
        jobs_enqueued.append({"type": "generate_docs", "job_id": job_id})

    async with async_session() as session:
        result = await session.execute(
            select(WebhookEvent).where(WebhookEvent.delivery_id == delivery_id)
        )
        event = result.scalar_one()
        event.processed = True
        event.processed_at = datetime.now(timezone.utc)
        await session.commit()

    await queue.close()

    return {
        "status": "accepted",
        "delivery_id": delivery_id,
        "event_type": event_type,
        "jobs": jobs_enqueued,
    }


@router.post("/github/demo")
async def demo_webhook(request: Request):
    """Simulate a webhook for local testing. Disabled unless ENABLE_DEMO_WEBHOOK=true: it skips signature checks."""
    from fastapi import HTTPException
    from repomind_common.config import get_settings
    if not get_settings().enable_demo_webhook:
        raise HTTPException(status_code=404, detail="Not found")
    payload = await request.json()
    event_type = payload.get("event_type", "push")

    from starlette.datastructures import Headers
    from starlette.requests import Request as StarletteRequest

    scope = {"type": "http", "method": "POST", "headers": [], "path": "/webhooks/github/demo"}
    fake_request = StarletteRequest(scope)
    fake_request._body = json.dumps(payload).encode()

    class FakeRequest:
        async def body(self):
            return json.dumps(payload).encode()

    return await github_webhook(
        FakeRequest(),
        x_github_event=event_type,
        x_github_delivery=str(uuid.uuid4()),
        x_hub_signature_256=None,
    )
