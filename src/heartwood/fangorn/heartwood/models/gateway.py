"""Gateway data models for MCP server and tool management.

These models define the core structures for MCP server registration
and tool discovery used throughout the Fangorn platform.
"""

import json
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from .tool import ToolDefinition


class ToolProgressEvent(BaseModel):
    """Progress event emitted during tool execution.

    Reported by workers via ctx.report_progress() and forwarded
    through xylem's streaming invoke endpoint to entmoot.
    """

    progress: float = Field(description="Progress fraction 0.0-1.0")
    message: str | None = Field(default=None, description="Human-readable status")
    current_count: int | None = Field(
        default=None, description="Items processed so far"
    )
    expected_count: int | None = Field(default=None, description="Total items expected")


class TransportType(StrEnum):
    """Supported MCP transport protocols."""

    STDIO = "stdio"
    SSE = "sse"
    STREAMABLE_HTTP = "streamable-http"


class HealthStatus(StrEnum):
    """Server health states."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNREACHABLE = "unreachable"
    UNKNOWN = "unknown"


class AuthStrategy(StrEnum):
    """Who Fangorn authenticates as when calling an external MCP server,
    and how the channel is secured.

    Two dimensions are encoded:

    Identity (who the external server sees):
        SERVICE — Fangorn's system-level identity (NPE). Uses a shared
            credential (API key, bearer token) from auth_config. All Fangorn
            users appear as one principal to the external server.
        ON_BEHALF_OF_FORWARDED — Forwards the calling user's IdP JWT so the external
            server can apply per-user access control via the shared/sister
            IdP's JWKS. Requires a shared IdP between Fangorn and the target.

    Channel (how platform trust is established):
        Plain TLS (default) — standard HTTPS to the external server.
        mTLS — Fangorn presents a client certificate, proving platform
            identity at the transport layer before any token is sent.

    The four values combine these two dimensions:

        SERVICE              = system identity + plain TLS
        ON_BEHALF_OF_FORWARDED = per-user identity (forwarded JWT) + plain TLS
        MTLS_SERVICE         = system identity + mutual TLS (cert IS the auth)
        MTLS_ON_BEHALF_OF_FORWARDED = per-user identity + mutual TLS (cert for channel,
                               user assertion in a custom header)

    Future (not yet implemented):
        ON_BEHALF_OF_REMINTED — Fangorn mints a new JWT against a different
            IdP (cross-IdP token exchange). For when the external server's IdP
            is not the same as Fangorn's. See Phase 2 in trust-boundaries.md.
    """

    SERVICE = "service"
    ON_BEHALF_OF_FORWARDED = "on_behalf_of_forwarded"
    MTLS_ON_BEHALF_OF_FORWARDED = "mtls_on_behalf_of_forwarded"
    MTLS_SERVICE = "mtls_service"
    # ON_BEHALF_OF_REMINTED = "on_behalf_of_reminted"  # Phase 2: cross-IdP token exchange


class ServerToolGroup(StrEnum):
    """Structural classification of an MCP server on the discovery path.

    A server's tool group is the discriminator the SDK discovery layer filters
    on: ``data-layers`` marks an external data-source connector (behind
    ``data.sources``) and ``capabilities`` marks the ML capabilities server
    (behind the ``capabilities`` namespace). A server with no tool group
    (``None``) is globally visible — in-platform compute (analytics, spatial,
    location, …) rides along every group query and the SDK re-filters it out
    client-side.

    Defining the classifier once here — rather than as bare string literals
    hand-copied across the helm configmap, the xylem registry/SQL, the discovery
    wire projection, and the SDK — keeps every layer honest to one definition
    and rejects typos at the registration boundary. This is the *server-level*
    structural group; it is distinct from entmoot's advisory, per-agent
    ``ToolGroup`` (a documentation grouping of tools an agent may use, not an
    authorization or discovery boundary).

    Adding a real server group is a one-line change here that all consumers
    inherit. Discovery *filter* parameters stay plain ``str`` on purpose:
    filtering by an unknown group is a legitimate (empty) query, not an error.
    """

    DATA_LAYERS = "data-layers"
    CAPABILITIES = "capabilities"


#: ``ServerRegistration.metadata`` key holding why the server last failed to
#: answer. Cleared when it next answers.
LAST_ERROR_METADATA_KEY = "last_error"

#: Longest error text kept on a registration; it is shown to agents.
MAX_LAST_ERROR_LENGTH = 300


class ServerRegistration(BaseModel):
    """Registration details for an MCP server."""

    id: str = Field(description="Unique identifier for the server")
    name: str = Field(description="Human-readable server name")
    endpoint: str = Field(description="Server endpoint URL or command")
    transport: TransportType = Field(description="Transport protocol")
    tool_group: ServerToolGroup | None = Field(
        default=None,
        description="Structural tool group (see ServerToolGroup). None means "
        "globally accessible / in-platform compute.",
    )
    heartbeat_enabled: bool = Field(
        default=True, description="Enable periodic health/refresh"
    )
    heartbeat_interval_seconds: int = Field(
        default=60, description="Heartbeat interval"
    )
    auth_strategy: AuthStrategy = Field(
        default=AuthStrategy.SERVICE,
        description="Authentication strategy for outbound requests",
    )
    auth_config: dict | None = Field(
        default=None, description="Authentication configuration"
    )
    user_identity_header: str = Field(
        default="X-Fangorn-User-Identity",
        description="Header name for user identity assertion (mTLS passthrough)",
    )
    metadata: dict = Field(
        default_factory=dict, description="Additional server metadata"
    )
    registered_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="When the server was registered",
    )
    last_seen: datetime | None = Field(
        default=None, description="Last successful health check timestamp"
    )
    health_status: HealthStatus = Field(
        default=HealthStatus.UNKNOWN, description="Current health status"
    )
    consecutive_failures: int = Field(
        default=0, description="Number of consecutive health check failures"
    )

    @property
    def last_error(self) -> str | None:
        """Why the server last failed to answer, if that was recorded."""
        value = self.metadata.get(LAST_ERROR_METADATA_KEY)
        return value if isinstance(value, str) and value else None

    def record_error(self, error: object) -> None:
        """Remember why the server failed to answer (truncated).

        Health state changes go through ``mark_failed``; this alone is for
        rebuilding a registration from a payload that already carries the error.
        """
        self.metadata[LAST_ERROR_METADATA_KEY] = str(error)[:MAX_LAST_ERROR_LENGTH]

    def mark_reachable(self) -> None:
        """Record that the server answered: healthy, seen now, no error.

        The one place a server becomes healthy again, so ``health_status``,
        ``last_seen``, ``consecutive_failures`` and ``last_error`` never
        disagree.
        """
        self.health_status = HealthStatus.HEALTHY
        self.last_seen = datetime.now(timezone.utc)
        self.consecutive_failures = 0
        self.metadata.pop(LAST_ERROR_METADATA_KEY, None)

    def mark_failed(self, error: object, threshold: int) -> None:
        """Record a failure to reach the server, and why.

        DEGRADED until ``threshold`` consecutive failures, then UNREACHABLE.

        Args:
            error: What went wrong; kept (truncated) as ``last_error``.
            threshold: Consecutive failures at which the server is UNREACHABLE.
        """
        self.consecutive_failures += 1
        self.record_error(error)
        self.health_status = (
            HealthStatus.UNREACHABLE
            if self.consecutive_failures >= threshold
            else HealthStatus.DEGRADED
        )

    def is_visible_to_workspace(self, workspace_id: str | None) -> bool:
        """Whether a server with no tools to judge by may be named to a workspace.

        A server registered into a workspace (``default_workspace_id``) is that
        workspace's; a ``global`` one is everyone's. Mirrors how the registry
        stamps those keys onto the tools it introspects. ``None`` is the admin
        view, which sees every server.
        """
        if workspace_id is None or self.metadata.get("global"):
            return True
        owner = self.metadata.get("default_workspace_id")
        return owner is None or owner == workspace_id


class ToolSearchResult(BaseModel):
    """Search result for tool discovery."""

    tool: ToolDefinition = Field(description="The matched tool definition")
    server: ServerRegistration = Field(description="The server providing the tool")
    relevance_score: float = Field(
        default=1.0, ge=0.0, le=1.0, description="Search relevance score 0-1"
    )


class ToolContentType(StrEnum):
    """Types of content that can be returned from tool invocation."""

    TEXT = "text"
    IMAGE = "image"
    RESOURCE = "resource"


class ToolContent(BaseModel):
    """Content item from tool invocation.

    Represents a single piece of content returned by an MCP tool.
    Maps to MCP's TextContent, ImageContent, or EmbeddedResource.
    """

    type: ToolContentType = Field(description="Content type")
    text: str | None = Field(default=None, description="Text content (for type=text)")
    mime_type: str | None = Field(
        default=None, description="MIME type (for image/resource)"
    )
    data: str | None = Field(
        default=None, description="Base64 encoded data (for image/resource)"
    )
    uri: str | None = Field(default=None, description="Resource URI (for resource)")

    @classmethod
    def from_text(cls, text: str) -> "ToolContent":
        """Create text content."""
        return cls(type=ToolContentType.TEXT, text=text)

    @classmethod
    def from_mcp_content(cls, content: dict) -> "ToolContent":
        """Create from MCP content dict (model_dump() output).

        Args:
            content: Dict from MCP content object's model_dump()

        Returns:
            ToolContent instance
        """
        content_type = content.get("type", "text")
        if content_type == "text":
            return cls(type=ToolContentType.TEXT, text=content.get("text", ""))
        elif content_type == "image":
            return cls(
                type=ToolContentType.IMAGE,
                mime_type=content.get("mimeType"),
                data=content.get("data"),
            )
        elif content_type == "resource":
            resource = content.get("resource", {})
            return cls(
                type=ToolContentType.RESOURCE,
                uri=resource.get("uri"),
                mime_type=resource.get("mimeType"),
                text=resource.get("text"),
                data=resource.get("blob"),
            )
        return cls(type=ToolContentType.TEXT, text=str(content))

    def get_text(self) -> str:
        """Get text representation of content."""
        if self.type == ToolContentType.TEXT:
            return self.text or ""
        elif self.type == ToolContentType.IMAGE:
            return f"[Image: {self.mime_type}]"
        elif self.type == ToolContentType.RESOURCE:
            return self.text or f"[Resource: {self.uri}]"
        return ""


class ToolInvocationResult(BaseModel):
    """Result from gateway tool invocation.

    This is the shared contract between xylem gateway and entmoot
    for tool invocation responses.
    """

    content: list[ToolContent] = Field(
        default_factory=list, description="Content items from tool execution"
    )
    is_error: bool = Field(
        default=False, description="Whether the invocation resulted in an error"
    )
    error_message: str | None = Field(
        default=None,
        description="Human-readable error message (extracted from content when is_error=True)",
    )
    error_code: str | None = Field(
        default=None,
        description="Structured error code for classification (e.g., DATA_UNAVAILABLE, TIMEOUT). "
        "String type for JSON serialization across service boundaries.",
    )
    error_traceback: str | None = Field(
        default=None,
        description="Full stack trace for debugging (only on errors)",
    )
    datastore_ref: str | None = Field(
        default=None, description="Reference to persisted data if applicable"
    )
    persisted: bool = Field(
        default=False, description="Whether results were persisted to datastore"
    )
    artifact: dict | None = Field(
        default=None,
        description="Dataset artifact metadata when a dataset was created. "
        "Contains type, id, title, location, size, etc.",
    )
    data: list[dict[str, Any]] | None = Field(
        default=None,
        description="A tool's full result rows, when it returned them inline for "
        "the code-native SDK. Machine-facing: carried here rather than in "
        "`content`, so the rows never reach the model.",
    )

    def get_error_text(self) -> str:
        """Get error message for display/logging.

        Returns error_message if set, otherwise extracts from content.
        """
        if self.error_message:
            return self.error_message
        if self.is_error and self.content:
            return self.content[0].get_text()
        return "Unknown error"

    def get_text_content(self) -> str:
        """Get concatenated text from all content items."""
        return "\n".join(c.get_text() for c in self.content if c.get_text())

    def to_serializable(self) -> str | dict | list | None:
        """Convert result to serializable format for consumers.

        The payload is wrapped once, on the way out, so inline rows reach the
        consumer whatever shape it took — and a shape added later cannot drop
        them by forgetting to wrap.
        """
        return self._with_data(self._payload())

    def _payload(self) -> str | dict | list | None:
        """The serialized result itself, before inline rows are merged on.

        The gateway is responsible for setting flat WorkspaceRef dicts as
        artifacts; no unwrapping happens here.

        Returns:
        - Artifact dict if present
        - Parsed JSON if single text content is valid JSON
        - Single string if one text content item
        - Dict with "items" key if multiple text content items
        - None if no content
        """
        if self.artifact:
            return self.artifact

        texts = [c.get_text() for c in self.content if c.get_text()]

        if not texts:
            return None

        if len(texts) == 1:
            try:
                return json.loads(texts[0])
            except (json.JSONDecodeError, TypeError):
                return texts[0]

        return {"items": texts}

    def _with_data(self, payload: str | dict | list | None) -> str | dict | list | None:
        """Merge inline rows onto ``payload`` without mutating the source.

        Returns ``payload`` untouched when there are no rows: a tool whose single
        block is a JSON array serializes to that array, and consumers key off the
        shape (``_looks_empty`` exempts ``[]`` from the sandbox thrash guard,
        ``_compact_result`` reports a list's length on the tool-return event), so
        rewrapping it would change results for every tool that returns a bare
        list.

        With rows, only a dict can carry them alongside the payload. A producer
        that emits a DATA block also emits a DATASET block, so a non-dict payload
        does not arise in practice — it is still wrapped rather than returned
        bare, because dropping the rows silently is the worse failure.
        """
        if self.data is None:
            return payload
        if isinstance(payload, dict):
            return {**payload, "data": self.data}
        if payload is None:
            return {"data": self.data}
        return {"items": payload, "data": self.data}
