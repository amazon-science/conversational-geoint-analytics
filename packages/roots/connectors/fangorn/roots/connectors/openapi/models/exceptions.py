"""Exception hierarchy for the OpenAPI connector."""

from __future__ import annotations

from fangorn.heartwood.exceptions import ErrorCode, FangornError


class OpenAPIError(FangornError):
    """Base class for OpenAPI connector errors."""

    error_code: ErrorCode = ErrorCode.INVOCATION_ERROR


class OpenAPISpecError(OpenAPIError):
    """The OpenAPI spec is malformed or unfetchable."""

    error_code: ErrorCode = ErrorCode.INVOCATION_ERROR


class OpenAPINetworkError(OpenAPIError):
    """Transport / HTTP-level failure calling an operation.

    ``error_code`` is derived from whether the upstream actually answered, so
    the handler can classify without re-deriving the rule:

    - ``429`` → ``RATE_LIMITED`` (transient, skip-worthy)
    - any other received status (5xx after retries) → ``SERVICE_UNAVAILABLE``
      (transient, skip-worthy)
    - **no status** (a transport failure — host-less/typo'd base URL,
      unresolvable host, proxy error) → ``INVOCATION_ERROR``. Such a call never
      reached the upstream and is as likely this connector's own misconfig as
      upstream flakiness, so it must stay a HARD error and never be classified
      transient. A genuine timeout is transient — see :class:`OpenAPITimeoutError`.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str | None = None,
        error_code: ErrorCode | None = None,
    ):
        if error_code is None:
            if status_code == 429:
                error_code = ErrorCode.RATE_LIMITED
            elif status_code is not None:
                error_code = ErrorCode.SERVICE_UNAVAILABLE
            else:
                error_code = ErrorCode.INVOCATION_ERROR
        super().__init__(message, error_code=error_code)
        self.status_code = status_code
        self.url = url


class OpenAPITimeoutError(OpenAPINetworkError):
    """Request timed out. Transient/skip-worthy even with no status code."""

    def __init__(self, message: str, *, url: str | None = None):
        super().__init__(message, url=url, error_code=ErrorCode.TIMEOUT)


class OpenAPIAuthError(OpenAPIError):
    """401 / 403 from the upstream API."""

    error_code: ErrorCode = ErrorCode.AUTH_REQUIRED
