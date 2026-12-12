# RepoMind

[![CI](https://github.com/kirtangohil07/RepoMind/actions/workflows/ci.yml/badge.svg)](https://github.com/kirtangohil07/RepoMind/actions/workflows/ci.yml)

Ask questions about a GitHub repository and get answers that cite the code, and review its commits and pull requests.

**Live demo:** https://repomind-seven.vercel.app (free tier: the backend sleeps when idle and takes a while to wake)

## Features

- **Indexing:** downloads a public repository, splits it into symbol-aware chunks, embeds them, and builds a
  dependency graph. Re-indexing reuses unchanged work.
- **Chat:** hybrid retrieval (vector, full-text and file/symbol match), streamed answers with citations.
- **Code review:** rule-based checks plus an AI review of a real commit or pull request.
- **GitHub webhooks:** re-index on push, review on pull request, draft changelog and ADR on default-branch push or release.
- **Accounts (optional):** Google sign-in, with each user's repository list and conversations kept separate.

## Architecture

```mermaid
flowchart LR
    W[Next.js web] --> A[FastAPI]
    G[GitHub webhooks] --> A
    A --> P[(PostgreSQL + pgvector)]
    A --> R[(Redis)]
    R --> I[Indexer and reviewer workers]
    I --> P
```

Design decisions, delivery guarantees and known limitations: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Run it

```bash
cp .env.example .env
docker compose up --build -d
```

Open http://localhost:3000. The defaults need no API keys. Providers, sign-in and a no-Docker demo mode are described
in [RUNNING.md](RUNNING.md). The HTTP API is described in [docs/API.md](docs/API.md) and at http://localhost:8000/docs.

To receive webhooks, set `GITHUB_WEBHOOK_SECRET` to your own random value and point a GitHub webhook at
`https://your-host/webhooks/github` with the same secret. The placeholder value is rejected.

## Tests

```bash
pip install -r requirements-dev.txt
cd shared && python -m unittest discover -s tests
cd web && npm ci && npm test && npm run typecheck
```

The Postgres integration tests run when `TEST_DATABASE_URL` points at a pgvector database. CI runs all of the above.

## Layout

```
api/       FastAPI routes
worker/    indexing and document drafts
reviewer/  pull request reviews
shared/    services, retrieval, queue, migrations and tests
web/       Next.js app
```

## License

[MIT](LICENSE)
