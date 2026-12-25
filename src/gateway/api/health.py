"""Liveness and readiness probe endpoints."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse

from gateway import __version__

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def liveness(request: Request) -> dict[str, Any]:
    """Process liveness probe (zero external dependencies)."""
    settings = request.app.state.settings
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": __version__,
        "profile": settings.deploy_profile,
    }


@router.get("/ready")
async def readiness(request: Request) -> JSONResponse:
    """Readiness probe validating Redis and PostgreSQL connectivity."""
    db_manager = request.app.state.db
    redis_manager = request.app.state.redis
    settings = request.app.state.settings

    (db_ok, db_err), (redis_ok, redis_err) = await asyncio.gather(
        db_manager.ping(),
        redis_manager.ping(),
    )

    all_ready = db_ok and redis_ok
    payload: dict[str, Any] = {
        "status": "ready" if all_ready else "degraded",
        "service": settings.app_name,
        "version": __version__,
        "profile": settings.deploy_profile,
        "dependencies": {
            "postgres": {"status": "up" if db_ok else "down", "error": db_err},
            "redis": {"status": "up" if redis_ok else "down", "error": redis_err},
        },
    }
    return JSONResponse(
        status_code=status.HTTP_200_OK if all_ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        content=payload,
    )
