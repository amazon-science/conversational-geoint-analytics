"""DeleteCapability tool — drop a capability from the catalogue."""

from __future__ import annotations

import json
from textwrap import dedent
from typing import Any

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.mlops.capabilities._dynamic import (
    canonical_capability_name,
    unregister_capability_tool,
)
from fangorn.roots.mlops.capabilities.app import app, config, tool_scope
from fangorn.roots.mlops.capabilities.endpoint_retirement import retire_endpoint


@app.tool(
    name="DeleteCapability",
    description=dedent("""
        Delete a registered capability.

        Removes the Postgres row, unregisters the MCP tool, publishes the drop
        to the gateway registry (retried; ``dropped_from_gateway`` reports
        whether it landed), AND tears down the backing KServe endpoint
        (best-effort) so a deleted capability doesn't leave a Running predictor
        pod holding CPU/RAM that nothing else reaps. Endpoint teardown is guarded
        by the ISVC's workspace label, so it can only delete an endpoint owned by
        the calling workspace, and it skips an endpoint another capability in
        the workspace still uses. ``endpoint_warning`` says when the endpoint is
        still running.

        Scoped to the calling workspace: deletion of another
        workspace's capability is rejected with ``NOT_FOUND``.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def delete_capability(
    ctx: Context,
    name: str = Field(description="Capability name to delete."),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        if not workspace_id:
            tc.raise_error(
                "Workspace id missing on request context.",
                ErrorCode.AUTH_REQUIRED,
            )

        # Match the canonicalization RegisterCapability applies on write, so a
        # caller can delete by any separator variant of the registered name.
        name = canonical_capability_name(name)

        existing = await tc.store.get(workspace_id, name)

        deleted = await tc.store.delete(workspace_id, name)
        if not deleted:
            tc.raise_error(
                f"Capability {name!r} not found in this workspace.",
                ErrorCode.TOOL_NOT_FOUND,
            )

        unregister_capability_tool(app, name)
        # Unused, the endpoint would wait up to a day for the reaper.
        endpoint_warning = (
            await retire_endpoint(tc, workspace_id, existing.endpoint_name)
            if existing is not None
            else None
        )

        dropped_from_gateway = False
        try:
            auth_headers = tc.worker.request_context.to_headers()
            dropped_from_gateway = await tc.xylem_refresh.refresh_self(
                config.server_name,
                auth_headers,
                operation="delete",
                capability=name,
                listed=False,
            )
        except Exception as e:
            logger.warning(
                f"Xylem refresh after delete did not complete: {e}",
                capability=name,
            )

        payload: dict[str, Any] = {
            "name": name,
            "status": "deleted",
            "dropped_from_gateway": dropped_from_gateway,
        }
        if not dropped_from_gateway:
            payload["dropped_from_gateway_warning"] = (
                "The capability row is deleted and its tool unregistered, but "
                "after retries the shared gateway registry still lists it. It "
                "may remain discoverable through the gateway and fail if "
                "invoked. Nothing re-introspects this server on a timer; the "
                "stale entry clears on the next register or delete publish for "
                "this server, or an operator-triggered gateway refresh."
            )
        if endpoint_warning:
            payload["endpoint_warning"] = endpoint_warning

        return [TextContent(type="text", text=json.dumps(payload))]
