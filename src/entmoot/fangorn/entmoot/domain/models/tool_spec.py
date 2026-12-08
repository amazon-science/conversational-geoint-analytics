"""Tool specification model for planner-executor architecture.

This model defines the metadata about tools that the Planner Agent uses
to make informed planning decisions without executing tools directly.
"""

from typing import Any

from pydantic import BaseModel, Field


class ToolSpecification(BaseModel):
    """Tool specification for planning.

    Contains metadata about a tool that enables the Planner Agent to
    understand tool capabilities and plan appropriate input mappings
    between steps.

    Attributes:
        qualified_name: Fully qualified tool name (format: server_id.tool_name)
        name: Short tool name
        description: Human-readable description of what the tool does
        input_schema: JSON Schema describing the tool's input parameters
        capabilities: List of capability tags (e.g., "geospatial", "query", "analysis")
        server_id: ID of the MCP server providing this tool
    """

    qualified_name: str = Field(
        description="Fully qualified tool name (server_id.tool_name)",
    )
    name: str = Field(
        description="Short tool name",
    )
    description: str = Field(
        description="Human-readable description of what the tool does",
    )
    input_schema: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema describing input parameters",
    )
    output_schema: dict[str, Any] | None = Field(
        default=None,
        description="JSON Schema describing tool output (MCP outputSchema)",
    )
    capabilities: list[str] = Field(
        default_factory=list,
        description="Capability tags (e.g., 'geospatial', 'query', 'analysis')",
    )
    server_id: str = Field(
        description="ID of the MCP server providing this tool",
    )


__all__ = [
    "ToolSpecification",
]
