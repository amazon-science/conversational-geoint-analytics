"""Health check endpoint for Warden service."""

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger

router = APIRouter()

# Hard ceiling on the readiness DB check. The bound has to cover BOTH
# pool.acquire() (the wait for an available or new connection — this
# is the path that previously hung on RDS TLS handshakes) AND the
# fetchval. asyncpg's pool.acquire(timeout=...) bounds the entire
# acquire+create path atomically, replacing the prior pattern of
# wrapping only fetchval in asyncio.wait_for (which left acquire
# unbounded and caused 60s+ event-loop starvation when RDS Proxy
# transiently rejected SSL).
_READINESS_DB_TIMEOUT_S = 3.0


@router.get("/health")
async def health_check() -> dict:
    """Check service health.

    Returns:
        Health status with service name
    """
    return {"status": "healthy", "service": "warden"}


@router.get("/ready")
async def readiness_check(request: Request) -> JSONResponse:
    """Check service readiness (JWKS cache warmed and DB reachable).

    Liveness uses /health (always-200) so a slow dependency takes the
    pod out of Service rotation via 503 here but does NOT trigger a
    restart loop.
    """
    if not getattr(request.app.state, "jwks_ready", False):
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "service": "warden"},
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )

    pool = request.app.state.db_pool
    try:
        async with pool.acquire(timeout=_READINESS_DB_TIMEOUT_S) as conn:
            await conn.fetchval("SELECT 1")
    except (asyncio.TimeoutError, TimeoutError):
        logger.warning(
            f"Warden /ready: DB acquire/query exceeded {_READINESS_DB_TIMEOUT_S}s; "
            "marking unready (not failing liveness)."
        )
        return JSONResponse(
            status_code=503,
            content={"status": "db_slow", "service": "warden"},
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )
    except Exception as e:
        logger.warning(f"Warden /ready: DB unavailable: {e}")
        return JSONResponse(
            status_code=503,
            content={"status": "db_unavailable", "service": "warden"},
            headers={"Retry-After": str(TIMEOUTS.retry_after_transient)},
        )

    return JSONResponse(
        status_code=200,
        content={"status": "ready", "service": "warden"},
    )
