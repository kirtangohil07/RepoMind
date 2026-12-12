"""Documentation generation worker task."""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from repomind_common.ai_gateway import get_model_gateway
from repomind_common.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

TITLES = {
    "changelog": "Changelog — {}",
    "adr": "ADR: Architecture Decision — {}",
    "onboarding": "Onboarding Guide — {}",
}


async def generate_docs(payload: dict) -> dict:
    """Draft documents for one webhook event. Safe to run twice: a (event, type) pair is written only once."""
    repo_id = uuid.UUID(payload["repository_id"])
    event_id = uuid.UUID(payload["event_id"]) if payload.get("event_id") else None
    full_name = payload.get("full_name", "unknown")

    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        return await write_docs(sessions, get_model_gateway(), repo_id, event_id, full_name,
                                payload.get("doc_types", ["changelog", "adr"]))
    finally:
        await engine.dispose()


async def write_docs(sessions, gateway, repo_id: uuid.UUID, event_id: uuid.UUID | None, full_name: str,
                     doc_types: list[str]) -> dict:
    async with sessions() as session:
        rows = await session.execute(
            text("SELECT name, kind FROM symbols WHERE repository_id = :id LIMIT 30"), {"id": str(repo_id)})
        symbols = [dict(r._mapping) for r in rows]

    generated = []
    for doc_type in doc_types:
        if event_id:
            async with sessions() as session:
                done = (await session.execute(
                    text("SELECT 1 FROM generated_docs WHERE trigger_event_id = :event AND doc_type = :type"),
                    {"event": str(event_id), "type": doc_type})).first()
            if done:
                continue

        content = await gateway.complete(
            f"Generate a {doc_type} document for repository {full_name}.\nSymbols: {symbols[:15]}",
            system="You are a technical writer generating engineering documentation.")

        doc_id = uuid.uuid4()
        async with sessions() as session:
            await session.execute(
                text("""
                    INSERT INTO generated_docs (id, repository_id, doc_type, title, content, status, trigger_event_id)
                    VALUES (:id, :repo_id, :type, :title, :content, 'draft', :event)
                """),
                {"id": str(doc_id), "repo_id": str(repo_id), "type": doc_type,
                 "title": TITLES.get(doc_type, doc_type + " — {}").format(full_name), "content": content,
                 "event": str(event_id) if event_id else None})
            await session.commit()
        generated.append({"doc_type": doc_type, "id": str(doc_id)})

    logger.info("Generated %d docs for %s", len(generated), full_name)
    return {"generated": generated}
