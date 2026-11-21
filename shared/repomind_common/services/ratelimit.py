"""Fixed-window rate limiting (Redis, with in-process fallback). Fails open if Redis misbehaves."""

from __future__ import annotations

import logging
import time

from repomind_common.errors import RateLimited

logger = logging.getLogger(__name__)


def client_ip(headers: dict, peer: str | None, trust_proxy: bool) -> str:
    """Identify the caller. Forwarded headers are honoured only when explicitly trusted."""
    if trust_proxy:
        fwd = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For")
        if fwd:
            first = fwd.split(",")[0].strip()
            if first:
                return first[:64]
    return (peer or "unknown")[:64]


class RateLimiter:
    def __init__(self, redis_client=None, *, enabled: bool = True, clock=time.time, prefix: str = "repomind:rl"):
        self.redis, self.enabled, self.clock, self.prefix = redis_client, enabled, clock, prefix
        self._local: dict[str, tuple[int, float]] = {}  # key -> (count, window_end)
        self._warned = False

    async def hit(self, key: str, limit: int, window: int) -> tuple[bool, int, int]:
        """Count one request. Returns (allowed, remaining, retry_after_seconds)."""
        if not self.enabled or limit <= 0:
            return True, limit, 0
        now = self.clock()
        bucket = int(now // window)
        retry_after = int(window - (now % window)) or 1
        full_key = f"{self.prefix}:{key}:{bucket}"
        count: int | None = None
        if self.redis is not None:
            try:
                count = int(await self.redis.incr(full_key))
                if count == 1:
                    await self.redis.expire(full_key, window + 1)
            except Exception as exc:  # never take the API down because the limiter store is unavailable
                if not self._warned:
                    logger.warning("rate limiter store unavailable (%s); using local counters", type(exc).__name__)
                    self._warned = True
                count = None
        if count is None:
            if len(self._local) > 10_000:
                self._local = {k: v for k, v in self._local.items() if v[1] > now}
            c, end = self._local.get(full_key, (0, now + window))
            count = c + 1
            self._local[full_key] = (count, end)
        return count <= limit, max(0, limit - count), retry_after

    async def check(self, identity: str, name: str, limit: int, window: int) -> None:
        allowed, _, retry = await self.hit(f"{name}:{identity}", limit, window)
        if not allowed:
            raise RateLimited(f"Too many requests. Try again in {retry} seconds.", details={"retry_after": retry})
