"""Google sign-in and signed session cookies.

The browser gets a Google ID token from Google Identity Services and posts it to /api/auth/google. We verify it
with Google, then issue our own short session token (HMAC-SHA256, stdlib only) in an httpOnly cookie.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from repomind_common.config import Settings, get_settings
from repomind_common.errors import RepoMindError

COOKIE_NAME = "repomind_session"
GOOGLE_ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


class Unauthorized(RepoMindError):
    code = "unauthorized"
    http_status = 401
    default_message = "Please sign in to continue."


class Forbidden(RepoMindError):
    code = "forbidden"
    http_status = 403
    default_message = "This Google account is not allowed to use this RepoMind instance."


def cookie_value(header: str, name: str) -> str | None:
    """Find one cookie in a Cookie header.

    Deliberately not http.cookies.SimpleCookie: it stops parsing at the first cookie it considers invalid, and
    Google's sign-in script sets g_state={"i_l":0} on localhost, which made our session cookie invisible.
    """
    for part in header.split(";"):
        key, sep, val = part.strip().partition("=")
        if sep and key == name:
            return val.strip().strip('"')
    return None


def auth_enabled(s: Settings | None = None) -> bool:
    return bool((s or get_settings()).google_client_id)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _secret(s: Settings) -> bytes:
    if len(s.session_secret) < 32:
        raise RepoMindError("SESSION_SECRET must be set (at least 32 characters) when Google sign-in is enabled.")
    return s.session_secret.encode()


def sign_session(user: dict, s: Settings | None = None, *, now: float | None = None) -> str:
    s = s or get_settings()
    payload = {"uid": str(user["id"]), "email": user["email"], "name": user.get("name"), "picture": user.get("picture"),
               "exp": int((now or time.time()) + s.session_days * 86400)}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret(s), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_session(token: str | None, s: Settings | None = None, *, now: float | None = None) -> dict | None:
    """The session payload, or None if the token is missing, tampered with, or expired."""
    s = s or get_settings()
    if not token or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    try:
        expected = _b64(hmac.new(_secret(s), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_unb64(body))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("exp", 0) < (now or time.time()):
        return None
    if s.allowed_emails and str(payload.get("email", "")).lower() not in s.allowed_emails:
        return None
    return payload


def check_google_claims(claims: dict, s: Settings | None = None, *, now: float | None = None) -> dict:
    """Validate tokeninfo claims. Returns {sub, email, name, picture}."""
    s = s or get_settings()
    if claims.get("aud") != s.google_client_id:
        raise Unauthorized("This sign-in token was issued for a different app.")
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise Unauthorized("This sign-in token was not issued by Google.")
    if int(claims.get("exp", 0)) < (now or time.time()):
        raise Unauthorized("The Google sign-in expired. Please try again.")
    if str(claims.get("email_verified")).lower() != "true" or not claims.get("email"):
        raise Unauthorized("Your Google account email is not verified.")
    email = str(claims["email"]).lower()
    if s.allowed_emails and email not in s.allowed_emails:
        raise Forbidden()
    return {"sub": str(claims["sub"]), "email": email, "name": claims.get("name"), "picture": claims.get("picture")}


async def verify_google_token(credential: str, s: Settings | None = None) -> dict:
    """Ask Google to verify the ID token (checks the signature), then check our own claims."""
    import httpx
    s = s or get_settings()
    if not credential or len(credential) > 4096:
        raise Unauthorized("Missing Google credential.")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(TOKENINFO_URL, params={"id_token": credential})
    except Exception as exc:
        raise RepoMindError("Could not reach Google to verify the sign-in. Try again.") from exc
    if resp.status_code != 200:
        raise Unauthorized("Google did not accept this sign-in. Please try again.")
    return check_google_claims(resp.json(), s)
