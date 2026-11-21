"""Pure ASGI middleware (safe for streaming chat responses).

Both are registered *inside* CORSMiddleware so their responses carry CORS headers. Without that the browser
reports any 401 or crash as "Cannot reach the server" instead of showing the real error.
"""

from __future__ import annotations

import json
import logging

from repomind_common.auth import COOKIE_NAME, auth_enabled, cookie_value, read_session

logger = logging.getLogger(__name__)

# Reachable without signing in: sign-in endpoints, public config, health checks, GitHub webhooks, API docs.
PUBLIC_PREFIXES = ("/api/auth/", "/api/config")


async def _send_json(send, status: int, body: dict) -> None:
    data = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
    await send({"type": "http.response.body", "body": data})


def session_from_scope(scope) -> dict | None:
    for name, value in scope.get("headers") or []:
        if name == b"cookie":
            token = cookie_value(value.decode("latin-1"), COOKIE_NAME)
            if token:
                return read_session(token)
    return None


class AuthGate:
    """When Google sign-in is enabled, every /api/* request needs a valid session cookie."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") != "OPTIONS" and auth_enabled():
            path = scope.get("path", "")
            if path.startswith("/api/") and not path.startswith(PUBLIC_PREFIXES):
                user = session_from_scope(scope)
                if not user:
                    await _send_json(send, 401, {"error": {"code": "unauthorized", "message": "Please sign in to continue.",
                                                           "details": {}}, "detail": "Please sign in to continue."})
                    return
                scope.setdefault("state", {})["user"] = user
        await self.app(scope, receive, send)


class ErrorGuard:
    """Turns an unhandled exception into a JSON 500 (if nothing was sent yet)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception:
            logger.exception("Unhandled error on %s %s", scope.get("method"), scope.get("path"))
            if started:
                raise
            await _send_json(send, 500, {"error": {"code": "internal_error", "message": "Something went wrong on our side. Please try again.",
                                                   "details": {}}, "detail": "Internal server error"})
