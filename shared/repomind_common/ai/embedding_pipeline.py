"""Batch embedding with bounded concurrency, cancellation, retries and failure isolation.

* Batches run concurrently (semaphore). Order of results always matches input order.
* A failing batch is split in half recursively so one bad text cannot sink 63 good ones;
  texts that still fail individually come back as ``None`` and are counted in ``stats.failed``.
* Fatal errors (bad API key, dimension mismatch, missing config) abort immediately.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass, field

from repomind_common.ai.base import CancelCheck, EmbeddingProvider
from repomind_common.errors import EmbeddingError, IndexingCancelled, ProviderNotConfigured

logger = logging.getLogger(__name__)


@dataclass
class EmbedStats:
    total: int = 0
    embedded: int = 0
    failed: int = 0
    batches: int = 0
    split_retries: int = 0
    seconds: float = 0.0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in self.__dict__.items() if k != "errors"} | {
            "error_samples": self.errors[:3]}


def _is_fatal(exc: Exception) -> bool:
    if isinstance(exc, ProviderNotConfigured) or getattr(exc, "fatal", False):
        return True
    return (getattr(exc, "details", None) or {}).get("status") in (401, 403, 404)


async def _cancelled(check: CancelCheck | None) -> bool:
    if check is None:
        return False
    res = check()
    return bool(await res) if inspect.isawaitable(res) else bool(res)


async def embed_texts(provider: EmbeddingProvider, texts: list[str], *, batch_size: int | None = None,
                      concurrency: int = 2, max_chars: int = 8000, cancel_check: CancelCheck | None = None,
                      on_progress=None, on_batch=None) -> tuple[list[list[float] | None], EmbedStats]:
    """Embed every text. Returns (vectors-or-None per input, stats).

    ``on_batch(indices, vectors)`` is awaited after every successful provider call so callers can persist
    results immediately - work already paid for survives a later cancellation or fatal error."""
    started = time.monotonic()
    stats = EmbedStats(total=len(texts))
    size = max(1, min(batch_size or provider.max_batch_size, provider.max_batch_size))
    clipped = [t[:max_chars] if t.strip() else "empty" for t in texts]
    results: list[list[float] | None] = [None] * len(texts)
    sem = asyncio.Semaphore(max(1, concurrency))
    done = 0
    lock = asyncio.Lock()

    async def run_batch(indices: list[int], depth: int = 0) -> None:
        nonlocal done
        if await _cancelled(cancel_check):
            raise IndexingCancelled()
        try:
            vecs = await provider.embed([clipped[i] for i in indices])
            if len(vecs) != len(indices):
                raise EmbeddingError(f"provider returned {len(vecs)} vectors for {len(indices)} inputs")
            for i, v in zip(indices, vecs):
                results[i] = v
            stats.embedded += len(indices)
            if on_batch:
                res = on_batch(indices, vecs)
                if inspect.isawaitable(res):
                    await res
        except IndexingCancelled:
            raise
        except Exception as exc:
            if _is_fatal(exc):
                raise
            if len(indices) > 1:
                stats.split_retries += 1
                mid = len(indices) // 2
                await run_batch(indices[:mid], depth + 1)
                await run_batch(indices[mid:], depth + 1)
                return
            stats.failed += 1
            if len(stats.errors) < 10:  # cap noise: only the first few failures are logged individually
                stats.errors.append(str(exc)[:200])
                logger.warning("embedding failed for one chunk: %s", str(exc)[:200])
        finally:
            async with lock:
                done += len(indices)
        if on_progress:
            res = on_progress(min(done, len(texts)), len(texts))
            if inspect.isawaitable(res):
                await res

    async def guarded(indices: list[int]) -> None:
        async with sem:
            stats.batches += 1
            await run_batch(indices)

    batches = [list(range(i, min(i + size, len(texts)))) for i in range(0, len(texts), size)]
    tasks = [asyncio.create_task(guarded(b)) for b in batches]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    stats.seconds = time.monotonic() - started
    return results, stats
