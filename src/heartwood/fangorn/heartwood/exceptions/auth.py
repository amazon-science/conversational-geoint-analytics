"""Authorization exceptions for cross-service error propagation.

These exceptions are raised by the Warden client and MCP auth middleware.
They inherit from FangornError to participate in structured error classification.
"""

from fangorn.heartwood.exceptions.base import FangornError
from fangorn.heartwood.exceptions.codes import ErrorCode


class AuthorizationError(FangornError):
    """Base class for authorization failures.

    Raised when Warden denies an authorization request. Carries structured
    error_code for reliable classification by downstream services.

    Attributes:
        reason: Human-readable denial reason from Warden
        request_id: Warden request ID for audit trail
    """

    def __init__(
        self,
        reason: str,
        request_id: str = "",
        error_code: ErrorCode = ErrorCode.PERMISSION_DENIED,
    ):
        super().__init__(reason, error_code=error_code)
        self.reason = reason
        self.request_id = request_id


class AuthenticationRequiredError(AuthorizationError):
    """No authentication token was provided."""

    def __init__(self, reason: str = "Authentication required"):
        super().__init__(reason, error_code=ErrorCode.AUTH_REQUIRED)


class AuthenticationInvalidError(AuthorizationError):
    """Token is malformed or signature verification failed."""

    def __init__(self, reason: str = "Invalid authentication token"):
        super().__init__(reason, error_code=ErrorCode.AUTH_INVALID)


class AuthenticationExpiredError(AuthorizationError):
    """Token has expired."""

    def __init__(self, reason: str = "Authentication token expired"):
        super().__init__(reason, error_code=ErrorCode.AUTH_EXPIRED)


class WorkspaceAccessDeniedError(AuthorizationError):
    """User lacks access to the requested workspace."""

    def __init__(self, workspace_id: str, reason: str = ""):
        message = reason or f"Access denied to workspace: {workspace_id}"
        super().__init__(message, error_code=ErrorCode.WORKSPACE_ACCESS_DENIED)
        self.workspace_id = workspace_id


class WorkspaceRequiredError(AuthorizationError):
    """An identity token named no workspace (no ``X-Fangorn-Workspace``)."""

    def __init__(self, reason: str = ""):
        super().__init__(
            reason or "X-Fangorn-Workspace is required",
            error_code=ErrorCode.WORKSPACE_REQUIRED,
        )


class DelegatedExecutionError(AuthorizationError):
    """Operation requires an IdP token but execution is delegated.

    Raised when a roots server attempts an external service call that
    needs IdP authentication during a scheduled/delegated execution.
    The Warden execution token carried by delegated executions is only
    valid within the Fangorn platform.
    """

    def __init__(
        self, reason: str = "IdP token required but unavailable in delegated execution"
    ):
        super().__init__(reason, error_code=ErrorCode.PERMISSION_DENIED)


class WardenUnavailableError(FangornError):
    """Warden service is unreachable.

    This indicates a fail-closed scenario. Services should treat this
    as an authorization failure and deny access.
    """

    def __init__(self, message: str = "Warden service unavailable"):
        super().__init__(message, error_code=ErrorCode.SERVICE_UNAVAILABLE)


class WardenThrottledError(FangornError):
    """Warden is rate-limiting requests (HTTP 429).

    Callers should back off and retry after the indicated delay.
    """

    def __init__(
        self, message: str = "Warden rate limited", retry_after: float | None = None
    ):
        super().__init__(message, error_code=ErrorCode.RATE_LIMITED)
        self.retry_after = retry_after
