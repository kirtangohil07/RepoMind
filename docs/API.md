# RepoMind API

Base URL: `http://localhost:8000`. All repository endpoints live under `/api/repositories`. Errors always look like

```json
{ "error": { "code": "repository_not_found", "message": "…user-facing text…", "details": {} }, "detail": "…same text…" }
```

| HTTP | `error.code` examples |
|------|----------------------|
| 400 | `invalid_github_url` |
| 403 | `repository_inaccessible` |
| 404 | `repository_not_found` (GitHub), `not_found`, `file_not_found`, `conversation_not_found` |
| 409 | `repository_not_ready`, `conflict` |
| 413 | `repository_too_large` |
| 422 | `repository_empty`, `unsupported_repository`, `validation_failed` |
| 429 | `rate_limited` (+ `Retry-After` header), `github_rate_limited` |
| 503 | `provider_not_configured`, `queue_unavailable` |

Repository `status`: `pending` · `queued` · `indexing` · `ready` · `stale` (index exists but a re-index was interrupted, or the embedding
dimension changed) · `failed` · `cancelled`. Chat and search work in `ready` and `stale`.

## Access when sign-in is enabled

`POST /api/repositories` adds a repository to your list. Every route for a repository you have not added returns `404`.
Conversations are visible only to their author. While others also use a repository, changing its branch or settings,
manual setup, cancelling indexing and deleting reviews return `409`, and `DELETE` only removes it from your list.

## Repositories

| Method & path | Purpose |
|---------------|---------|
| `POST /api/repositories` | `{url, mode: "auto"\|"manual", force?, settings?}`. Validates the URL, **confirms the repository exists on GitHub**, creates (or finds) it and, in auto mode, starts indexing. `201` when new, `200` when it already existed. Returns `{repository, job, created, job_started, up_to_date, update_available}`. |
| `GET /api/repositories` | Dashboard list (status, commit, languages, frameworks, counts, latest job progress). |
| `GET /api/repositories/{id}` | Detail incl. analysis summary, dependencies, saved settings, `has_architecture`. |
| `DELETE /api/repositories/{id}` | `409` while a job is active (cancel first). |
| `POST /api/repositories/{id}/index` | `{force?, settings?}` → `202 {job, already_running}`. Incremental: unchanged commit + settings = instant "reused". |
| `GET /api/repositories/{id}/index/status?job_id=` | Poll every 1–2 s. `job.progress` (0-100), `job.steps[{key,label,status,detail}]`, `job.stats`, `job.error`. |
| `POST /api/repositories/{id}/index/cancel` | Stops the active job (progress is kept; a later run resumes). |
| `GET /api/repositories/{id}/index/jobs` | Job history. |

## Manual mode

1. `POST /api/repositories` with `mode: "manual"` (nothing is indexed yet).
2. `POST /{id}/scan` with `{settings: {filters, chunking}}` → poll `index/status` → `GET /{id}/preview` shows what the filters include/exclude and how code will be chunked. Repeat with different settings.
3. `POST /{id}/index` to build the index with the chosen settings. `GET /api/config` shows the active embedding/LLM providers and defaults.

`settings.filters`: `ignored_dirs[]`, `ignored_globs[]`, `include_globs[]`, `max_file_size_kb`. `settings.chunking`: `max_chars`, `min_chars`,
`overlap_lines`, `max_chunks_per_file`, `redact`. Invalid values are dropped, never stored.

## Explorer, architecture, search

| Method & path | Purpose |
|---------------|---------|
| `GET /{id}/files` | Nested tree `{tree, total_files}`. With `?q=auth` → fuzzy filename/path search `{results}`. |
| `GET /{id}/files/{path}?start=&end=` | File content (secrets redacted), line slice, symbol outline (with routes), `imports`, `imported_by`. Served from the database - no filesystem access. |
| `GET /{id}/architecture` | `{ready, architecture: {nodes, edges, layers, mermaid, most_imported, ai?}}`. Every edge has file-pair `evidence`; `inferred: true` marks edges derived from declared dependencies. |
| `GET /{id}/architecture/nodes/{node_id}` | Component details: files, incoming/outgoing edges (for click-to-inspect). |
| `POST /{id}/search` | `{query, k}` → hybrid (vector + keyword + file/symbol) results with `score`, `via`, `preview`. No LLM. |

## Chat (Server-Sent Events)

`POST /api/repositories/{id}/chat`

```json
{ "message": "How does authentication work?", "conversation_id": null, "file": "src/auth.ts",
  "selection": {"file": "src/auth.ts", "start_line": 10, "end_line": 30, "text": "…"},
  "regenerate_message_id": null, "stream": true }
```

Validation problems (empty/too long message, repository not ready, unknown conversation, provider not configured) are returned as normal
HTTP errors **before** the stream starts. Then the response is `text/event-stream`:

| Event | `data` |
|-------|--------|
| `meta` | `conversation_id`, `user_message_id`, `assistant_message_id`, `intent`, `model`, `provider`, `generative`, `warnings[]` |
| `sources` | `count`, `degraded`, `sources[{id:"S1", file, start_line, end_line, symbol, kind, flagged}]` |
| `delta` | `{text}` - append to the answer |
| `citations` | `citations[{id, file, start_line, end_line, symbol, kind, preview}]`, `unknown_ids`, `unverified_paths`, `answer` (cleaned text to **replace** the streamed text, or `null`) |
| `done` | `message_id`, `latency_ms`, `usage`, `warnings[]` (`no_citations`, `unverified_paths`, `no_sources`, `index_stale`) |
| `error` | `code`, `message`, `message_id`, `partial` |

Comment lines (`: ping`) are heartbeats. **Stop generation = abort the request** (`AbortController`); the partial answer is saved with
status `stopped`. **Regenerate** = send `regenerate_message_id` of the latest assistant message (`message` is ignored). `[S1]` markers in
the text map to `citations[].id`; open a citation with `GET /files/{file}?start=&end=`. `stream: false` returns
`{meta, answer, citations, done}` as JSON instead.

Conversations: `GET /{id}/conversations`, `GET /{id}/conversations/{cid}` (messages incl. citations), `PATCH` (`{title}`), `DELETE`.

## Other

`GET /api/config` - active providers (`llm.generative`, `embeddings.semantic`), limits and filter/chunk defaults. Never returns secrets.
`GET /health`, `GET /ready` - liveness/readiness.

Rate limits (per client IP, per minute): create 10, index/scan 10, chat 30, search 60, writes 30, polling 600, reads 300.
