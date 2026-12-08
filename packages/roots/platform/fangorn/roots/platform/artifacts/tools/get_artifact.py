"""GetArtifact tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.shared.exceptions import McpError
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.platform.artifacts.app import app, tool_scope
from fangorn.roots.platform.artifacts.services.mime import DEFAULT_ARTIFACT_MIME_TYPE
from fangorn.roots.platform.artifacts.services.ownership import is_workspace_artifact


@app.tool(
    name="GetArtifact",
    description="""Read an artifact's content by ID.

Returns the full content of a document artifact. Use this to inspect
or reference artifact content in your response.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
    ),
)
async def get_artifact_tool(
    ctx: Context,
    artifact_id: str = Field(description="ID of the artifact to read"),
) -> list:
    """Read artifact content from S3."""
    async with tool_scope(ctx) as tc:
        logger.info(f"GetArtifact: {artifact_id}")

        try:
            resp = await tc.xylem.client.get(
                f"/api/v1/datasets/{artifact_id}",
                headers=tc.request_headers(),
            )
            if resp.status_code == 404:
                tc.raise_error(
                    f"Artifact '{artifact_id}' not found",
                    ErrorCode.DATASET_NOT_FOUND,
                )
            resp.raise_for_status()
            meta = resp.json()
            if not is_workspace_artifact(meta, tc.workspace_id, tc.storage):
                tc.raise_error(
                    f"'{artifact_id}' is not an artifact in this workspace",
                    ErrorCode.PERMISSION_DENIED,
                )

            location = meta.get("location", "")
            if not location:
                tc.raise_error(
                    f"Artifact '{artifact_id}' has no content location",
                    ErrorCode.INVOCATION_ERROR,
                )

            content = await tc.storage.read_content(location, tc.workspace_id)
            title = meta.get("title", "Untitled")
            document = meta.get("document") or {}
            mime_type = document.get("mime_type", DEFAULT_ARTIFACT_MIME_TYPE)

            return [
                TextContent(
                    type="text",
                    text=f"Content of '{title}':\n\n{content}",
                    annotations=Annotations(audience=["assistant"]),
                ),
                TextContent(
                    type="text",
                    text=content,
                    annotations=Annotations(
                        audience=["user"],
                        mime_type=mime_type,
                    ),
                ),
            ]
        except McpError:
            raise
        except Exception as e:
            logger.exception(f"GetArtifact failed: {e}")
            tc.raise_error(f"GetArtifact failed: {e}", ErrorCode.INVOCATION_ERROR)
