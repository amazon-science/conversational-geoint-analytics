"""Shared error handling for Location tool handlers."""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.roots.geospatial.location.clients import LocationClient
    from fangorn.roots.geospatial.location.context import LocationToolContext

_RATE_LIMIT_CODES = frozenset({"ThrottlingException"})
_ACCESS_DENIED_CODES = frozenset({"AccessDeniedException"})
_INVALID_CODES = frozenset({"ValidationException", "InvalidParameterValueException"})


def require_location(tc: LocationToolContext) -> LocationClient:
    """Return the Location client, or fail if it did not initialise.

    Args:
        tc: The tool context.

    Returns:
        The initialised Location client.

    Raises:
        McpError: ``SERVICE_UNAVAILABLE`` when the lifespan could not build the
            client (``tc.location`` is None).
    """
    if tc.location is None:
        tc.raise_error("Location service is unavailable", ErrorCode.SERVICE_UNAVAILABLE)
    return tc.location


def translate_location_error(
    tc: LocationToolContext, e: Exception, operation: str
) -> NoReturn:
    """Map an Amazon Location error onto the platform ErrorCode taxonomy.

    Args:
        tc: The tool context.
        e: The exception raised while running the tool.
        operation: Tool name used in the error message.

    Raises:
        McpError: Always. An ``McpError`` raised inside the tool passes through
            unchanged; an AWS ``ClientError`` maps by its error code; anything
            else is ``INVOCATION_ERROR``.
    """
    if isinstance(e, McpError):
        raise e
    response = getattr(e, "response", None)
    if isinstance(response, dict) and "Error" in response:
        error_code = response["Error"].get("Code", "")
        logger.warning(
            f"{operation} failed with AWS {error_code or 'error'}: {e}",
            operation=operation,
            aws_error_code=error_code,
        )
        if error_code in _RATE_LIMIT_CODES:
            tc.raise_error(f"Rate limited: {e}", ErrorCode.RATE_LIMITED)
        elif error_code == "ResourceNotFoundException":
            tc.raise_error(
                f"Location index not found: {e}", ErrorCode.CAPABILITY_UNAVAILABLE
            )
        elif error_code in _ACCESS_DENIED_CODES:
            tc.raise_error(
                f"Location access denied: {e}", ErrorCode.CAPABILITY_UNAVAILABLE
            )
        elif error_code in _INVALID_CODES:
            tc.raise_error(f"Invalid parameters: {e}", ErrorCode.QUERY_ERROR)
        else:
            tc.raise_error(
                f"AWS Location Service error: {e}", ErrorCode.INVOCATION_ERROR
            )

    logger.exception(f"{operation} failed: {e}")
    tc.raise_error(f"{operation} failed: {e}", ErrorCode.INVOCATION_ERROR)
