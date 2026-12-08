"""ListCapabilities tool — return all registered capabilities for the workspace.

Returns rich metadata including timestamps and endpoint health so the
capabilities viewport can render meaningful lifecycle state without separate
health-check round-trips.
"""

from __future__ import annotations

import asyncio
import json

from mcp.server.fastmcp import Context
from mcp.types import TextContent

from fangorn.roots.mlops.capabilities.app import app, tool_scope


@app.tool(
    name="ListCapabilities",
    description=(
        "List all registered ML capabilities in the current workspace. "
        "Returns full capability metadata including endpoint info, schemas, "
        "eval metrics, timestamps, and whether each endpoint is ready to serve "
        "(healthy)."
    ),
)
async def list_capabilities(ctx: Context) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        capabilities = await tc.store.list_for_workspace(tc.workspace_id)

        health_results = await asyncio.gather(
            *(_check_endpoint_health(tc, c.endpoint_name) for c in capabilities)
        )

        items = []
        for c, healthy in zip(capabilities, health_results):
            items.append({
                "id": c.id,
                "name": c.name,
                "endpoint_name": c.endpoint_name,
                "model_name": c.model_name,
                "model_ref": c.model_ref,
                "description": c.description,
                "instructions": c.instructions,
                "input_schema": c.input_schema,
                "output_schema": c.output_schema,
                "dataset_ids": c.dataset_ids,
                "kind": c.kind.value if hasattr(c.kind, "value") else str(c.kind),
                "sample_input": c.sample_input,
                "eval_metrics": c.eval_metrics,
                "healthy": healthy,
                "created_at": c.created_at,
                "updated_at": c.updated_at,
            })
        return [TextContent(type="text", text=json.dumps(items))]


async def _check_endpoint_health(tc, endpoint_name: str) -> bool | None:
    """Whether the capability's endpoint is serving: its ISVC reports Ready.

    Returns False when it is not Ready or is gone, None when the K8s API could
    not answer.
    """
    try:
        return await tc.verifier.is_ready(endpoint_name)
    except Exception:
        return None
