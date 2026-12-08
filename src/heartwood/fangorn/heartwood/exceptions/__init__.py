"""Core exceptions for Fangorn."""

from .auth import (
    AuthenticationExpiredError,
    AuthenticationInvalidError,
    AuthenticationRequiredError,
    AuthorizationError,
    DelegatedExecutionError,
    WardenThrottledError,
    WardenUnavailableError,
    WorkspaceAccessDeniedError,
    WorkspaceRequiredError,
)
from .base import (
    AlreadyExistsError,
    ConfigurationError,
    DependencyError,
    FangornError,
    NotFoundError,
    PermissionError,
    TimeoutError,
    ValidationError,
)
from .body import ErrorBody
from .codes import (
    NON_RETRYABLE_ERROR_CODES,
    RETRYABLE_ERROR_CODES,
    EndpointNotReadyCause,
    ErrorCode,
    is_retryable,
)
from .session import (
    MessageNotFoundError,
    SessionAlreadyExistsError,
    SessionError,
    SessionExpiredError,
    SessionInvalidStateError,
    SessionNotFoundError,
)
from .storage import (
    SCOPED_STORAGE_UNAVAILABLE_MESSAGE,
    DatasetFormatError,
    DatasetNotFoundError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    QueryError,
    QueryTimeoutError,
    ReferenceResolutionError,
    ScopedStorageUnavailableError,
    StorageError,
)
from .tools import (
    ToolExecutionError,
    ToolNotFoundError,
    ToolSchemaError,
    ToolTimeoutError,
    ToolValidationError,
)

__all__ = [
    "ErrorBody",
    "NON_RETRYABLE_ERROR_CODES",
    "RETRYABLE_ERROR_CODES",
    # Error codes
    "EndpointNotReadyCause",
    "ErrorCode",
    "is_retryable",
    # Base exceptions
    "FangornError",
    "ConfigurationError",
    "ValidationError",
    "NotFoundError",
    "AlreadyExistsError",
    "PermissionError",
    "TimeoutError",
    "DependencyError",
    # Auth exceptions
    "AuthorizationError",
    "AuthenticationRequiredError",
    "AuthenticationInvalidError",
    "AuthenticationExpiredError",
    "DelegatedExecutionError",
    "WorkspaceAccessDeniedError",
    "WorkspaceRequiredError",
    "WardenThrottledError",
    "WardenUnavailableError",
    # Session exceptions
    "SessionError",
    "SessionNotFoundError",
    "SessionAlreadyExistsError",
    "SessionExpiredError",
    "SessionInvalidStateError",
    "MessageNotFoundError",
    # Storage exceptions
    "StorageError",
    "ObjectNotFoundError",
    "ObjectAlreadyExistsError",
    "DatasetNotFoundError",
    "DatasetFormatError",
    "QueryError",
    "QueryTimeoutError",
    "ReferenceResolutionError",
    "SCOPED_STORAGE_UNAVAILABLE_MESSAGE",
    "ScopedStorageUnavailableError",
    # Tool exceptions
    "ToolNotFoundError",
    "ToolExecutionError",
    "ToolTimeoutError",
    "ToolValidationError",
    "ToolSchemaError",
]
