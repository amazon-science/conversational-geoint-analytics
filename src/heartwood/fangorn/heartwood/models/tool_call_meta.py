"""Tool call metadata for lineage tracking.

This module defines the ToolCallMeta model that carries full lineage
information for a single tool invocation, from Warden session through
Entmoot orchestration to the specific LLM tool call.
"""

from typing import Any

from pydantic import BaseModel, Field

# Key used in MCP _meta.client for tool call metadata
MCP_CLIENT_KEY = "tool_call"


class ToolCallMeta(BaseModel):
    """Metadata for a single tool invocation with full lineage.

    This model is passed through the MCP protocol's _meta.client field,
    providing complete provenance for any tool invocation. Workers use
    tool_call_id as the dataset identifier, enabling traceability from
    dataset back to the exact LLM decision that created it.

    Lineage hierarchy:
        execution_id (Warden session)
          → agent_id / plan_id (Entmoot orchestration)
            → step_id / tool_call_id (individual invocation)

    Example:
        ```python
        meta = ToolCallMeta(
            execution_id="exec-abc123",
            workspace_id="ws-456",
            tool_call_id="toolu_01ABC",
            tool_name="roots-esri.QueryFeatures",
        )

        # Pass to MCP call_tool
        result = await session.call_tool(
            name=tool_name,
            arguments=args,
            meta=meta.to_mcp_meta(),
        )

        # Worker reads it back
        tool_meta = ToolCallMeta.from_mcp_context(ctx)
        if tool_meta:
            dataset_id = tool_meta.tool_call_id
        ```
    """

    execution_id: str = Field(
        description="Warden-minted execution ID for audit trail",
    )
    workspace_id: str = Field(
        description="Workspace scope for data isolation",
    )

    tool_call_id: str = Field(
        description="LLM-generated tool use ID (e.g., Bedrock toolUseId)",
    )
    tool_name: str = Field(
        description="Qualified tool name (server_id.tool_name)",
    )

    # Plan context (optional, set by Entmoot planner)
    agent_id: str | None = Field(
        default=None,
        description="Agent executing the plan",
    )
    plan_id: str | None = Field(
        default=None,
        description="Entmoot plan this invocation belongs to",
    )
    step_id: str | None = Field(
        default=None,
        description="Step within the plan",
    )

    def to_mcp_meta(self) -> dict[str, Any]:
        """Serialize to MCP _meta format for call_tool.

        Returns:
            Dict suitable for session.call_tool(meta=...) with structure:
            {"client": {"tool_call": {...}}}
        """
        return {"client": {MCP_CLIENT_KEY: self.model_dump()}}

    @classmethod
    def from_client_meta(cls, client_meta: dict[str, Any]) -> "ToolCallMeta | None":
        """Deserialize from MCP client metadata.

        Args:
            client_meta: The client dict from _meta.client (via read_client_ctx)

        Returns:
            ToolCallMeta if valid data present, None otherwise
        """
        tool_call_data = client_meta.get(MCP_CLIENT_KEY)
        if not tool_call_data or not isinstance(tool_call_data, dict):
            return None

        try:
            return cls.model_validate(tool_call_data)
        except Exception:
            return None


__all__ = ["ToolCallMeta", "MCP_CLIENT_KEY"]
