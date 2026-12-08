"""PreviewDataset tool."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import Annotations, TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.platform.analytics.app import app, tool_scope


@app.tool(
    name="PreviewDataset",
    description=dedent(
        """
        Preview the first N rows of a dataset.

        Returns actual row values from a dataset stored in S3. Use this to
        verify query results, check data quality, or understand the format
        of unfamiliar data before writing SQL.

        This is a read-only inspection tool — no new datasets are created.
        """
    ),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
    ),
)
async def preview_dataset(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Dataset to preview."),
    limit: int = Field(
        default=5,
        description="Number of rows to preview (1-10, default 5).",
    ),
) -> list[TextContent]:
    """Preview the first N rows of a dataset."""
    async with tool_scope(ctx) as tc:
        if not dataset.location.startswith("s3://"):
            tc.raise_error(
                "Dataset location must be an S3 URI.",
                ErrorCode.QUERY_ERROR,
            )

        try:
            result = await tc.inspection_service.preview(
                dataset, limit, workspace_id=tc.workspace_id
            )
        except ScopedStorageUnavailableError:
            raise
        except Exception as e:
            logger.exception(f"Preview failed: {e}")
            tc.raise_error(f"Preview failed - {e}", ErrorCode.QUERY_ERROR)

        # Return the structured payload (rows under ``data`` + a rendered
        # ``text``) as JSON, not a bare formatted string. A code-native caller
        # rebuilds a DataFrame from ``data`` directly; an LLM reads the JSON
        # (or ``text``) fine. Bare-string returns were a shape bug —
        # sandbox code did preview[[...]] on a str and threw. ``result`` is a
        # PreviewResult model; ``model_dump()`` yields the same wire shape.
        return [
            TextContent(
                type="text",
                text=json.dumps(result.model_dump(), default=str),
                annotations=Annotations(audience=["assistant"]),
            )
        ]
