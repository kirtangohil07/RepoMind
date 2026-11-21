"""RepoMind FastAPI application."""

from contextlib import asynccontextmanager

import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.database import engine, init_db
from app.deps import build_services
from app.middleware import AuthGate, ErrorGuard
from app.routers import app_config, auth, docs, health, repositories, reviews, webhooks
from repomind_common.config import get_settings
from repomind_common.errors import RepoMindError
from repomind_common.logging_utils import configure_logging
from repomind_common.queue import JobQueue

configure_logging(get_settings().log_level, "api")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    app.state.queue = JobQueue()
    app.state.services = build_services(app.state.queue, await app.state.queue.get_async_client())
    yield
    await app.state.queue.close()
    await engine.dispose()


app = FastAPI(
    title="RepoMind API",
    description="AI Codebase Intelligence & PR Review Platform",
    version="1.0.0",
    lifespan=lifespan,
)

# Registered before CORS so they run inside it and their 401/500 responses still carry CORS headers.
app.add_middleware(ErrorGuard)
app.add_middleware(AuthGate)

# CORS: only the configured web origins (CORS_ORIGINS, comma separated) may call the API with credentials.
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RepoMindError)
async def repomind_error_handler(_: Request, exc: RepoMindError) -> JSONResponse:
    """Typed errors -> structured JSON with a stable code and a user-facing message."""
    if exc.http_status >= 500:
        logger.error("%s: %s", exc.code, exc.message)
    headers = {"Retry-After": str(exc.details["retry_after"])} if exc.code == "rate_limited" and "retry_after" in exc.details else None
    return JSONResponse(status_code=exc.http_status, content={"error": exc.to_dict(), "detail": exc.message}, headers=headers)


@app.exception_handler(Exception)
async def unhandled_error_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error")
    return JSONResponse(status_code=500, content={
        "error": {"code": "internal_error", "message": "Something went wrong on our side. Please try again."},
        "detail": "Internal server error"})

app.include_router(health.router)
app.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
app.include_router(repositories.router, prefix="/api/repositories", tags=["repositories"])
app.include_router(app_config.router, prefix="/api/config", tags=["config"])
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(reviews.router, prefix="/api/reviews", tags=["reviews"])
app.include_router(docs.router, prefix="/api/docs", tags=["docs"])
