"""Tool domain models for MCP tool definitions and annotations.

This module provides the core tool models used throughout the Fangorn platform.
These models follow the MCP 2025-11-25 specification for tool metadata.
"""

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, computed_field

from fangorn.heartwood.utils import encode_qualified_name


class ToolAnnotations(BaseModel):
    """MCP semantic hints for tool behavior.

    These annotations help clients understand tool behavior without
    executing them. Based on MCP 2025-11-25 specification.

    Attributes:
        read_only_hint: If True, the tool does not modify its environment.
        destructive_hint: If True, the tool may perform destructive updates.
        idempotent_hint: If True, calling repeatedly with same args has no additional effect.
        open_world_hint: If True, the tool interacts with external entities.
    """

    model_config = ConfigDict(populate_by_name=True)

    read_only_hint: bool = Field(
        default=False,
        alias="readOnlyHint",
        description="If True, the tool does not modify its environment.",
    )
    destructive_hint: bool = Field(
        default=True,
        alias="destructiveHint",
        description="If True, the tool may perform destructive updates.",
    )
    idempotent_hint: bool = Field(
        default=False,
        alias="idempotentHint",
        description="If True, calling repeatedly with same args has no additional effect.",
    )
    open_world_hint: bool = Field(
        default=True,
        alias="openWorldHint",
        description="If True, the tool interacts with external entities.",
    )

    def to_capabilities(self) -> list[str]:
        """Derive searchable capability tags from annotation hints.

        Converts boolean annotation hints into human-readable capability
        strings for search and filtering.

        Returns:
            List of capability strings derived from annotations.
        """
        capabilities = []
        if self.read_only_hint:
            capabilities.append("read-only")
        if not self.destructive_hint:
            capabilities.append("safe")
        if self.idempotent_hint:
            capabilities.append("idempotent")
        return capabilities


class ToolOverride(BaseModel):
    """An operator's curated changes to one introspected tool definition.

    Tool definitions are *observed state*: Xylem re-reads them from the MCP
    server on every refresh and heartbeat re-introspection, replacing whatever
    was stored. An override is *desired state*, kept apart from those fields so
    it survives that replacement (``mcp_tools.override_definition``). Upstream
    stays the source of truth for which tools exist; the platform owns what is
    exposed.

    ``None`` means "not overridden" and is distinct from a value that happens to
    be empty: ``description=None`` keeps the server's description, while
    ``description=""`` deliberately blanks it. So this is not a
    ``ToolDefinition`` with optional fields — the two carry different meaning
    for the same absence.

    This is curation, not authorization. ``hidden`` withholds a tool from every
    agent that could otherwise reach it; it cannot express "hidden from this
    principal". Per-principal tool grants belong to Warden (PDR-001, tool
    access).

    Attributes:
        hidden: Withhold the tool from agent-facing discovery and invocation.
        title: Replacement display title.
        description: Replacement description — the field most worth curating,
            since it is what an LLM reads to decide whether to call the tool.
        input_schema: Replacement JSON Schema, e.g. to narrow an over-permissive
            parameter.
        capabilities: Replacement capability tags.
        updated_by: Principal that last wrote this override.
        updated_at: When it was last written.
    """

    hidden: bool = Field(
        default=False,
        description="Withhold the tool from agent-facing discovery",
    )
    title: str | None = Field(default=None, description="Replacement title")
    description: str | None = Field(default=None, description="Replacement description")
    input_schema: dict | None = Field(
        default=None, description="Replacement JSON Schema for parameters"
    )
    capabilities: list[str] | None = Field(
        default=None, description="Replacement capability tags"
    )
    updated_by: str | None = Field(
        default=None, description="Principal that last wrote this override"
    )
    updated_at: datetime | None = Field(
        default=None, description="When the override was last written"
    )

    def is_empty(self) -> bool:
        """Return True if this override would change nothing.

        Provenance (``updated_by`` / ``updated_at``) is not a change. An
        override that only carries provenance should be stored as NULL rather
        than kept as a row that claims curation happened but alters nothing.
        """
        return (
            not self.hidden
            and self.title is None
            and self.description is None
            and self.input_schema is None
            and self.capabilities is None
        )


class ToolDefinition(BaseModel):
    """Indexed tool definition from an MCP server.

    Follows MCP 2025-11-25 specification with support for:
    - name: Programmatic identifier (used for tool calls)
    - title: Human-readable display name (for UI)
    - description: Hint for LLM understanding
    - annotations: Semantic behavior hints

    Attributes:
        name: Tool name as exposed by MCP server.
        server_id: ID of the server providing this tool.
        title: Human-readable title for UI display.
        description: Tool description for LLM understanding.
        input_schema: JSON Schema for tool parameters.
        annotations: MCP semantic hints for tool behavior.
        capabilities: Capability tags.
        workspace_id: Optional workspace scope. ``None`` means globally
            visible to all workspaces (the default for roots servers).
            A non-``None`` value restricts discovery and invocation to
            callers in that workspace — used today by capability tools
            registered by ``roots-mlops-capabilities``.
        indexed_at: When the tool was indexed.
    """

    name: str = Field(description="Tool name as exposed by MCP server")
    server_id: str = Field(description="ID of the server providing this tool")
    title: str | None = Field(
        default=None,
        description="Human-readable title for UI display",
    )
    description: str = Field(
        default="",
        description="Tool description for LLM understanding",
    )
    input_schema: dict = Field(
        default_factory=dict,
        description="JSON Schema for tool parameters",
    )
    output_schema: dict | None = Field(
        default=None,
        description="JSON Schema for tool output (MCP outputSchema)",
    )
    annotations: ToolAnnotations | None = Field(
        default=None,
        description="MCP semantic hints for tool behavior",
    )
    capabilities: list[str] = Field(
        default_factory=list,
        description="Capability tags",
    )
    workspace_id: str | None = Field(
        default=None,
        description=(
            "Optional workspace scope. None = globally visible. "
            "A workspace id restricts discovery and invocation to callers "
            "in that workspace."
        ),
    )
    indexed_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="When the tool was indexed",
    )

    @computed_field
    @property
    def qualified_name(self) -> str:
        """Fully qualified tool name: server_id.tool_name."""
        return encode_qualified_name(self.server_id, self.name)

    def with_override(self, override: "ToolOverride | None") -> "ToolDefinition":
        """Return the effective definition: this one with ``override`` applied.

        The single place the two states are merged. Every read path that feeds an
        agent — REST facets, tool enumeration, lexical and semantic search, the
        MCP passthrough surface — must go through here, or the tool an agent
        sees will differ depending on which code path fetched it.

        ``name`` and ``server_id`` are deliberately not overridable: they are the
        tool's identity and the key Xylem routes an invocation by, so changing
        either would point the name at a different tool rather than curate this
        one.

        ``hidden`` is not applied here. Withholding a tool is the caller's
        decision — an admin facet must still render a hidden tool in order to
        un-hide it — so filtering stays with the caller that knows its audience.

        Args:
            override: Curated changes, or None for no override.

        Returns:
            A new ToolDefinition. ``self`` is left unmodified, so a cached
            introspected definition cannot be mutated by being merged.
        """
        if override is None:
            return self
        return self.model_copy(
            update={
                field: value
                for field, value in (
                    ("title", override.title),
                    ("description", override.description),
                    ("input_schema", override.input_schema),
                    ("capabilities", override.capabilities),
                )
                if value is not None
            }
        )
