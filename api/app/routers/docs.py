"""Generated documents (changelogs, ADRs). Visibility follows the repository they belong to."""

import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.database import async_session
from app.deps import current_user_id, require_repo_access, services
from app.models.db_models import GeneratedDoc
from repomind_common.errors import NotFound
from repomind_common.services.access import ensure_access
from repomind_common.services.validation import parse_uuid

router = APIRouter(dependencies=[Depends(require_repo_access)])


class ApproveDocRequest(BaseModel):
    approved_by: str = Field(default="", max_length=255)  # ignored when sign-in is enabled


async def _find(session, request: Request, doc_id: str) -> GeneratedDoc:
    did = uuid.UUID(parse_uuid(doc_id, "document"))
    doc = (await session.execute(select(GeneratedDoc).where(GeneratedDoc.id == did))).scalar_one_or_none()
    if not doc:
        raise NotFound("Document not found.")
    await ensure_access(services(request).store, str(doc.repository_id), current_user_id(request))
    return doc


@router.get("/{repo_id}")
async def list_docs(repo_id: str, doc_type: str | None = None):
    rid = uuid.UUID(parse_uuid(repo_id, "repository"))
    async with async_session() as session:
        q = select(GeneratedDoc).where(GeneratedDoc.repository_id == rid).order_by(GeneratedDoc.created_at.desc())
        if doc_type:
            q = q.where(GeneratedDoc.doc_type == doc_type)
        docs = (await session.execute(q)).scalars().all()
        return [
            {
                "id": str(d.id),
                "doc_type": d.doc_type,
                "title": d.title,
                "version": d.version,
                "status": d.status,
                "created_at": d.created_at.isoformat(),
            }
            for d in docs
        ]


@router.get("/detail/{doc_id}")
async def get_doc(doc_id: str, request: Request):
    async with async_session() as session:
        doc = await _find(session, request, doc_id)
        return {
            "id": str(doc.id),
            "repository_id": str(doc.repository_id),
            "doc_type": doc.doc_type,
            "title": doc.title,
            "content": doc.content,
            "version": doc.version,
            "status": doc.status,
            "approved_by": doc.approved_by,
            "approved_at": doc.approved_at.isoformat() if doc.approved_at else None,
            "created_at": doc.created_at.isoformat(),
        }


@router.post("/{doc_id}/approve")
async def approve_doc(doc_id: str, body: ApproveDocRequest, request: Request):
    user = getattr(request.state, "user", None)
    async with async_session() as session:
        doc = await _find(session, request, doc_id)
        doc.status = "approved"
        # The audit trail records who is signed in, not whatever name the client typed.
        doc.approved_by = user["email"] if user else body.approved_by or "local user"
        doc.approved_at = datetime.now(timezone.utc)
        await session.commit()
        return {"status": "approved", "id": doc_id}
