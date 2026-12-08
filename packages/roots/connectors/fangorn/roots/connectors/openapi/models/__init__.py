"""Exception and data models for the OpenAPI connector."""

from fangorn.roots.connectors.openapi.models.exceptions import (
    OpenAPIAuthError,
    OpenAPIError,
    OpenAPINetworkError,
    OpenAPISpecError,
    OpenAPITimeoutError,
)

__all__ = [
    "OpenAPIAuthError",
    "OpenAPIError",
    "OpenAPINetworkError",
    "OpenAPISpecError",
    "OpenAPITimeoutError",
]
