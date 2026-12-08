"""Health check endpoint for Entmoot service."""

from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health_check() -> dict:
    """Check service health.

    Returns:
        Health status with service name
    """
    return {"status": "healthy", "service": "entmoot"}
