"""Storage-related exceptions."""

from fangorn.heartwood.observability.logger import logger

from .base import FangornError, NotFoundError
from .codes import ErrorCode

SCOPED_STORAGE_UNAVAILABLE_MESSAGE = "Workspace storage is temporarily unavailable"
"""What a caller sees when workspace read credentials can't be issued."""


class StorageError(FangornError):
    """Base exception for storage-related errors."""

    pass


class ObjectNotFoundError(NotFoundError):
    """Raised when an object is not found in storage."""

    pass


class ObjectAlreadyExistsError(FangornError):
    """Raised when attempting to create an object that already exists."""

    pass


class DatasetNotFoundError(NotFoundError):
    """Raised when a dataset is not found."""

    pass


class DatasetFormatError(FangornError):
    """Raised when there's an error with dataset format."""

    pass


class QueryError(FangornError):
    """Raised when a query fails."""

    pass


class QueryTimeoutError(FangornError):
    """Raised when a query times out."""

    pass


class ReferenceResolutionError(FangornError):
    """Raised when a reference cannot be resolved."""

    pass


class ScopedStorageUnavailableError(StorageError):
    """Workspace data can't be read: its scoped read credentials weren't issued.

    Raised fail-closed when ``FANGORN_STORAGE_SCOPED_CREDENTIALS`` is on and a
    read has no workspace, no reader role, or STS refuses. The message is fixed
    so a caller never learns why (a role ARN, an STS error); the reason is
    logged here, where it is raised. The code is ``SERVICE_UNAVAILABLE`` because
    the usual cause, STS refusing or throttling, clears on retry.
    """

    error_code = ErrorCode.SERVICE_UNAVAILABLE

    def __init__(self, reason: str) -> None:
        """Log ``reason`` and raise with the fixed message.

        Args:
            reason: Why credentials weren't issued. Logged, never shown.
        """
        logger.warning("Workspace storage credentials unavailable", reason=reason)
        super().__init__(SCOPED_STORAGE_UNAVAILABLE_MESSAGE)
