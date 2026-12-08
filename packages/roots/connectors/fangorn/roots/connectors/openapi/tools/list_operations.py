"""``ListOperations`` — introspection tool over the loaded OpenAPI spec.

Handy for the LLM to enumerate available operations without walking
the full MCP tool list, and useful during development to verify what
the connector picked up from a spec.
"""

from __future__ import annotations

import json

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations

from fangorn.roots.connectors.openapi.app import app, tool_scope
from fangorn.roots.connectors.openapi.spec.operation import Operation


@app.tool(
    name="ListOperations",
    description=(
        "List the OpenAPI operations this connector exposes as MCP tools. "
        "Returns one entry per operation with its tool name, HTTP method, "
        "path, summary, and tags."
    ),
    annotations=MCPToolAnnotations(readOnlyHint=True, idempotentHint=True),
)
async def list_operations(ctx: Context) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        operations: list[Operation] = app.state.operations
        payload = {
            "base_url": app.state.spec_base_url,
            "count": len(operations),
            "operations": [
                {
                    "tool": op.tool_name,
                    "method": op.method.upper(),
                    "path": op.path,
                    "summary": op.summary,
                    "tags": list(op.tags),
                }
                for op in operations
            ],
        }
        return tc.text_response(json.dumps(payload))
