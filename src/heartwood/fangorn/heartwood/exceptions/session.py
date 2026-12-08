"""Session-related exceptions."""

from .base import FangornError, NotFoundError
from .codes import ErrorCode


class SessionError(FangornError):
    """Base exception for session-related errors."""

    pass


class SessionNotFoundError(NotFoundError):
    """Raised when a session is not found."""

    pass


class SessionAlreadyExistsError(FangornError):
    """Raised when attempting to create a session that already exists."""

    pass


class SessionExpiredError(FangornError):
    """Raised when a session has expired.

    Carries ``SESSION_UNRECOVERABLE`` by default: an expired session cannot
    serve further turns, so a client that retries in it loops forever. See
    :class:`SessionError`'s raise sites for the same contract.
    """

    error_code = ErrorCode.SESSION_UNRECOVERABLE


class SessionInvalidStateError(FangornError):
    """Raised when a session is in an invalid state for the operation.

    Carries ``SESSION_UNRECOVERABLE`` by default for the same reason as
    :class:`SessionExpiredError` — the state belongs to the session, so the
    next turn hits it too.
    """

    error_code = ErrorCode.SESSION_UNRECOVERABLE


class MessageNotFoundError(NotFoundError):
    """Raised when a message is not found."""

    pass
