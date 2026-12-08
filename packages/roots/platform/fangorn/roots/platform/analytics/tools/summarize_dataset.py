"""SummarizeDataset tool."""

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
    name="SummarizeDataset",
    description=dedent(
        """
        Get column-level statistics for a dataset.

        Returns per-column information: type, null count, distinct count,
        min/max for numeric and temporal columns, and — for low-cardinality
        text columns — their actual values, so you can filter on real literals
        instead of guessing. Use this to understand the shape of a dataset
        before writing SQL queries.

        This is a read-only inspection tool — no new datasets are created.
        """
    ),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
    ),
)
async def summarize_dataset(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Dataset to summarize."),
) -> list[TextContent]:
    """Summarize column-level statistics for a dataset."""
    async with tool_scope(ctx) as tc:
        if not dataset.location.startswith("s3://"):
            tc.raise_error(
                "Dataset location must be an S3 URI.",
                ErrorCode.QUERY_ERROR,
            )

        try:
            result = await tc.inspection_service.summarize(
                dataset, workspace_id=tc.workspace_id
            )
        except ScopedStorageUnavailableError:
            raise
        except Exception as e:
            logger.exception(f"Summarize failed: {e}")
            tc.raise_error(f"Summarize failed - {e}", ErrorCode.QUERY_ERROR)

        # Emit the structured payload (per-column stat records + row_count +
        # rendered text) as JSON, not a bare string. Sandbox code reads
        # summary['row_count'] / summary['columns']; an LLM reads the JSON or
        # its ``text`` field. Bare-string returns were a shape bug.
        # ``result`` is a SummaryResult model; ``model_dump()`` yields the same
        # wire shape.
        return [
            TextContent(
                type="text",
                text=json.dumps(result.model_dump(), default=str),
                annotations=Annotations(audience=["assistant"]),
            )
        ]
