"""Read-only server configuration for the UI (providers, limits, defaults). Never includes secrets."""

from fastapi import APIRouter, Request

from app.deps import rate_limit, services

router = APIRouter()


@router.get("")
async def get_config(request: Request):
    await rate_limit(request, "read", 300)
    return services(request).config()
