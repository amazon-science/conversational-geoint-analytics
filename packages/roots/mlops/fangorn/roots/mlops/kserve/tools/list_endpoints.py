"""ListEndpoints tool."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.kserve.app import app, tool_scope
from fangorn.roots.mlops.kserve.services.formatting import format_endpoint_list

_READONLY = MCPToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


@app.tool(
    name="ListEndpoints",
    description=dedent("""
        List deployed model inference endpoints for this workspace.

        Returns all KServe InferenceServices with their status, model name,
        framework, and prediction URL. Only READY endpoints can be used
        for inference.
    """),
    annotations=_READONLY,
)
async def list_endpoints(ctx: Context) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        try:
            endpoints = await tc.kserve.list_endpoints(workspace_id=tc.workspace_id)
        except Exception as e:
            tc.raise_error(f"Failed to list endpoints: {e}", ErrorCode.CONNECTION_ERROR)

        if not endpoints:
            text = "No model endpoints deployed in this workspace."
        else:
            text = format_endpoint_list(endpoints)
        return [
            TextContent(
                type="text",
                text=text,
                annotations=Annotations(audience=["assistant"]),
            )
        ]
