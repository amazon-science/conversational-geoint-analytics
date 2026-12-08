"""ProfileDatasetColumn tool."""

from __future__ import annotations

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
    name="ProfileDatasetColumn",
    description=dedent(
        """
        Deep-profile a single column in a dataset.

        Returns type-aware statistics:
        - Numeric columns: min, max, mean, stddev, percentiles (p25/p50/p75)
        - Categorical columns: null/distinct counts, min/max length, top-N values
        - Temporal columns: min, max, distinct count, time span

        Use this to investigate specific columns before filtering or grouping.

        This is a read-only inspection tool — no new datasets are created.
        """
    ),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
    ),
)
async def profile_dataset_column(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Dataset containing the column."),
    column_name: str = Field(description="Name of the column to profile."),
    top_n: int = Field(
        default=10,
        description="Number of top values for categorical columns (default 10).",
    ),
) -> list[TextContent]:
    """Profile a single column in a dataset."""
    async with tool_scope(ctx) as tc:
        if not dataset.location.startswith("s3://"):
            tc.raise_error(
                "Dataset location must be an S3 URI.",
                ErrorCode.QUERY_ERROR,
            )

        try:
            result = await tc.inspection_service.profile_column(
                dataset, column_name, top_n, workspace_id=tc.workspace_id
            )
        except ScopedStorageUnavailableError:
            raise
        except ValueError as e:
            tc.raise_error(str(e), ErrorCode.SCHEMA_MISMATCH)
        except Exception as e:
            logger.exception(f"Profile failed: {e}")
            tc.raise_error(f"Profile failed - {e}", ErrorCode.QUERY_ERROR)

        return [
            TextContent(
                type="text",
                text=result,
                annotations=Annotations(audience=["assistant"]),
            )
        ]
