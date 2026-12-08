"""UpdateArtifact tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.shared.exceptions import McpError
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import WRITE_OUTPUT_ACTION
from fangorn.roots.platform.artifacts.app import app, tool_scope
from fangorn.roots.platform.artifacts.services.mime import DEFAULT_ARTIFACT_MIME_TYPE
from fangorn.roots.platform.artifacts.services.ownership import is_workspace_artifact


@app.tool(
    name="UpdateArtifact",
    description="""Update an existing artifact's content.

Overwrites the artifact content in S3 and updates workspace metadata.
Use this to refine, extend, or correct a previously created artifact.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=False,
    ),
)
async def update_artifact_tool(
    ctx: Context,
    artifact_id: str = Field(description="ID of the artifact to update"),
    content: str = Field(description="New artifact content"),
    title: str | None = Field(
        default=None,
        description="Updated title (keeps existing if omitted)",
    ),
) -> list:
    """Update an existing artifact's content."""
    async with tool_scope(ctx) as tc:
        logger.info(f"UpdateArtifact: {artifact_id}")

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

            # The bytes are overwritten in place, before Xylem re-registers
            # the record, so the grant to write this output has to be proven
            # first.
            if not await tc.has_dataset_grant(artifact_id, WRITE_OUTPUT_ACTION):
                tc.raise_error(
                    f"No write grant for artifact '{artifact_id}'",
                    ErrorCode.PERMISSION_DENIED,
                )

            effective_title = title or meta.get("title", "Untitled")
            document = meta.get("document") or {}
            mime_type = document.get("mime_type", DEFAULT_ARTIFACT_MIME_TYPE)
            language = document.get("language")

            return await tc.storage.persist_and_respond(
                workspace_id=tc.workspace_id,
                artifact_id=artifact_id,
                title=effective_title,
                content=content,
                description=f"Updated artifact: {effective_title}",
                summary=f"Updated artifact '{effective_title}'",
                mime_type=mime_type,
                language=language,
            )
        except McpError:
            raise
        except Exception as e:
            logger.exception(f"UpdateArtifact failed: {e}")
            tc.raise_error(f"UpdateArtifact failed: {e}", ErrorCode.INVOCATION_ERROR)
