"""Documentation generation worker task."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repomind_common.ai_gateway import get_model_gateway
from repomind_common.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()


async def get_session() -> AsyncSession:
    engine = create_async_engine(settings.database_url, echo=False)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return factory()


async def generate_docs(payload: dict) -> dict:
    repo_id = uuid.UUID(payload["repository_id"])
    full_name = payload.get("full_name", "unknown")
    doc_types = payload.get("doc_types", ["changelog", "adr"])

    gateway = get_model_gateway()
    generated = []

    async with await get_session() as session:
        sym_result = await session.execute(
            text("SELECT name, kind FROM symbols WHERE repository_id = :id LIMIT 30"),
            {"id": str(repo_id)},
        )
        symbols = [dict(r._mapping) for r in sym_result]

    for doc_type in doc_types:
        prompt = f"Generate a {doc_type} document for repository {full_name}.\nSymbols: {symbols[:15]}"
        content = await gateway.complete(prompt, system="You are a technical writer generating engineering documentation.")

        title_map = {
            "changelog": f"Changelog — {full_name}",
            "adr": f"ADR: Architecture Decision — {full_name}",
            "onboarding": f"Onboarding Guide — {full_name}",
        }

        async with await get_session() as session:
            doc_id = uuid.uuid4()
            await session.execute(
                text("""
                    INSERT INTO generated_docs (id, repository_id, doc_type, title, content, status)
                    VALUES (:id, :repo_id, :type, :title, :content, 'draft')
                """),
                {
                    "id": str(doc_id),
                    "repo_id": str(repo_id),
                    "type": doc_type,
                    "title": title_map.get(doc_type, f"{doc_type} — {full_name}"),
                    "content": content,
                },
            )
            await session.commit()
            generated.append({"doc_type": doc_type, "id": str(doc_id)})

    logger.info("Generated %d docs for %s", len(generated), full_name)
    return {"generated": generated}
