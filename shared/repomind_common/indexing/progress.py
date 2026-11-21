"""Weighted job progress with throttled persistence and cooperative cancellation."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from repomind_common.errors import IndexingCancelled
from repomind_common.indexing.models import STEPS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProgressTracker:
    def __init__(self, store, job_id: str, steps=STEPS, *, throttle: float = 0.5, cancel_poll: float = 1.0,
                 clock=time.monotonic, only: tuple[str, ...] | None = None):
        defs = [s for s in steps if only is None or s[0] in only]
        total = sum(w for _, _, w in defs) or 1
        self.store, self.job_id = store, job_id
        self.defs = {k: (label, w / total * 100) for k, label, w in defs}
        self.steps = [{"key": k, "label": label, "status": "pending", "detail": "", "started_at": None,
                       "finished_at": None} for k, label, _ in defs]
        self.throttle, self.cancel_poll, self.clock = throttle, cancel_poll, clock
        self._last_write = -1e9
        self._last_cancel_check = -1e9
        self.current: str | None = None
        self._fraction = 0.0

    def _step(self, key: str) -> dict:
        return next(s for s in self.steps if s["key"] == key)

    def percent(self) -> int:
        done = sum(self.defs[s["key"]][1] for s in self.steps if s["status"] in ("done", "skipped"))
        if self.current and self.current in self.defs:
            done += self.defs[self.current][1] * min(max(self._fraction, 0.0), 1.0)
        return min(100, int(done))

    async def _write(self, force: bool = False) -> None:
        now = self.clock()
        if not force and now - self._last_write < self.throttle:
            return
        self._last_write = now
        await self.store.update_job(self.job_id, progress=self.percent(), current_step=self.current, steps=self.steps)

    async def check_cancel(self, force: bool = False) -> bool:
        """Raise IndexingCancelled if the user asked to stop. Cheap: polls the DB at most once per second."""
        now = self.clock()
        if not force and now - self._last_cancel_check < self.cancel_poll:
            return False
        self._last_cancel_check = now
        if await self.store.is_cancel_requested(self.job_id):
            raise IndexingCancelled()
        return False

    async def begin(self, key: str, detail: str = "") -> None:
        await self.check_cancel(force=True)
        s = self._step(key)
        s.update(status="running", detail=detail, started_at=_now())
        self.current, self._fraction = key, 0.0
        await self._write(force=True)

    async def advance(self, key: str, fraction: float, detail: str | None = None) -> None:
        self._fraction = fraction
        if detail is not None:
            self._step(key)["detail"] = detail
        await self.check_cancel()
        await self._write()

    async def done(self, key: str, detail: str | None = None, status: str = "done") -> None:
        s = self._step(key)
        s.update(status=status, finished_at=_now())
        if detail is not None:
            s["detail"] = detail
        if self.current == key:
            self.current, self._fraction = None, 0.0
        await self._write(force=True)

    async def skip(self, key: str, detail: str) -> None:
        await self.done(key, detail, status="skipped")

    async def fail(self, detail: str) -> None:
        key = self.current
        if key:
            self._step(key).update(status="failed", detail=detail[:300], finished_at=_now())
        await self._write(force=True)
