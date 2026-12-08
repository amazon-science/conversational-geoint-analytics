"""REST translation of a workspace storage read that cannot be credentialed.

With ``FANGORN_STORAGE_SCOPED_CREDENTIALS`` on, every read of workspace data
signs with that workspace's reader credentials. When they cannot be issued
(no reader role configured, STS refused) the read fails closed with
``ScopedStorageUnavailableError``. The caller gets a 503 with a fixed message:
the cause (role ARN, STS error) is for the logs, not the response.
"""

from __future__ import annotations

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse

from fangorn.heartwood.exceptions import (
    SCOPED_STORAGE_UNAVAILABLE_MESSAGE,
    ScopedStorageUnavailableError,
)
from fangorn.heartwood.logging import logger

__all__ = [
    "scoped_storage_unavailable_handler",
    "storage_unavailable",
]


def storage_unavailable(error: ScopedStorageUnavailableError) -> HTTPException:
    """The 503 a route raises when a workspace read cannot be credentialed.

    Args:
        error: The refusal; logged by type only, never echoed.

    Returns:
        An ``HTTPException`` with a generic detail.
    """
    logger.warning(
        "Workspace storage read refused: no scoped credentials",
        error_type=type(error).__name__,
    )
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=SCOPED_STORAGE_UNAVAILABLE_MESSAGE,
    )


async def scoped_storage_unavailable_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """App-wide handler for a refusal no route translated itself.

    Args:
        request: The failing request.
        exc: The ``ScopedStorageUnavailableError``.

    Returns:
        A 503 JSON response with a generic detail.
    """
    logger.warning(
        "Workspace storage read refused: no scoped credentials",
        path=request.url.path,
        error_type=type(exc).__name__,
    )
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": SCOPED_STORAGE_UNAVAILABLE_MESSAGE},
    )
