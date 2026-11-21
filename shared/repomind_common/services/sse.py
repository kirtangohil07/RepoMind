"""Server-Sent Events formatting with heartbeats (keeps proxies from closing idle streams)."""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator


def format_event(event: str, data: object) -> str:
    payload = json.dumps(data, default=str, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


async def sse_stream(events: AsyncIterator[dict], *, heartbeat: float = 15.0) -> AsyncIterator[str]:
    """Wrap an event generator. Emits ``: ping`` comments while waiting; always closes the source."""
    it = events.__aiter__()
    task: asyncio.Future | None = None
    try:
        while True:
            if task is None:
                task = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({task}, timeout=heartbeat)
            if not done:
                yield ": ping\n\n"
                continue
            try:
                ev = task.result()
            except StopAsyncIteration:
                return
            finally:
                task = None
            yield format_event(ev["event"], ev["data"])
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        aclose = getattr(it, "aclose", None)
        if aclose:
            await aclose()
