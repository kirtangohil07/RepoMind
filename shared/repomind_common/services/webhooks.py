"""GitHub webhook rules: signature check, event -> jobs, and replay-safe processing.

Kept free of FastAPI and SQL so it can be tested directly. The router supplies a store with
``get_event``, ``create_event`` and ``mark_processed``.
"""

from __future__ import annotations

import hashlib
import hmac
import logging

from repomind_common.errors import QueueUnavailable
from repomind_common.queue import JobType

logger = logging.getLogger(__name__)

PLACEHOLDER_SECRET = "dev-webhook-secret-change-me"  # shipped in .env.example, so it is public knowledge
PR_ACTIONS = ("opened", "synchronize", "reopened")


def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    """Fail closed: no signature, no secret, or the public placeholder secret are all rejected."""
    if not signature or not secret or secret == PLACEHOLDER_SECRET:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def plan_jobs(event_type: str, payload: dict, *, repo_id: str, full_name: str, default_branch: str,
              event_id: str, delivery_id: str) -> list[tuple[JobType, dict, str]]:
    """Which background jobs one delivery should create: (type, payload, idempotency key)."""
    action = payload.get("action")
    base = {"repository_id": repo_id, "full_name": full_name, "event_id": event_id}
    jobs: list[tuple[JobType, dict, str]] = []

    def docs() -> None:
        jobs.append((JobType.GENERATE_DOCS, {**base, "doc_types": ["changelog", "adr"]}, f"docs:{event_id}"))

    ref = payload.get("ref") or ""
    if event_type == "push" and ref.startswith("refs/heads/") and not payload.get("deleted"):
        branch = ref.removeprefix("refs/heads/")
        commits = [c.get("id") for c in payload.get("commits", [])]
        jobs.append((JobType.INDEX_REPO, {**base, "branch": branch, "commits": commits},
                     f"push:{repo_id}:{payload.get('after') or delivery_id}"))
        if branch == default_branch:
            docs()
    elif event_type == "pull_request" and action in PR_ACTIONS:
        pr = payload.get("pull_request") or {}
        head = (pr.get("head") or {}).get("sha")
        jobs.append((JobType.REVIEW_PR, {
            **base, "pr_number": pr.get("number"), "pr_title": pr.get("title"), "pr_url": pr.get("html_url"),
            "head_sha": head, "base_sha": (pr.get("base") or {}).get("sha"),
        }, f"pr:{repo_id}:{pr.get('number')}:{head}"))
    elif event_type == "release" and action == "published":
        docs()
    return jobs


async def process_delivery(store, queue, *, event_type: str, delivery_id: str, payload: dict) -> dict:
    """Record the delivery, enqueue its jobs, and only then mark it processed.

    A delivery that was recorded but never fully enqueued is processed again when GitHub redelivers it;
    the per-job idempotency keys stop jobs that did get through from being queued twice.
    """
    event = await store.get_event(delivery_id)
    if event and event["processed"]:
        return {"status": "duplicate", "delivery_id": delivery_id}
    if not event:
        event = await store.create_event(delivery_id, event_type, payload)

    enqueued = []
    if event.get("repository_id"):
        for job_type, job_payload, key in plan_jobs(
                event_type, payload, repo_id=event["repository_id"], full_name=event["full_name"],
                default_branch=event["default_branch"], event_id=event["id"], delivery_id=delivery_id):
            try:
                job_id = await queue.enqueue(job_type, job_payload, idempotency_key=key)
            except Exception as exc:
                logger.error("webhook %s: could not enqueue %s (%s)", delivery_id, job_type.value, type(exc).__name__)
                raise QueueUnavailable() from exc
            enqueued.append({"type": job_type.value, "job_id": job_id})

    await store.mark_processed(delivery_id)
    return {"status": "accepted", "delivery_id": delivery_id, "event_type": event_type, "jobs": enqueued}
