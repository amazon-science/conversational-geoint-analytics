"""Heartwood - Core infrastructure for Fangorn platform.

Heartwood provides shared infrastructure for the Fangorn agentic ML engineering
platform including configuration management, logging, MCP framework, and domain models.

Package Structure:
    - models/: Domain models (Session, Client, Tool, etc.)
    - exceptions/: Exception hierarchy
    - enums/: Type enumerations
    - config/: Configuration management
    - logging/: Structured logging (Loguru)
    - mcp/: MCP server framework
    - duckdb/: Shared DuckDB pool
    - utils/: Pure utilities (naming, encoding)
"""

__version__ = "0.0.0"

from fangorn.heartwood.enums import (
    CapabilityKind,
    MessageRole,
    SessionStatus,
)
from fangorn.heartwood.exceptions import (
    AlreadyExistsError,
    ConfigurationError,
    DatasetFormatError,
    DatasetNotFoundError,
    DependencyError,
    FangornError,
    NotFoundError,
    ObjectAlreadyExistsError,
    ObjectNotFoundError,
    PermissionError,
    QueryError,
    QueryTimeoutError,
    ReferenceResolutionError,
    SessionAlreadyExistsError,
    SessionError,
    SessionExpiredError,
    SessionInvalidStateError,
    SessionNotFoundError,
    StorageError,
    TimeoutError,
    ToolExecutionError,
    ToolNotFoundError,
    ToolSchemaError,
    ToolTimeoutError,
    ToolValidationError,
    ValidationError,
)
from fangorn.heartwood.models import (
    BaseJobPayload,
    ClientInfo,
    DatasetLocation,
    DatasetMetadata,
    HealthStatus,
    Message,
    ServerRegistration,
    Session,
    ToolAnnotations,
    ToolContent,
    ToolContentType,
    ToolDefinition,
    ToolInvocationResult,
    ToolSearchResult,
    TransportType,
    Workspace,
)
from fangorn.heartwood.utils import (
    HEADER_EXECUTION_ID,
    HEADER_WORKSPACE_ID,
    PlatformRole,
    PrincipalType,
    RequestContext,
    decode_qualified_name,
    encode_qualified_name,
    qualified_name_to_python_identifier,
    validate_server_id,
    validate_tool_name,
)

__all__ = [
    # Version
    "__version__",
    # Enums
    "CapabilityKind",
    "MessageRole",
    "SessionStatus",
    # Exceptions
    "AlreadyExistsError",
    "ConfigurationError",
    "DatasetFormatError",
    "DatasetNotFoundError",
    "DependencyError",
    "FangornError",
    "NotFoundError",
    "ObjectAlreadyExistsError",
    "ObjectNotFoundError",
    "PermissionError",
    "QueryError",
    "QueryTimeoutError",
    "ReferenceResolutionError",
    "SessionAlreadyExistsError",
    "SessionError",
    "SessionExpiredError",
    "SessionInvalidStateError",
    "SessionNotFoundError",
    "StorageError",
    "TimeoutError",
    "ToolExecutionError",
    "ToolNotFoundError",
    "ToolSchemaError",
    "ToolTimeoutError",
    "ToolValidationError",
    "ValidationError",
    # Constants
    "HEADER_EXECUTION_ID",
    "HEADER_WORKSPACE_ID",
    # Context
    "PrincipalType",
    "PlatformRole",
    "RequestContext",
    # Models
    "BaseJobPayload",
    "ClientInfo",
    "DatasetLocation",
    "DatasetMetadata",
    "HealthStatus",
    "Message",
    "ServerRegistration",
    "Session",
    "ToolAnnotations",
    "ToolContent",
    "ToolContentType",
    "ToolDefinition",
    "ToolInvocationResult",
    "ToolSearchResult",
    "TransportType",
    "Workspace",
    # Naming
    "decode_qualified_name",
    "encode_qualified_name",
    "qualified_name_to_python_identifier",
    "validate_server_id",
    "validate_tool_name",
]
