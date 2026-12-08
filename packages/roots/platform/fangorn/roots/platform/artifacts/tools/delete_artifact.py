"""DeleteArtifact tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.shared.exceptions import McpError
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.platform.artifacts.app import app, tool_scope
from fangorn.roots.platform.artifacts.services.ownership import is_workspace_artifact


@app.tool(
    name="DeleteArtifact",
    description="""Delete an artifact from the workspace.

Removes the artifact content from S3 and its metadata from the
workspace catalogue. This action cannot be undone.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def delete_artifact_tool(
    ctx: Context,
    artifact_id: str = Field(description="ID of the artifact to delete"),
) -> list:
    """Delete an artifact."""
    async with tool_scope(ctx) as tc:
        logger.info(f"DeleteArtifact: {artifact_id}")

        try:
            # Read metadata to get S3 location
            resp = await tc.xylem.client.get(
                f"/api/v1/datasets/{artifact_id}",
                headers=tc.request_headers(),
            )
            if resp.status_code == 404:
                return [
                    TextContent(
                        type="text",
                        text=f"Artifact '{artifact_id}' not found (may already be deleted).",
                        annotations=Annotations(audience=["assistant"]),
                    ),
                ]
            resp.raise_for_status()
            meta = resp.json()
            if not is_workspace_artifact(meta, tc.workspace_id, tc.storage):
                tc.raise_error(
                    f"'{artifact_id}' is not an artifact in this workspace",
                    ErrorCode.PERMISSION_DENIED,
                )

            # Xylem's DELETE is what enforces the write grant, so the bytes are
            # only removed once it has succeeded.
            del_resp = await tc.xylem.client.delete(
                f"/api/v1/datasets/{artifact_id}",
                headers=tc.request_headers(),
            )
            del_resp.raise_for_status()

            location = meta.get("location", "")
            if location:
                await tc.storage.delete_content(location, tc.workspace_id)

            title = meta.get("title", "Untitled")
            return [
                TextContent(
                    type="text",
                    text=f"Deleted artifact '{title}' ({artifact_id}).",
                    annotations=Annotations(audience=["assistant"]),
                ),
            ]
        except McpError:
            raise
        except Exception as e:
            logger.exception(f"DeleteArtifact failed: {e}")
            tc.raise_error(f"DeleteArtifact failed: {e}", ErrorCode.INVOCATION_ERROR)
