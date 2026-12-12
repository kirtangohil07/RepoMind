"""GitHub webhook endpoints. The rules live in repomind_common.services.webhooks; this file does HTTP and SQL."""

import json
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Header, HTTPException, Request
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.database import async_session
from app.models.db_models import Repository, WebhookEvent
from repomind_common.config import get_settings
from repomind_common.services.webhooks import process_delivery, verify_signature

router = APIRouter()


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


class PgWebhookStore:
    async def get_event(self, delivery_id: str) -> dict | None:
        async with async_session() as session:
            row = (await session.execute(
                select(WebhookEvent, Repository)
                .outerjoin(Repository, Repository.id == WebhookEvent.repository_id)
                .where(WebhookEvent.delivery_id == delivery_id))).first()
        if not row:
            return None
        event, repo = row
        return self._view(event, repo)

    async def create_event(self, delivery_id: str, event_type: str, payload: dict) -> dict:
        repo = await upsert_repository(payload) if "repository" in payload else None
        event = WebhookEvent(id=uuid.uuid4(), delivery_id=delivery_id, event_type=event_type,
                             action=payload.get("action"), repository_id=repo.id if repo else None,
                             payload=payload, processed=False)
        try:
            async with async_session() as session:
                session.add(event)
                await session.commit()
        except IntegrityError:  # the same delivery arrived twice at the same moment
            existing = await self.get_event(delivery_id)
            if existing:
                return existing
            raise
        return self._view(event, repo)

    async def mark_processed(self, delivery_id: str) -> None:
        async with async_session() as session:
            await session.execute(update(WebhookEvent).where(WebhookEvent.delivery_id == delivery_id)
                                  .values(processed=True, processed_at=datetime.now(timezone.utc)))
            await session.commit()

    @staticmethod
    def _view(event: WebhookEvent, repo: Repository | None) -> dict:
        return {"id": str(event.id), "processed": bool(event.processed),
                "repository_id": str(repo.id) if repo else None,
                "full_name": repo.full_name if repo else "",
                "default_branch": repo.default_branch if repo else ""}


@router.post("/github")
async def github_webhook(
    request: Request,
    x_github_event: str = Header(None, alias="X-GitHub-Event"),
    x_github_delivery: str = Header(None, alias="X-GitHub-Delivery"),
    x_hub_signature_256: str = Header(None, alias="X-Hub-Signature-256"),
):
    body = await request.body()
    if not verify_signature(body, x_hub_signature_256, get_settings().github_webhook_secret):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Body is not valid JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")

    return await process_delivery(PgWebhookStore(), request.app.state.queue, event_type=x_github_event or "unknown",
                                  delivery_id=x_github_delivery or str(uuid.uuid4()), payload=payload)


@router.post("/github/demo")
async def demo_webhook(request: Request):
    """Simulate a webhook for local testing. Disabled unless ENABLE_DEMO_WEBHOOK=true: it skips signature checks."""
    if not get_settings().enable_demo_webhook:
        raise HTTPException(status_code=404, detail="Not found")
    payload = await request.json()
    return await process_delivery(PgWebhookStore(), request.app.state.queue,
                                  event_type=payload.get("event_type", "push"),
                                  delivery_id=str(uuid.uuid4()), payload=payload)
