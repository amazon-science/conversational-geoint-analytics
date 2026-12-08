"""CancelTrainingJob tool — delete an orphaned or timed-out training Job."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.scoping import (
    require_job_workspace,
    require_valid_job_id,
)


@app.tool(
    name="CancelTrainingJob",
    description=dedent("""
        Cancel a training job by deleting the K8s Job and its pods.

        Use this to clean up jobs that are no longer needed (e.g., after
        a timeout or when the requesting execution has been cancelled).
    """),
)
async def cancel_training_job(
    ctx: Context,
    job_id: str = Field(description="Training job ID to cancel"),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        require_valid_job_id(job_id)
        # Fetch Job metadata for workspace ownership check
        try:
            job_data = await tc.jobs.get_job(job_id)
        except Exception:
            logger.info(f"CancelTrainingJob: {job_id} not found, may already be gone")
            return tc.text_response(
                f"Training job {job_id} not found (already cleaned up)."
            )

        require_job_workspace(job_data, job_id, tc.workspace_id)

        try:
            await tc.jobs.delete_job(job_id)
        except Exception as e:
            logger.warning(f"CancelTrainingJob: {job_id} — {e}")
            tc.raise_error(f"Cancel failed: {e}", ErrorCode.INVOCATION_ERROR)

        logger.info(f"Training job cancelled: {job_id}")
        return tc.text_response(f"Training job {job_id} cancelled.")
