"""DeleteEndpoint tool — tear down a KServe InferenceService no capability uses."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.capabilities.app import app, tool_scope
from fangorn.roots.mlops.capabilities.clients.verifier import EndpointVerificationError


@app.tool(
    name="DeleteEndpoint",
    description=dedent("""
        Delete a model serving endpoint that no capability uses.

        Removes the KServe InferenceService. An endpoint a capability in this
        workspace serves from is refused, naming the capability: deleting it
        would leave that capability unable to answer. Ask the user whether to
        delete the capability instead; DeleteCapability removes it and its
        endpoint together. Candidate versions on the endpoint are marked
        ``failed``; this is how a candidate is discarded. A capability left
        with no published version and no candidate is deleted, so its name can
        be registered again.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)
async def delete_endpoint(
    ctx: Context,
    endpoint_name: str = Field(description="Endpoint name to delete"),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        if not workspace_id:
            tc.raise_error(
                "Workspace id missing on request context.",
                ErrorCode.AUTH_REQUIRED,
            )

        users = sorted(
            row.name
            for row in await tc.store.list_for_workspace(workspace_id)
            if row.endpoint_name == endpoint_name
        )
        if users:
            tc.raise_error(
                f"Endpoint {endpoint_name!r} serves the capability "
                f"{', '.join(users)}, so it was not deleted: the capability "
                "could no longer answer. Ask the user whether to delete the "
                "capability; DeleteCapability removes it and this endpoint "
                "together.",
                ErrorCode.ENDPOINT_IN_USE,
            )

        if not await tc.verifier.isvc_exists(endpoint_name):
            # A candidate recorded while its endpoint was being deleted, or left
            # by a delete whose fail_candidates failed, is let go on a retry.
            await tc.store.fail_candidates(workspace_id, endpoint_name)
            tc.raise_error(
                f"Endpoint not found: {endpoint_name!r}.",
                ErrorCode.INVOCATION_ERROR,
            )
        try:
            await tc.verifier.delete_inference_service(endpoint_name, workspace_id)
        except EndpointVerificationError as e:
            tc.raise_error(str(e), ErrorCode.WORKSPACE_ACCESS_DENIED)
        except Exception as e:
            tc.raise_error(f"Delete failed: {e}", ErrorCode.INVOCATION_ERROR)
        # Only once it is gone: a candidate on a running endpoint could still be
        # published, and a failed one cannot be restored.
        await tc.store.fail_candidates(workspace_id, endpoint_name)

        return tc.text_response(
            json.dumps({"endpoint_name": endpoint_name, "status": "deleted"})
        )
