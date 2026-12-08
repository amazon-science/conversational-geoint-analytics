"""Structured error codes for cross-service error classification.

This module defines the ErrorCode enum used throughout the Fangorn platform
to enable reliable error classification without fragile string matching, and
EndpointNotReadyCause, the same for why a serving endpoint is not ready.

Error codes are organized into categories:
- Data availability: Issues with data access or existence
- Schema/query: Problems with data structure or query execution
- Tool/capability: Issues with tool or server availability
- Transient: Temporary failures that may succeed on retry
- Auth: Authentication and authorization failures
- Session: Permanent failures of the conversation session itself
- Unknown: Unclassified errors
"""

from enum import StrEnum


class ErrorCode(StrEnum):
    """Structured error codes for Fangorn platform.

    These codes provide a stable contract between services for error
    classification, replacing fragile string matching on error messages.
    """

    # Data availability - escalate to planner for alternative approaches
    DATA_UNAVAILABLE = "DATA_UNAVAILABLE"
    """Data exists but cannot be accessed or retrieved."""

    DATASET_NOT_FOUND = "DATASET_NOT_FOUND"
    """Requested dataset does not exist in the catalogue."""

    DATASET_EMPTY = "DATASET_EMPTY"
    """Dataset exists but contains no data."""

    # Schema/query - escalate to planner for query reformulation
    SCHEMA_MISMATCH = "SCHEMA_MISMATCH"
    """Query references columns or types that don't match the schema."""

    QUERY_ERROR = "QUERY_ERROR"
    """Query execution failed due to syntax or semantic errors."""

    VALIDATION_ERROR = "VALIDATION_ERROR"
    """Tool input failed validation — the caller must correct the argument.

    Distinct from QUERY_ERROR (the query ran and failed) and INVOCATION_ERROR
    (the call itself broke): the tool never executed because an argument was
    unacceptable, so retrying unchanged cannot succeed.
    """

    UPSTREAM_TOO_LARGE = "UPSTREAM_TOO_LARGE"
    """An external service returned more data than a connector will hold.

    Raised when a single feature exceeds a connector's relaxed per-page byte
    cap, so it cannot be fetched however small the page. Retrying unchanged
    cannot succeed; the caller must narrow the query (location or filter).
    """

    # Tool/capability - escalate to planner for alternative tools
    TOOL_NOT_FOUND = "TOOL_NOT_FOUND"
    """Requested tool does not exist on any registered server."""

    SERVER_NOT_FOUND = "SERVER_NOT_FOUND"
    """Requested MCP server is not registered."""

    SERVER_UNREACHABLE = "SERVER_UNREACHABLE"
    """MCP server is registered but cannot be contacted."""

    CAPABILITY_UNAVAILABLE = "CAPABILITY_UNAVAILABLE"
    """Required capability is not available on the target server."""

    CAPABILITY_INPUT_ERROR = "CAPABILITY_INPUT_ERROR"
    """A capability rejected its input; the caller must change the arguments."""

    CAPABILITY_MODEL_ERROR = "CAPABILITY_MODEL_ERROR"
    """A capability's model server failed while handling a valid request."""

    CAPABILITY_TIMEOUT = "CAPABILITY_TIMEOUT"
    """A capability's model server accepted the request but did not answer in time."""

    INVOCATION_ERROR = "INVOCATION_ERROR"
    """Tool invocation failed during execution."""

    TRAINING_JOB_NOT_FOUND = "TRAINING_JOB_NOT_FOUND"
    """A training Job does not exist: it expired, was cancelled or was removed."""

    CAPABILITY_NOT_EVALUABLE = "CAPABILITY_NOT_EVALUABLE"
    """A candidate version was refused because it could never be evaluated.

    Its interface takes something other than a row of values, so it cannot be
    scored on holdout rows, and publishing needs that score. Nothing was
    recorded; the endpoint can be registered directly instead.
    """

    ENDPOINT_IN_USE = "ENDPOINT_IN_USE"
    """A serving endpoint a capability uses was not deleted.

    Deleting it would leave the capability unable to answer. The capability has
    to go first, and DeleteCapability removes both.
    """

    # Transient - retry with backoff
    TIMEOUT = "TIMEOUT"
    """Operation timed out waiting for response."""

    CAPABILITY_NOT_READY = "CAPABILITY_NOT_READY"
    """A capability's model server was not available to serve the request."""

    RATE_LIMITED = "RATE_LIMITED"
    """Request was rejected due to rate limiting (HTTP 429)."""

    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    """Service is temporarily unavailable (HTTP 503)."""

    CONNECTION_ERROR = "CONNECTION_ERROR"
    """Network connection failed or was reset."""

    # Auth - escalate immediately
    AUTH_REQUIRED = "AUTH_REQUIRED"
    """Operation requires authentication but none was provided."""

    AUTH_INVALID = "AUTH_INVALID"
    """Authentication token is malformed or signature verification failed."""

    AUTH_EXPIRED = "AUTH_EXPIRED"
    """Authentication token has expired."""

    PERMISSION_DENIED = "PERMISSION_DENIED"
    """Authenticated user lacks permission for this operation."""

    SCOPE_NOT_GRANTED = "SCOPE_NOT_GRANTED"
    """The token's scopes do not grant the action, whatever the principal's role."""

    WORKSPACE_ACCESS_DENIED = "WORKSPACE_ACCESS_DENIED"
    """User lacks access to the requested workspace."""

    WORKSPACE_REQUIRED = "WORKSPACE_REQUIRED"
    """An identity token named no workspace; the caller must send one."""

    # Session - do not retry; the session cannot serve further turns
    SESSION_UNRECOVERABLE = "SESSION_UNRECOVERABLE"
    """The conversation session cannot serve further turns.

    The failure is a property of the session, not of the turn that surfaced it,
    so retrying in the same session re-raises indefinitely. Clients must offer a
    new session rather than a retry.

    Deliberately NOT ``SERVICE_UNAVAILABLE``: that code is classified transient
    (see ``_TRANSIENT_ERROR_CODES`` in ``fangorn.warden.client.client``) and instructs
    callers to retry with backoff, which can never succeed here.
    """

    # Unknown - escalate after retries exhausted
    UNKNOWN = "UNKNOWN"
    """Error could not be classified into a known category."""


RETRYABLE_ERROR_CODES: frozenset[ErrorCode] = frozenset({
    ErrorCode.TIMEOUT,
    ErrorCode.CAPABILITY_TIMEOUT,
    ErrorCode.RATE_LIMITED,
    ErrorCode.SERVICE_UNAVAILABLE,
    ErrorCode.SERVER_UNREACHABLE,
    ErrorCode.CONNECTION_ERROR,
})
"""Codes that name a transient condition: repeating the identical call can succeed."""

NON_RETRYABLE_ERROR_CODES: frozenset[ErrorCode] = frozenset({
    ErrorCode.DATASET_NOT_FOUND,
    ErrorCode.DATASET_EMPTY,
    ErrorCode.SCHEMA_MISMATCH,
    ErrorCode.QUERY_ERROR,
    ErrorCode.VALIDATION_ERROR,
    ErrorCode.UPSTREAM_TOO_LARGE,
    ErrorCode.TOOL_NOT_FOUND,
    ErrorCode.SERVER_NOT_FOUND,
    ErrorCode.CAPABILITY_UNAVAILABLE,
    ErrorCode.CAPABILITY_INPUT_ERROR,
    ErrorCode.TRAINING_JOB_NOT_FOUND,
    ErrorCode.ENDPOINT_IN_USE,
    ErrorCode.AUTH_REQUIRED,
    ErrorCode.AUTH_INVALID,
    ErrorCode.AUTH_EXPIRED,
    ErrorCode.PERMISSION_DENIED,
    ErrorCode.WORKSPACE_ACCESS_DENIED,
    ErrorCode.WORKSPACE_REQUIRED,
    ErrorCode.SESSION_UNRECOVERABLE,
})
"""Codes that name a cause only a different call can fix (bad input, missing thing, no access).

Every code in neither set is a catch-all (``INVOCATION_ERROR``, ``UNKNOWN``) or
ambiguous (``DATA_UNAVAILABLE``, ``CAPABILITY_NOT_READY``, ``CAPABILITY_MODEL_ERROR``):
the same code covers an upstream 502 that a retry fixes and a bug that it
cannot, so no claim is made about them.
"""


def is_retryable(error_code: str | ErrorCode | None) -> bool | None:
    """Whether retrying the identical call can help, when the code says so.

    Args:
        error_code: An ``ErrorCode`` or its string value; anything else is unknown.

    Returns:
        True for a transient code, False for a code that needs a different call,
        None for a catch-all, ambiguous or unrecognised code (no claim).
    """
    try:
        code = ErrorCode(error_code) if error_code else None
    except ValueError:
        return None
    if code in RETRYABLE_ERROR_CODES:
        return True
    if code in NON_RETRYABLE_ERROR_CODES:
        return False
    return None


class EndpointNotReadyCause(StrEnum):
    """Why a serving endpoint is not ready, read off its predictor pods.

    roots-mlops-kserve reports it and entmoot's build runner decides on it, so both
    import it rather than repeat its values. Only ``CRASHED`` means the deployed
    code ran and failed; the others say nothing against the code.
    """

    UNSCHEDULED = "unscheduled"
    """No predictor pod is on a node, so no code has run."""

    CRASHED = "crashed"
    """A predictor container exited or restarted: the code ran and failed."""

    STARTING = "starting"
    """Neither yet, such as an image still pulling or an artifact downloading."""
