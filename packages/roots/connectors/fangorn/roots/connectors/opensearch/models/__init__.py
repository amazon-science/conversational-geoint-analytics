"""Models for the generic OpenSearch connector."""

from fangorn.roots.connectors.opensearch.models.exceptions import (
    OpenSearchAPIError,
    OpenSearchAuthError,
    OpenSearchError,
    OpenSearchNetworkError,
    OpenSearchQueryError,
)

__all__ = [
    "OpenSearchAPIError",
    "OpenSearchAuthError",
    "OpenSearchError",
    "OpenSearchNetworkError",
    "OpenSearchQueryError",
]
