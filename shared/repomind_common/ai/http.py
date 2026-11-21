"""Shared HTTP plumbing for providers: retries with backoff, error mapping, SSE parsing."""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import AsyncIterator

from repomind_common.ai.base import TransientHTTPError
from repomind_common.config import get_settings
from repomind_common.secrets_scan import redact_secrets

logger = logging.getLogger(__name__)

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


def transient_exceptions() -> tuple[type[BaseException], ...]:
    try:
        import httpx
        return (TransientHTTPError, asyncio.TimeoutError, httpx.TimeoutException, httpx.TransportError)
    except ImportError:  # httpx is a runtime dependency; keep the module importable without it
        return (TransientHTTPError, asyncio.TimeoutError)


def default_client_factory():
    import httpx
    return httpx.AsyncClient(timeout=httpx.Timeout(get_settings().http_timeout_s * 2, connect=15))


def retry_after_seconds(headers) -> float | None:
    try:
        raw = headers.get("retry-after") if headers else None
        return min(float(raw), 60.0) if raw is not None else None
    except (TypeError, ValueError):
        return None


def backoff_delay(attempt: int, retry_after: float | None = None) -> float:
    if retry_after is not None:
        return retry_after
    return min(20.0, 0.6 * (2 ** attempt)) + random.uniform(0, 0.25)


def error_message(status: int, body: bytes | str | dict | None, provider: str) -> str:
    """Human-readable, secret-free message for a failed provider call."""
    detail = ""
    try:
        data = body if isinstance(body, dict) else json.loads(body or b"{}")
        err = data.get("error", data)
        detail = err.get("message") if isinstance(err, dict) else str(err)
    except Exception:
        detail = (body.decode("utf-8", "ignore") if isinstance(body, bytes) else str(body or ""))[:200]
    detail = redact_secrets(detail or "")[0][:300]
    hints = {
        401: "authentication failed - check the API key",
        403: "access denied - check the API key and model permissions",
        404: "model or endpoint not found - check the model name and base URL",
        429: "rate limit or quota exceeded - retry later or check your plan",
    }
    base = hints.get(status, f"HTTP {status}")
    return f"{provider}: {base}" + (f" ({detail})" if detail else "")


async def sleep(seconds: float) -> None:  # indirection so tests can skip real waiting
    await asyncio.sleep(seconds)


async def post_json(client, url: str, *, json_body: dict, headers: dict, error_cls, provider: str,
                    retries: int | None = None) -> dict:
    """POST JSON, retrying transient failures. Raises ``error_cls`` with a clean message."""
    retries = get_settings().http_max_retries if retries is None else retries
    last = "unknown error"
    for attempt in range(retries + 1):
        try:
            resp = await client.post(url, json=json_body, headers=headers)
        except transient_exceptions() as exc:
            last = f"{provider}: network error ({type(exc).__name__})"
            if attempt < retries:
                await sleep(backoff_delay(attempt))
                continue
            raise error_cls(last) from exc
        if resp.status_code < 400:
            try:
                return resp.json()
            except ValueError as exc:
                raise error_cls(f"{provider}: invalid JSON in response") from exc
        last = error_message(resp.status_code, resp.content if hasattr(resp, "content") else resp.text, provider)
        if resp.status_code in RETRY_STATUS and attempt < retries:
            logger.warning("%s (attempt %d/%d), retrying", last, attempt + 1, retries + 1)
            await sleep(backoff_delay(attempt, retry_after_seconds(resp.headers)))
            continue
        raise error_cls(last, details={"status": resp.status_code})
    raise error_cls(last)


async def iter_sse(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str | None, str]]:
    """Parse Server-Sent Events into (event_name, data) pairs."""
    event: str | None = None
    data: list[str] = []
    async for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            if data:
                yield event, "\n".join(data)
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value
        elif field == "data":
            data.append(value)
    if data:
        yield event, "\n".join(data)


async def open_stream(client, url: str, *, json_body: dict, headers: dict, error_cls, provider: str, retries: int | None = None):
    """Async generator of SSE (event, data). Retries only before the first byte is received."""
    retries = get_settings().http_max_retries if retries is None else retries
    attempt = 0
    while True:
        started = False
        try:
            async with client.stream("POST", url, json=json_body, headers=headers) as resp:
                if resp.status_code >= 400:
                    body = await resp.aread()
                    msg = error_message(resp.status_code, body, provider)
                    if resp.status_code in RETRY_STATUS and attempt < retries:
                        logger.warning("%s (attempt %d/%d), retrying", msg, attempt + 1, retries + 1)
                        await sleep(backoff_delay(attempt, retry_after_seconds(resp.headers)))
                        attempt += 1
                        continue
                    raise error_cls(msg, details={"status": resp.status_code})
                async for item in iter_sse(resp.aiter_lines()):
                    started = True
                    yield item
                return
        except transient_exceptions() as exc:
            if started or attempt >= retries:
                raise error_cls(f"{provider}: connection lost ({type(exc).__name__})") from exc
            await sleep(backoff_delay(attempt))
            attempt += 1
