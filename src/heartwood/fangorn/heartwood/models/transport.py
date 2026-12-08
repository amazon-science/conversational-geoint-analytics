"""Transport layer metadata models."""

from typing import Any, TypedDict

from pydantic import BaseModel

from .client import ClientInfo


class FangornTransportMetadata(BaseModel):
    """Metadata for Fangorn MCP transport layer.

    This model captures client and session information passed through
    the MCP transport layer for request tracking and context.

    Attributes:
        client_session_id: Unique identifier for the client session
        client_thread_id: Thread identifier for the client
        client_info: Information about the client making the request
    """

    client_session_id: str
    """Unique identifier for the client session."""

    client_thread_id: str
    """Thread identifier for the client."""

    client_info: ClientInfo
    """Information about the client making the request."""

    metadata: dict[str, Any] | None = None
    """Additional transport metadata."""


class FangornMetadata(TypedDict, total=False):
    """Metadata for Fangorn client requests.

    This TypedDict maintains backward compatibility with existing code
    that uses dictionary-style access for metadata.

    Note: Consider migrating to FangornTransportMetadata for type safety.
    """

    client_session_id: str
    """Unique identifier for the client session."""

    client_thread_id: str
    """Thread identifier for the client."""

    client_info: dict[str, Any]
    """Client information as a dictionary."""

    tool_call: dict[str, Any]
    """Information about the tool being called."""
