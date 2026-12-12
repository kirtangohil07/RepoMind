"""Google sign-in: /api/auth/session, /api/auth/google, /api/auth/logout."""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.database import async_session
from app.middleware import session_from_scope
from repomind_common.auth import COOKIE_NAME, Unauthorized, auth_enabled, sign_session, verify_google_token
from repomind_common.config import get_settings

router = APIRouter()


class GoogleLogin(BaseModel):
    credential: str = Field(min_length=10, max_length=4096)


def _public_user(s: dict | None) -> dict | None:
    if not s:
        return None
    return {"id": s.get("uid") or s.get("id"), "email": s["email"], "name": s.get("name"), "picture": s.get("picture")}


@router.get("/session")
async def session(request: Request):
    """Whether sign-in is required, the Google client id for the sign-in button, and the current user."""
    s = get_settings()
    enabled = auth_enabled(s)
    return {"enabled": enabled, "client_id": s.google_client_id or None,
            "user": _public_user(session_from_scope(request.scope)) if enabled else None}


@router.post("/google")
async def google_login(body: GoogleLogin, request: Request, response: Response):
    s = get_settings()
    if not auth_enabled(s):
        raise Unauthorized("Google sign-in is not enabled on this server (GOOGLE_CLIENT_ID is empty).")
    g = await verify_google_token(body.credential, s)
    async with async_session() as db:
        row = (await db.execute(text("""
            INSERT INTO users (google_sub, email, name, picture) VALUES (:sub, :email, :name, :picture)
            ON CONFLICT (google_sub) DO UPDATE SET email = EXCLUDED.email, name = EXCLUDED.name,
                picture = EXCLUDED.picture, last_login_at = NOW()
            RETURNING CAST(id AS text) AS id, email, name, picture"""), g)).mappings().one()
        await db.commit()
    user = dict(row)
    response.set_cookie(COOKIE_NAME, sign_session(user, s), max_age=s.session_days * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https", path="/")
    return {"user": _public_user({**user, "uid": user["id"]})}


@router.get("/me")
async def me(request: Request):
    """Account details and workspace activity for the account menu."""
    s = session_from_scope(request.scope) if auth_enabled() else None
    if auth_enabled() and not s:
        raise Unauthorized()
    async with async_session() as db:
        # :uid is NULL when sign-in is disabled, which counts the whole (single-user) workspace.
        counts = (await db.execute(text("""
            WITH mine AS (SELECT id FROM repositories r WHERE CAST(:uid AS uuid) IS NULL OR EXISTS (
                              SELECT 1 FROM repository_members m
                              WHERE m.repository_id = r.id AND m.user_id = CAST(:uid AS uuid))),
                 chats AS (SELECT id FROM conversations
                           WHERE CAST(:uid AS uuid) IS NULL OR user_id = CAST(:uid AS uuid))
            SELECT (SELECT count(*) FROM mine) AS repositories,
                   (SELECT count(*) FROM chats) AS conversations,
                   (SELECT count(*) FROM messages WHERE role = 'user'
                        AND conversation_id IN (SELECT id FROM chats)) AS questions,
                   (SELECT count(*) FROM pull_request_reviews
                        WHERE repository_id IN (SELECT id FROM mine)) AS reviews"""),
            {"uid": s.get("uid") if s else None})).mappings().one()
        account = None
        if s:
            account = (await db.execute(text(
                "SELECT created_at, last_login_at FROM users WHERE CAST(id AS text) = :id"), {"id": s.get("uid")})).mappings().first()
    return {"user": _public_user(s), "member_since": account["created_at"].isoformat() if account else None,
            "last_login": account["last_login_at"].isoformat() if account else None,
            "stats": {k: int(v) for k, v in counts.items()}}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}
