# RepoMind

**AI Codebase Intelligence & PR Review Platform** — a GitHub-native developer platform that understands source code, answers architecture questions, reviews pull requests, and generates living engineering documentation.

Runs entirely on **Docker Compose** with **Redis** as the event bus (no Kubernetes required).

## Architecture

```
GitHub Webhooks / Dashboard
        │
        ▼
   FastAPI (api:8000)
        │
        ▼
   Redis Queues ──────┬──────────────┐
        │             │              │
        ▼             ▼              ▼
   Indexer Worker  Reviewer Worker  Docs Generator
        │             │              │
        └─────────────┴──────────────┘
                      │
                      ▼
            PostgreSQL + pgvector
                      │
                      ▼
               AI Model Gateway
            (OpenAI / Gemini / Mock)
```

| Service    | Port | Role                                      |
|------------|------|-------------------------------------------|
| `web`      | 3000 | Next.js dashboard                         |
| `api`      | 8000 | FastAPI webhooks + REST API               |
| `postgres` | 5432 | pgvector database                         |
| `redis`    | 6379 | Job queue + idempotency keys              |
| `indexer`  | —    | AST parsing, embeddings, dependency graph   |
| `reviewer` | —    | PR review with bounded concurrency        |

## Prerequisites

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) (Windows/Mac) or Docker Engine + Compose (Linux)
- 4 GB+ RAM available for containers
- *(Optional)* OpenAI or Gemini API key for real AI responses

## Quick Start

```bash
# 1. Clone / enter the project
cd RepoMind

# 2. Create environment file
cp .env.example .env

# 3. Start all services
docker compose up --build -d

# 4. Wait ~30s for health checks, then open:
#    Dashboard:  http://localhost:3000
#    API docs:   http://localhost:8000/docs
#    Health:     http://localhost:8000/health
```

## What You Need

### Required (handled by Docker)

| Component        | Image / Build        | Purpose                          |
|------------------|----------------------|----------------------------------|
| PostgreSQL 16    | `pgvector/pgvector`  | Symbols, embeddings, reviews     |
| Redis 7          | `redis:7-alpine`     | Job queues, dedup, DLQ           |
| FastAPI          | `api/Dockerfile`     | Webhooks + REST API              |
| Indexer Worker   | `worker/Dockerfile`  | Tree-sitter AST + embeddings     |
| Reviewer Worker  | `reviewer/Dockerfile`| PR review + static analysis      |
| Next.js          | `web/Dockerfile`     | Dashboard UI                     |

### Optional (for production GitHub integration)

| Variable               | Description                              |
|------------------------|------------------------------------------|
| `GITHUB_APP_ID`        | GitHub App ID                            |
| `GITHUB_APP_PRIVATE_KEY` | PEM private key for app auth           |
| `GITHUB_WEBHOOK_SECRET`| Webhook HMAC secret                      |
| `OPENAI_API_KEY`       | For real embeddings + LLM (set `AI_PROVIDER=openai`) |
| `GEMINI_API_KEY`       | Alternative AI provider                  |

Without GitHub credentials, the platform runs in **demo mode** with a seeded sample codebase and mock AI responses.

## Usage Flow

### 1. Import a Repository

Open http://localhost:3000/repos and either:

- **Clone from GitHub** — paste a public repo URL (e.g. `https://github.com/kirtangohil07/servd`) and click **Import & Index**
- **Upload ZIP** — zip your project root (with `backend/`, `frontend/`, etc.) and upload it

The indexer worker will:
- Clone or extract the real repository files (not demo seed data)
- Parse source files with Tree-sitter (Python, JS/TS, Go, Rust, etc.)
- Extract symbols (functions, classes, interfaces)
- Build dependency edges
- Generate vector embeddings (384-dim mock or OpenAI 1536-dim)
- Store everything in PostgreSQL + pgvector

### 2. Ask Architecture Questions

On the repo detail page, ask questions like:
- *"How is the application structured?"*
- *"What are the main entry points?"*

RepoMind runs **graph + vector RAG**: vector similarity search → symbol graph traversal → LLM synthesis with source citations.

### 3. Review Pull Requests

**Via GitHub webhook** (configure App webhook URL to `http://your-host:8000/webhooks/github`):

Events: `push`, `pull_request`, `release`

**Via dashboard**: Reviews page → **Trigger Demo Review**

Reviews combine:
- Deterministic checks (hardcoded secrets, SQL injection patterns, bare except)
- AI-powered findings (correctness, test gaps, breaking changes)

### 4. Generated Documentation

On push/release events, ADRs and changelogs are auto-generated as drafts. Approve via API:

```bash
curl -X POST http://localhost:8000/api/docs/{doc_id}/approve \
  -H "Content-Type: application/json" \
  -d '{"approved_by": "engineer@company.com"}'
```

## API Endpoints

| Method | Path                          | Description                |
|--------|-------------------------------|----------------------------|
| GET    | `/health`                     | Liveness check             |
| GET    | `/ready`                      | Readiness + queue depths   |
| POST   | `/webhooks/github`            | GitHub webhook receiver    |
| POST   | `/webhooks/github/demo`       | Simulate webhook locally   |
| GET    | `/api/repos`                  | List repositories          |
| POST   | `/api/repos`                  | Register repository        |
| POST   | `/api/repos/import`           | Import from GitHub URL       |
| POST   | `/api/repos/upload`           | Upload repository ZIP        |
| GET    | `/api/repos/{id}/tree`        | Indexed folder tree          |
| POST   | `/api/architecture/ask`       | Architecture Q&A           |
| GET    | `/api/reviews/changes?repo_id=` | Recent commits and PRs from GitHub |
| POST   | `/api/reviews`                | Review a commit or PR now  |
| GET    | `/api/reviews`                | List past reviews          |

Full OpenAPI spec: http://localhost:8000/docs

## Demo Webhook (no GitHub needed)

```bash
curl -X POST http://localhost:8000/webhooks/github/demo \
  -H "Content-Type: application/json" \
  -d '{
    "event_type": "push",
    "repository": {
      "id": 1,
      "full_name": "demo/sample-app",
      "default_branch": "main",
      "clone_url": "https://github.com/demo/sample-app.git"
    },
    "ref": "refs/heads/main",
    "after": "abc123"
  }'
```

## Configuration

Key settings in `.env`:

```env
AI_PROVIDER=mock          # mock | openai
INDEXER_CONCURRENCY=2     # parallel indexing jobs
REVIEWER_CONCURRENCY=1    # bounded PR review concurrency
GITHUB_WEBHOOK_SECRET=... # webhook HMAC verification
```

## Scaling (without Kubernetes)

To scale workers horizontally with Docker Compose:

```bash
docker compose up --build -d --scale indexer=3 --scale reviewer=2
```

Redis BRPOP ensures each job is consumed by exactly one worker. Queue depth is visible at `/ready`.

## Development

```bash
# View logs
docker compose logs -f api indexer reviewer

# Restart a single service
docker compose restart indexer

# Tear down
docker compose down

# Full reset (including DB)
docker compose down -v
```

## Project Structure

```
RepoMind/
├── docker-compose.yml      # All services orchestration
├── .env.example            # Environment template
├── db/init.sql             # PostgreSQL + pgvector schema
├── shared/repomind_common/ # Shared: queue, AI gateway, AST parser
├── api/                    # FastAPI webhook + REST service
├── worker/                 # Indexer + docs generation worker
├── reviewer/               # PR review worker
└── web/                    # Next.js dashboard
```

## Interview Talking Points

- **Request flow**: Webhook → idempotent event log → Redis enqueue → worker → Postgres → dashboard
- **Failure modes**: DLQ after 3 retries, dedup keys prevent replay duplicates
- **Partition strategy**: Per-repository indexing, per-PR review idempotency keys
- **Concurrency**: Reviewer bounded to 1 by default so large repos don't starve API
- **Cache invalidation**: Content-hash based reindex on push events
- **Security**: Webhook HMAC verification, no secrets in repo, least-privilege GitHub App scopes
- **AI eval**: Mock gateway for CI; swap to OpenAI for precision/recall measurement
- **Scaling bottleneck**: Embedding generation — mitigated by batching and worker scaling

## License

MIT
