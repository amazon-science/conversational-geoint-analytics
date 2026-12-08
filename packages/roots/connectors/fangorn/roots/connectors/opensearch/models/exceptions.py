"""Exception types for the OpenSearch connector."""


class OpenSearchError(Exception):
    """Base exception for OpenSearch connector errors."""


class OpenSearchAuthError(OpenSearchError):
    """Authentication or authorization failure."""


class OpenSearchNetworkError(OpenSearchError):
    """Network or HTTP transport error."""

    def __init__(
        self,
        url: str = "",
        message: str = "",
        status_code: int | None = None,
    ):
        self.url = url
        self.status_code = status_code
        super().__init__(message or f"Network error: {url} (HTTP {status_code})")


class OpenSearchAPIError(OpenSearchError):
    """API returned an error response (4xx)."""

    def __init__(self, message: str = "", status_code: int | None = None):
        self.status_code = status_code
        super().__init__(message)


class OpenSearchQueryError(OpenSearchError):
    """Query syntax or validation error."""
