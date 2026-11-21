import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.database import async_session
from app.models.db_models import GeneratedDoc

router = APIRouter()


class ApproveDocRequest(BaseModel):
    approved_by: str


@router.get("/{repo_id}")
async def list_docs(repo_id: str, doc_type: str | None = None):
    async with async_session() as session:
        q = select(GeneratedDoc).where(
            GeneratedDoc.repository_id == uuid.UUID(repo_id)
        ).order_by(GeneratedDoc.created_at.desc())
        if doc_type:
            q = q.where(GeneratedDoc.doc_type == doc_type)
        result = await session.execute(q)
        docs = result.scalars().all()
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
async def get_doc(doc_id: str):
    async with async_session() as session:
        result = await session.execute(
            select(GeneratedDoc).where(GeneratedDoc.id == uuid.UUID(doc_id))
        )
        doc = result.scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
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
async def approve_doc(doc_id: str, body: ApproveDocRequest):
    from datetime import datetime, timezone

    async with async_session() as session:
        result = await session.execute(
            select(GeneratedDoc).where(GeneratedDoc.id == uuid.UUID(doc_id))
        )
        doc = result.scalar_one_or_none()
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        doc.status = "approved"
        doc.approved_by = body.approved_by
        doc.approved_at = datetime.now(timezone.utc)
        await session.commit()
        return {"status": "approved", "id": doc_id}
