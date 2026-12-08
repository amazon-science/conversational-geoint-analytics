"""GetEndpoint tool."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.kserve.app import app, tool_scope
from fangorn.roots.mlops.kserve.services.formatting import format_endpoint_detail

_READONLY = MCPToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


@app.tool(
    name="GetEndpoint",
    description=dedent("""
        Get detailed status of a model inference endpoint.

        Returns readiness, prediction URL, model info, and framework.
        Use this to check if an endpoint is READY before running inference.
        serving_images lists the image and pulled digest (image_id) each
        predictor container runs, and whether it serves (ready). A READY
        endpoint can have a replica still starting, with no digest yet.
    """),
    annotations=_READONLY,
)
async def get_endpoint(
    ctx: Context,
    endpoint_name: str = Field(description="Endpoint name"),
) -> list:
    async with tool_scope(ctx) as tc:
        try:
            endpoint = await tc.kserve.get_endpoint(endpoint_name)
        except Exception as e:
            tc.raise_error(f"Endpoint not found: {e}", ErrorCode.INVOCATION_ERROR)

        if endpoint.workspace_id and endpoint.workspace_id != tc.workspace_id:
            tc.raise_error(
                f"Endpoint does not belong to workspace {tc.workspace_id}",
                ErrorCode.WORKSPACE_ACCESS_DENIED,
            )

        # Only after the workspace check: pod states are extra API calls, which
        # a caller not entitled to the endpoint should not cause. A healthy
        # endpoint costs one pod list, for the image digests it serves; log
        # reads happen only for a container that failed.
        try:
            endpoint.pod_diagnostics = await tc.kserve.collect_pod_diagnostics(
                endpoint_name
            )
        except Exception as e:
            # A diagnostic that raises destroys the answer it exists to
            # explain. Record the failure and return the endpoint anyway —
            # the conditions above are still worth reading.
            endpoint.diagnostics_error = f"{type(e).__name__}: {e}"

        return tc.text_response(format_endpoint_detail(endpoint))
