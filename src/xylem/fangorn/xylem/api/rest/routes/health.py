"""Health check endpoints."""

from fastapi import APIRouter, Depends, Response, status

from ..dependencies import get_datastore, get_duckdb_pool, get_gateway_service

router = APIRouter()


@router.get("/health")
async def health_check() -> dict[str, str]:
    """Basic health check endpoint.

    Returns:
        Health status with service name
    """
    return {"status": "healthy", "service": "xylem"}


@router.get(
    "/ready",
    dependencies=[
        Depends(get_datastore),
        Depends(get_duckdb_pool),
        Depends(get_gateway_service),
    ],
)
async def readiness_check() -> Response:
    """Readiness probe for Kubernetes.

    The datastore, DuckDB pool and gateway service must be initialized before
    accepting traffic — without the gateway, tool search and invocation return
    503. The dependencies enforce this: each answers 503 with a JSON ``detail``
    naming what is missing before this handler runs.

    Returns:
        200 once every dependency resolves.
    """
    return Response(content="Ready", status_code=status.HTTP_200_OK)
