"""ListCapabilityVersions tool — the registration history of one capability."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.capabilities._dynamic import canonical_capability_name
from fangorn.roots.mlops.capabilities.app import app, tool_scope


@app.tool(
    name="ListCapabilityVersions",
    description=dedent("""
        List every version of one capability in the current workspace, newest
        first.

        Each registration that changed the capability recorded a version. Its
        ``info`` is what was registered (endpoint, schemas, eval metrics), and
        ``smoke_test`` the register-time smoke result. A version never
        changes; only its ``state`` moves, from
        ``candidate`` to ``active`` or ``failed``, and from ``active`` to
        ``retired``. A candidate's ``evaluation`` is the immutable score the
        server measured against its training holdout, including the endpoint
        and baseline. ``info.eval_metrics`` is what the registering caller
        reported; where both exist, ``evaluation`` is the one that counts. The
        capability serves its one ``active`` version.
        ``backfilled`` marks a version copied from a capability registered
        before versions were recorded. An empty list means none is recorded
        yet; the next registration records one.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    ),
)
async def list_capability_versions(
    ctx: Context,
    name: str = Field(description="Capability name."),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        if not workspace_id:
            tc.raise_error(
                "Workspace id missing on request context.",
                ErrorCode.AUTH_REQUIRED,
            )

        name = canonical_capability_name(name)
        if await tc.store.get(workspace_id, name) is None:
            tc.raise_error(
                f"Capability {name!r} not found in this workspace.",
                ErrorCode.TOOL_NOT_FOUND,
            )

        versions = await tc.store.list_versions(workspace_id, name)
        return [
            TextContent(
                type="text",
                text=json.dumps([v.model_dump(mode="json") for v in versions]),
            )
        ]
