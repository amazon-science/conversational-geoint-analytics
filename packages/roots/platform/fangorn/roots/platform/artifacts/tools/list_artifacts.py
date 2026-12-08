"""ListArtifacts tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.platform.artifacts.app import app, tool_scope


@app.tool(
    name="ListArtifacts",
    description="""List all artifacts in the current workspace.

Returns a summary of all DOCUMENT objects created by this server,
including their IDs, titles, types, and sizes.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
    ),
)
async def list_artifacts_tool(ctx: Context) -> list:
    """List artifacts in the workspace."""
    async with tool_scope(ctx) as tc:
        logger.info("ListArtifacts")

        try:
            resp = await tc.xylem.client.get(
                "/api/v1/datasets",
                params={
                    "type": "DOCUMENT",
                    "source": "roots-platform-artifacts",
                },
                headers=tc.request_headers(),
            )
            resp.raise_for_status()
            data = resp.json()

            datasets = data.get("items", []) if isinstance(data, dict) else []
            if not datasets:
                return [
                    TextContent(
                        type="text",
                        text="No artifacts found in this workspace.",
                        annotations=Annotations(audience=["assistant"]),
                    ),
                ]

            lines = [f"Found {len(datasets)} artifact(s):\n"]
            for ds in datasets:
                doc = ds.get("document", {})
                mime = doc.get("mime_type", "unknown")
                title = ds.get("title", "Untitled")
                ds_id = ds.get("id", "?")
                size = ds.get("size", 0)
                lines.append(f"- **{title}** (id: {ds_id}, type: {mime}, {size} bytes)")

            return [
                TextContent(
                    type="text",
                    text="\n".join(lines),
                    annotations=Annotations(audience=["assistant"]),
                ),
            ]
        except Exception as e:
            logger.exception(f"ListArtifacts failed: {e}")
            tc.raise_error(f"ListArtifacts failed: {e}", ErrorCode.INVOCATION_ERROR)
