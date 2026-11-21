# Build progress

| Part | Scope | Status |
|------|-------|--------|
| 1 | Foundation: config, typed errors, GitHub validation + safe download, ignore rules, secrets, analyzer | **done** |
| 2 | Symbol-aware chunker, parser upgrade, DB migrations | **done** |
| 3 | AI provider abstraction, prompts, hybrid retriever, citations | **done** |
| 4 | Indexing pipeline, progress, caching, cancellation | **done** |
| 5 | API: repos, files, architecture, chat (SSE), conversations | **done** |
| 6 | Frontend: landing, dashboard, workspace, chat, explorer, architecture, manual mode | **done** |
| 7 | Tests, docs, deployment | next |

## Run the Part 1 tests (no services or packages needed)

    cd shared && python3 -m unittest discover -s tests -v

## Part 1 notes

- `shared/repomind_common/github.py` - strict URL validation, metadata, size-limited download, hardened zip extraction.
- Repositories are downloaded as zip archives (not `git clone`) so no repository-controlled git config/hooks can run.
- `ignore.py` rules are editable per repository (used by manual mode in Part 6).
- Not yet exercised here: live GitHub calls (the build sandbox has no network access).

## Part 2 notes

- `ast_parser.py` (Python via stdlib `ast`) + `scanner.py` (masked brace-matching scanner for JS/TS/TSX, Go, Rust, Java, Kotlin, C#,
  Swift, Scala, PHP, C/C++, Ruby, shell, SQL). Symbols carry exact line spans, qualified names (`Class.method`), docstrings,
  decorators and HTTP routes (`POST /api/users`).
- tree-sitter was **removed**: the old pins (`tree-sitter 0.23` + `tree-sitter-languages 1.10`) are incompatible, so that path could
  never have worked, and it can't be tested offline. The scanner replaces it.
- `chunker.py`: one chunk per function/method/class-header, big symbols split into overlapping windows, tiny neighbours merged,
  markdown split by heading, secrets redacted **without shifting line numbers**.
- `textsearch.py`: camelCase/snake_case-aware tokenizer shared by indexing and querying (keyword retrieval in Part 3).
- `imports.py`: resolves imports to repo files (Python, JS/TS incl. `@/` aliases, Go, Java/Kotlin/Scala, Rust, PHP, Ruby, C) for the
  architecture graph.
- `migrate.py` + `migrations/001_baseline.sql`, `002_repository_intelligence.sql`: versioned, checksummed, advisory-locked migrations run
  automatically by the API and worker on startup. `python -m repomind_common.migrate [status]` runs them manually.

## Database (new in migration 002)

| Table | Purpose |
|-------|---------|
| `repositories` (extended) | + github_url, description, commit_sha, indexed_commit_sha, languages, frameworks, analysis, architecture, settings, chunk_count, error_* |
| `source_files` (extended) | + size_bytes, content (redacted), parser, secret_count, imports, role |
| `code_chunks` | file_path, language, symbol, symbol_kind, start/end line, content, content_hash, `search_text` + generated `tsv` (GIN), `embedding vector(N)` (HNSW), metadata |
| `index_jobs` | status, progress, current_step, steps[], stats, settings, cancel_requested, error; unique index = one active job per repository |
| `conversations`, `messages` | chat persistence with citations, retrieval trace, model, latency, tokens, status |

Spec-to-schema mapping: Repository.branch = `default_branch`, Repository.status = `index_status`, File.hash = `content_hash`.
Changing `EMBEDDING_DIM` later rebuilds the vector column automatically and marks repositories `stale` (re-index required).

## Verified vs not verified (Part 2)

- Verified: 69 unit tests (parsing, chunking, import resolution, tokenizer, migration file linting, migration runner logic against a
  recording fake engine).
- NOT verified here (no Postgres in the sandbox): the SQL has not been executed against a real database. First real run happens when you
  start the stack; if a statement fails, the runner stops with the exact statement and rolls that migration back.

## Part 3 notes (AI layer: `shared/repomind_common/ai/`)

| Module | Role |
|--------|------|
| `base.py` | `LLMProvider` / `EmbeddingProvider` interfaces, `ChatMessage`, `Usage`, streaming events |
| `openai_provider.py` | OpenAI **and any OpenAI-compatible server** (Ollama, LM Studio, vLLM) for chat + embeddings |
| `anthropic_provider.py` | Anthropic Messages API streaming (chat only) |
| `hashing.py` | Offline lexical embedder (identifier/camelCase aware, stemmed). Real retrieval with no API key |
| `extractive.py` + `prompts.build_extractive_answer` | No-LLM mode: shows retrieved code with citations; never writes invented prose |
| `factory.py` | `LLM_PROVIDER` / `EMBEDDING_PROVIDER` -> provider. Swapping vendors = changing env vars |
| `http.py` | Retries with backoff + `Retry-After`, secret-free error messages, SSE parser; retries only before first byte |
| `embedding_pipeline.py` | Batched, concurrent, cancellable embedding; a poison text is isolated by recursive batch splitting |
| `prompts.py` | Grounded system prompts per intent (qa / overview / architecture / debug / explain / howto), injection defences |
| `citations.py` | Validates `[S#]` markers against what was retrieved, strips dead ones, flags hallucinated file paths |
| `retriever.py` | Hybrid retrieval: vector + keyword (tsvector) + file/symbol match, RRF fusion, follow-up awareness, dedupe, per-file cap, budget |

Prompt-injection defences: repository text is wrapped in `<source>` blocks with delimiter look-alikes neutralised, attributes
HTML-escaped, instruction-like text detected and flagged, secrets re-redacted before leaving the process, and the system prompt
declares all repository content untrusted.

Also changed: `ai_gateway.py` is now a thin facade over the providers (the old `MockGateway` that returned invented architecture
answers and fake PR reviews is gone; without a chat model `complete()` raises a clear `ProviderNotConfigured`). The API now has
global typed-error handlers and CORS limited to `CORS_ORIGINS` (was `*` with credentials).

### Provider setup
- **Offline (default):** nothing to configure. `LLM_PROVIDER=extractive`, `EMBEDDING_PROVIDER=hash`.
- **OpenAI:** `LLM_PROVIDER=openai`, `EMBEDDING_PROVIDER=openai`, `OPENAI_API_KEY=...` (embedding dim 384 works via the `dimensions` param).
- **Anthropic chat + OpenAI embeddings:** `LLM_PROVIDER=anthropic`, `ANTHROPIC_API_KEY=...`, `EMBEDDING_PROVIDER=openai`.
- **Fully local (Ollama):** `ollama pull llama3.1 nomic-embed-text`, then `LLM_PROVIDER=local`, `EMBEDDING_PROVIDER=local`, `EMBEDDING_DIM=768`.

### Verified vs not verified (Part 3)
- Verified: 128 unit tests overall (59 new). Providers are exercised through a fake HTTP client that replays real SSE streams, 429/503
  retries, auth failures, mid-stream disconnects and dimension mismatches. The retriever runs against a fake DB session that checks the
  exact SQL parameters and that user text never reaches SQL.
- NOT verified here (no network, no Postgres): real calls to OpenAI / Anthropic / Ollama, and the three retrieval SQL statements against a
  real pgvector database. These get their first real run in Part 4/5 when the stack is started.

## Part 4 notes (indexing pipeline: `shared/repomind_common/indexing/`)

Flow: `validate -> download -> scan -> parse+chunk -> embed -> architecture -> finalize`, run by the worker as a background job whose
progress (weighted %, per-step status/detail) is stored on the `index_jobs` row for the UI to poll.

| Module | Role |
|--------|------|
| `pipeline.py` | The orchestrator (`IndexPipeline.run(job_id)`), plus `process_file` (per-file read/validate/parse/chunk, run in threads) |
| `store.py` | `IndexStore` interface; `PgIndexStore` (Postgres/pgvector) and `MemoryIndexStore` (tests) |
| `scan.py` | Repository scan (symlink-safe, priority-ordered truncation) + manual-mode `preview_filtering` / `preview_chunking` |
| `architecture.py` | Component graph from real imports + detected roles; Mermaid output; validation of optional LLM summaries |
| `progress.py` | Weighted progress, throttled DB writes, cooperative cancellation |
| `models.py` | Step definitions, records, and the **index fingerprint** |

Behaviour worth knowing
- **Caching:** same commit + same settings fingerprint + every chunk embedded => the job completes instantly ("Reused existing index").
- **Incremental:** on a new commit only files whose content hash changed are re-parsed/re-embedded; deleted files are removed. Changing the
  filters, chunk settings, embedding model/dimension or `INDEX_SCHEMA_VERSION` changes the fingerprint and reprocesses everything.
- **Resumable & cancellable:** embeddings are saved per batch and pending work lives in the data (`embedding IS NULL`), so a cancelled or
  crashed job continues where it stopped instead of paying for embeddings twice. Failed chunks are retried on the next run.
- **Safe failure:** a failed re-index leaves the previous index `ready`; if it had already started modifying data the repo becomes `stale`.
  Job errors are user-readable and never contain internals; unexpected crashes show only the exception type.
- **Limits fail gracefully:** repo size is checked before downloading; `MAX_FILES` / `MAX_CHUNKS` truncate by priority (README, manifests, entry
  points, then source) and report `truncated` in the job stats; `INDEX_TIMEOUT_S` bounds the whole job.
- **Manual mode support:** a job with `settings.stage = "scan"` runs only validate/download/scan and keeps the download for the real run;
  `settings.filters` / `settings.chunking` override the defaults per repository.
- **Logging:** all logs go through a redacting formatter (`logging_utils.py`), including tracebacks.

Removed from the old worker: the fake **demo-repository seeding**, delete-everything-then-reindex, one-file-at-a-time embedding, a new DB
engine per query, the invalid `:emb::vector` SQL, and the `gitpython` dependency.

### Verified vs not verified (Part 4)
- Verified: 181 unit tests overall. The pipeline is exercised end to end (fake downloader + in-memory store + counting embedder): full run,
  cache hit, incremental update (changed / added / deleted files), changed settings, cancel + resume (only missing chunks re-embedded), 10+
  failure modes, limits, scan stage, LLM summary validation, timeouts and log redaction.
- Verified statically: every SQL statement in `PgIndexStore` binds exactly its parameters and only references tables/columns that exist in the
  migrations (mutation-tested: a misspelled column is caught).
- NOT verified here (no Postgres / Redis / network): the SQL has not been executed against a real database, `fetch_repo_metadata` /
  `fetch_repository` against github.com, or the Redis consume loop. The first real run is `docker compose up` followed by indexing a repository.

## Part 5 notes (API)

Reference: **docs/API.md** (endpoints, error codes, the chat SSE protocol). Architecture: thin FastAPI routers
(`api/app/routers/repositories.py`) -> framework-free services (`shared/repomind_common/services/`) -> stores.

| Module | Role |
|--------|------|
| `services/repositories.py` | create (URL + GitHub existence validation, create-or-join, auto/manual), index/scan/cancel/delete, status, explorer, architecture, search |
| `services/chat.py` | `prepare()` validates and retrieves *before* streaming (so errors are real HTTP codes), `events()` streams; stop = disconnect (saved as `stopped`), regenerate, citations validation, persistence |
| `services/store.py` | `PgApiStore` / `MemoryApiStore`: repositories, files, jobs, conversations, messages |
| `services/ratelimit.py`, `sse.py`, `files.py`, `validation.py`, `config_info.py` | Redis fixed-window limiter (fails open), SSE with heartbeats, tree/fuzzy search/outline, input cleaning, UI config |

Changes to existing code
- **Removed** the legacy `/api/repos` and `/api/architecture` routers (they used the old `embeddings` table, an unauthenticated zip-upload route,
  and a generic `/ask`). **The existing Next.js UI still calls those endpoints and will not work until Part 6 replaces it.**
- `/webhooks/github/demo` (which called the real webhook handler with signature checks skipped) is now off unless `ENABLE_DEMO_WEBHOOK=true`.
- Pipeline: honours a branch/tag from `/tree/<ref>` URLs; the scan stage now computes the manual-mode previews; role detection falls back to
  well-known file names (`db.py`, `models.ts`) when a file sits under a broad folder like `api/`.

Bugs found by the tests while building this part
- `prepare()` wrote a conversation and user message *before* validating `file`/`selection` -> orphan rows on bad input (fixed: validate first).
- Directory-only role detection labelled `api/app/db.py` as "api", producing a misleading `services -> api` edge (fixed).
- The static SQL test could not see the nested `SELECT * FROM (SELECT ...)` in `list_messages`; fixed after a mutation test exposed it.

### Verified vs not verified (Part 5)
- Verified: 244 unit tests overall. Services run against a **genuinely indexed repository** (the real pipeline writes into the API store):
  create/dedupe/cache, manual-mode scan -> preview -> index, cancel (queued + mid-run), delete rules, file tree/search/view/path safety,
  architecture, search, chat (grounding, follow-ups, extractive mode, error/timeout/crash handling, stop via aclose **and** task
  cancellation, regenerate, injection fencing, conversation isolation), rate limiter (Redis fake, fail-open), SSE heartbeats.
- Verified statically (mutation-tested): router paths/arguments/rate limiting/service-call signatures; every API-store SQL statement binds its
  parameters and uses real tables/columns; conversation queries are repository-scoped; Memory and Postgres stores have identical signatures.
- NOT verified here: the FastAPI app itself has never been started (FastAPI is not installed in the sandbox), nor the SQL against Postgres,
  nor real SSE through a browser/proxy, nor Redis. The first real run is `docker compose up --build`.

## Part 6 notes (frontend, `web/`)

How to run it: see **RUNNING.md** (Docker, or demo mode with no Docker/keys).

Screens: landing (URL form with instant validation + "Try manually"), dashboard (status, commit, languages, frameworks, re-index, delete with
confirmation), indexing progress (live checklist, cancel/retry), 3-pane workspace (file tree - chat - Sources/File/Architecture tabs), full
architecture page, manual-mode wizard (7 steps with scan preview), PR reviews (ported).

Design decisions
- **No new runtime dependencies** (still next, react, react-dom). Markdown, syntax highlighting and the architecture layout are small in-repo
  modules; markdown is parsed to an AST and rendered as React elements (never HTML), links are limited to http(s)/mailto.
- Logic lives in plain TypeScript (`src/lib`): SSE parser, API client, **chat state machine** (send / stream / stop / regenerate / failure),
  markdown, highlighter, graph layout, formatters - all unit-tested without a browser.
- Screens import routing from `@/lib/nav` so the identical components also run in the browser test harness.
- Accessibility: landmarks + skip link, labelled controls, ARIA tree/tabs/dialog/progressbar, focus trap + focus return, keyboard navigation
  (`/`, Ctrl/Cmd+K, `?`, Esc, arrow keys in the tree), reduced motion, dark/light themes with WCAG contrast checked from the real CSS.

Bugs found by the tests while building this part (all fixed)
- A leftover quadratic `slice(i)` in the tokenizer/markdown parser (would have taken seconds on large files).
- HTML tokenizer swallowed the space before attribute names; a failed request left a duplicate question in the chat on Retry.
- The workspace had no `<main>` landmark (skip link went nowhere); the header overflowed 200px on phones.
- Auto-scroll gave up during streaming because of CSS smooth scrolling; architecture edges were drawn through unrelated nodes.
- Excluding a folder in manual mode showed "0 excluded" (files inside ignored directories are now counted, bounded).

### Verified vs not verified (Part 6)
- Verified: 39 frontend unit tests; **31 real-browser tests** (Chromium) driving the real screens against the real service layer through a
  dev server (`shared/tests/devserver.py`, route table checked against the FastAPI routers): indexing progress, tree/viewer, streaming chat,
  citations opening highlighted code, stop (button and Esc, saved on the server), regenerate, provider errors, 429 retry, dropped stream,
  hallucinated paths, selection-based questions, architecture, dashboard, manual wizard, themes, mobile, keyboard, accessibility checks, XSS.
  Zero console/page errors. Strict `tsc` (+ unused symbols) passes against a minimal React typing shim.
- NOT verified here: `next build` / `next dev` (Next.js, `@types/react` and npm are not installable in the sandbox), the Docker images,
  FastAPI, Postgres and Redis running together, and real LLM/embedding providers. Visual review was done on screenshots at desktop and phone
  width (dark and light).
