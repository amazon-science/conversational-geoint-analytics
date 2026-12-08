"""Core domain models for Fangorn.

This module exports all public domain models for the Fangorn platform.
All models use Pydantic BaseModel for validation and serialization.
"""

from .annotation import Annotation, AnnotationPatch
from .client import ClientInfo
from .dataset import (
    MAX_SAVE_PARQUET_BYTES,
    DatasetLocation,
    DatasetMetadata,
    DatasetStatusUpdate,
)
from .delegation import DelegatedRequestContext
from .dimensions import (
    CapabilityInfo,
    DimensionInfo,
    Dimensions,
    ImageryInfo,
    ImageryRepresentation,
    ModelInfo,
    SpatialInfo,
    TabularInfo,
    TemporalInfo,
    propagate_dimensions,
)
from .document import (
    CHUNK_BBOX_COLUMNS,
    CHUNK_BLOCK_TYPE_COLUMN,
    CHUNK_COLUMNS,
    CHUNK_DOCUMENT_ID_COLUMN,
    CHUNK_IDENTITY_COLUMN,
    CHUNK_PAGE_COLUMN,
    CHUNK_REQUIRED_COLUMNS,
    CHUNK_TEXT_COLUMN,
    TEXT_EXTRACTION_TRANSFORMATION,
    VIEWABLE_DOCUMENT_MIME_TYPES,
    BoundingBox,
    CitationResolution,
    RejectedCitation,
    ResolvedCitation,
)
from .gateway import (
    AuthStrategy,
    HealthStatus,
    ServerRegistration,
    ServerToolGroup,
    ToolContent,
    ToolContentType,
    ToolInvocationResult,
    ToolProgressEvent,
    ToolSearchResult,
    TransportType,
)
from .ingest import (
    INGEST_CURSOR_ARG,
    IngestCursor,
    InvalidCursorError,
)
from .job import BaseJobPayload
from .messages import Message
from .pagination import PaginatedResponse, PaginationParams
from .provenance import ObjectProvenance
from .session import Session
from .tool import ToolAnnotations, ToolDefinition, ToolOverride
from .tool_call import ToolCall
from .tool_call_meta import MCP_CLIENT_KEY, ToolCallMeta
from .transport import FangornMetadata, FangornTransportMetadata
from .truncation import CAP_TRUNCATION_NOTICE, cap_note
from .workspace import Workspace
from .xylem import CorrelationConfig, DuckDBConfig, XylemConfig, XylemServerConfig

__all__ = [
    # Job models
    "BaseJobPayload",
    # Connector ingest models
    "INGEST_CURSOR_ARG",
    "CAP_TRUNCATION_NOTICE",
    "cap_note",
    "IngestCursor",
    "InvalidCursorError",
    # Client models
    "ClientInfo",
    # Delegation models
    "DelegatedRequestContext",
    # Document models
    "CHUNK_BBOX_COLUMNS",
    "CHUNK_BLOCK_TYPE_COLUMN",
    "CHUNK_COLUMNS",
    "CHUNK_DOCUMENT_ID_COLUMN",
    "CHUNK_IDENTITY_COLUMN",
    "CHUNK_PAGE_COLUMN",
    "CHUNK_REQUIRED_COLUMNS",
    "CHUNK_TEXT_COLUMN",
    "TEXT_EXTRACTION_TRANSFORMATION",
    "VIEWABLE_DOCUMENT_MIME_TYPES",
    "BoundingBox",
    "CitationResolution",
    "RejectedCitation",
    "ResolvedCitation",
    # Dataset models
    "MAX_SAVE_PARQUET_BYTES",
    "DatasetLocation",
    "DatasetMetadata",
    "DatasetStatusUpdate",
    # Gateway models
    "AuthStrategy",
    "HealthStatus",
    "ServerRegistration",
    "ServerToolGroup",
    "ToolContent",
    "ToolContentType",
    "ToolInvocationResult",
    "ToolProgressEvent",
    "ToolSearchResult",
    "TransportType",
    # Message models
    "Message",
    # Pagination models
    "PaginatedResponse",
    "PaginationParams",
    # Session models
    "Session",
    # Tool models
    "MCP_CLIENT_KEY",
    "ToolAnnotations",
    "ToolCall",
    "ToolCallMeta",
    "ToolDefinition",
    "ToolOverride",
    # Transport models
    "FangornMetadata",
    "FangornTransportMetadata",
    # Workspace models
    "Annotation",
    "AnnotationPatch",
    "CapabilityInfo",
    "DimensionInfo",
    "Dimensions",
    "ModelInfo",
    "ObjectProvenance",
    "ImageryInfo",
    "ImageryRepresentation",
    "SpatialInfo",
    "TabularInfo",
    "TemporalInfo",
    "Workspace",
    "WorkspaceObject",
    "WorkspaceRef",
    "propagate_dimensions",
    # Xylem configuration models
    "CorrelationConfig",
    "DuckDBConfig",
    "XylemConfig",
    "XylemServerConfig",
]


def __getattr__(name: str):
    if name in ("WorkspaceObject", "WorkspaceRef"):
        from .workspace_object import WorkspaceObject, WorkspaceRef

        return {"WorkspaceObject": WorkspaceObject, "WorkspaceRef": WorkspaceRef}[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
