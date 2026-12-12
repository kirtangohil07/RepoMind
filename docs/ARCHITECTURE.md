# Architecture and design decisions

## Components

```mermaid
flowchart LR
    B[Browser] --> W[Next.js web]
    W -->|/api proxy| A[FastAPI]
    G[GitHub webhooks] --> A
    A --> P[(PostgreSQL + pgvector)]
    A --> R[(Redis)]
    R --> I[Indexer worker<br/>+ docs thread]
    R --> V[Reviewer worker]
    I --> P
    V --> P
    I --> H[GitHub API]
    V --> H
    A --> L[LLM provider]
    V --> L
    I --> L
```

The API answers reads and chat itself. Slow work (indexing, webhook reviews, document drafts) goes through Redis to
workers. Reviews started from the dashboard run inside the API request.

## Job delivery

```mermaid
flowchart LR
    Q[queue] -->|BLMOVE| P[processing]
    P -->|ack| D[done]
    P -->|error, attempts < 3| Q
    P -->|error, attempts = 3| X[dead letter]
    P -->|lease expired| Q
```

- Delivery is **at least once**. A worker that dies keeps its job in `processing`; its 60 s lease stops being renewed and
  another consumer puts the job back. So handlers must be idempotent.
- Enqueue with an idempotency key is one Lua script, so the key can never be set without the job being queued.
- Trade-off: a plain Redis list is simple and enough here. Redis Streams with consumer groups would give the pending
  list and reclaiming (`XAUTOCLAIM`) natively.
- Limit: durability depends on Redis persistence. An instance without it loses queued jobs on restart.
- Limit: a consumer recovers stale jobs only between jobs, so with one worker recovery waits for the current job.

## Webhooks

The delivery is recorded first and marked processed only after every job is queued. If queueing fails the API returns
503, and redelivering from GitHub finishes the work without queueing anything twice. GitHub does not redeliver by
itself; use the app's "Recent deliveries" page or its API.

Signatures fail closed: no secret, the placeholder secret from `.env.example`, or no signature means 401.

## Access control

When Google sign-in is on, `repository_members` decides who sees a repository, and conversations belong to one user.
A repository the caller has not added returns 404, not 403, so ids cannot be probed.

The index of a public repository is **shared** between its members, which avoids downloading and embedding it once per
user. The cost: settings are shared too, so while more than one person uses a repository, a member cannot change its
branch or filters, re-run manual setup, cancel indexing or delete reviews. Deleting it only removes it from that
member's list. The alternative, one copy per user, is simpler and isolates fully but multiplies indexing cost.

With sign-in off the app is single-user and nothing is restricted.

Upgrading: repositories and conversations created before migration 004 have no owner. After sign-in is on, add a
repository again by URL to get it back (no re-index). Old conversations stay hidden.

## Retrieval

Chat combines vector similarity, Postgres full-text search and file/symbol matching, merged with reciprocal rank
fusion. The default `hash` embedder is lexical, not semantic; set `EMBEDDING_PROVIDER` to `openai` or `local` for
semantic search.

## Known limitations

- Rate limiting trusts the first `X-Forwarded-For` value when `TRUST_PROXY_HEADERS=true`, which a client can forge
  unless the proxy overwrites it.
- Session cookies cannot be revoked before they expire.
- Indexing and review quality have not been measured against a labelled set.
