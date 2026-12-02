"""Health endpoints for container orchestration probes."""

import asyncio
from logging import getLogger

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from tortoise import BaseDBAsyncClient, connections

logger = getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"], include_in_schema=False)

# keep below the probe timeout, so a slow database results in 503 instead of a probe timeout
DB_CHECK_TIMEOUT = 2.0


def _db_connection() -> BaseDBAsyncClient:
    return connections.get("default")


@router.get("/live")
async def health_live() -> JSONResponse:
    # no external dependencies: only fails if the process cannot serve requests at all
    return JSONResponse({"status": "ok"})


@router.get("/ready")
async def health_ready() -> JSONResponse:
    try:
        await asyncio.wait_for(_db_connection().execute_query("SELECT 1"), timeout=DB_CHECK_TIMEOUT)
    except Exception as e:
        logger.warning(f"Readiness check failed: database not available ({type(e).__name__})")
        return JSONResponse({"status": "unavailable", "database": "error"}, status_code=503)
    return JSONResponse({"status": "ok", "database": "ok"})
