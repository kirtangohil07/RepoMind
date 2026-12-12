# Running RepoMind locally

## Option A - full stack (Docker)

```bash
cp .env.example .env          # the defaults need NO API keys (offline embeddings + "show me the code" answers)
docker compose up --build
```

Open **http://localhost:3000**, paste a public GitHub URL (for example `https://github.com/pallets/click`) and press
**Analyze a GitHub Repository**. The API and worker apply the database migrations automatically on first start.

- Written answers need a chat model. Free options: Google Gemini (key from https://aistudio.google.com/apikey,
  `LLM_PROVIDER=gemini`, `GEMINI_API_KEY=...`) or Groq (key from https://console.groq.com/keys, `LLM_PROVIDER=groq`,
  `GROQ_API_KEY=...`). Other providers: `openai` | `anthropic` | `local` (Ollama: `docker compose --profile local-llm up -d`,
  needs ~3 GB of free RAM for Docker). Then `docker compose up -d`. See *AI providers* in `.env.example`.
- Answers come only from the indexed repository: every claim must cite a retrieved source, questions about other topics
  are declined, and if nothing in the repo matches, the model is not called at all.
- **Google sign-in (optional).** In https://console.cloud.google.com/apis/credentials create an *OAuth client ID* of type
  *Web application* with Authorized JavaScript origins `http://localhost:3000` and `http://localhost` (no redirect URI is
  needed). Put its Client ID in `GOOGLE_CLIENT_ID` in `.env` and run `docker compose up -d api`; no web rebuild is needed.
  `SESSION_SECRET` must be 32+ random characters; `ALLOWED_EMAILS` optionally limits who may sign in. With
  `GOOGLE_CLIENT_ID` empty the app runs without sign-in.
- **Code reviews** review real commits and pull requests of an indexed repository, fetched from GitHub. Without
  `GITHUB_TOKEN` GitHub allows 60 requests per hour; a review uses 2.
- If something does not start: `docker compose logs api worker`. This is the first time every service runs together, so
  please report anything unexpected.
- `NEXT_PUBLIC_API_URL` is baked into the web image at build time. If you serve the API on another host, set it in `.env`
  and rebuild.

## Option B - demo mode (no Docker, no GitHub, no API keys)

The browser tests use a dev server that runs the **real** service layer (indexing pipeline, retrieval, chat streaming) over
HTTP with in-memory storage and a bundled sample repository.

```bash
# terminal 1 - needs only Python 3.10+
cd shared && python3 -m tests.devserver --port 8000

# terminal 2 - needs Node 20+
cd web && npm install && npm run dev        # http://localhost:3000
```

Index **`https://github.com/demo/shop`**, then ask "Where is the token generated?". Other URLs simulate GitHub problems:
`nobody/missing` (not found), `private/secret` (private), `empty/repo` (empty), `any/huge` (too large). In a chat question the words
`SLOW`, `ERROR`, `GHOST` and `BADCITE` make the stand-in model stream slowly, fail mid-answer, mention a file that does not exist,
or cite a source that does not exist - handy for seeing how the UI handles each case. The "model" here is a deterministic
stand-in; it is **not** a real LLM.

## Tests

```bash
pip install -r requirements-dev.txt                        # without it, the queue and HTTP tests are skipped
cd shared && python3 -m unittest discover -s tests          # backend, no services needed
cd web && npm install && npm test && npm run typecheck      # frontend unit tests + TypeScript
cd web && npx playwright install chromium && npm run test:e2e   # real-browser tests (needs python3)
```
