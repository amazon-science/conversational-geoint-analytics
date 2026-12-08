"""GetRegisteredModel tool — one registered model + all its versions."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.scoping import (
    require_model_prefix,
    scope_model,
    strip_model_prefix,
)


@app.tool(
    name="GetRegisteredModel",
    description=dedent("""
        Get one registered model in this workspace, with all its
        versions and their backing MLflow run IDs.
    """),
)
async def get_registered_model(
    ctx: Context,
    model_name: str = Field(
        description="Registered model name (short form or workspace-scoped)."
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        scoped = scope_model(model_name, workspace_id)
        try:
            model = await tc.mlflow.get_registered_model(scoped)
        except Exception as e:
            tc.raise_error(f"Failed to fetch model: {e}", ErrorCode.CONNECTION_ERROR)
        if model is None:
            tc.raise_error(
                f"Registered model '{model_name}' not found.",
                ErrorCode.INVOCATION_ERROR,
            )

        require_model_prefix(model.name, workspace_id, "Registered model")

        try:
            versions = await tc.mlflow.get_latest_versions(scoped)
        except Exception:
            versions = []

        display = strip_model_prefix(model.name, workspace_id)
        lines = [f"# Registered Model: {display}\n"]
        if getattr(model, "description", None):
            lines.append(model.description)
        if versions:
            lines.append("\n## Versions")
            for v in sorted(versions, key=lambda x: -int(x.version)):
                run_id = (v.run_id or "")[:12]
                lines.append(
                    f"- **v{v.version}** — run: {run_id} — "
                    f"status: {getattr(v, 'status', 'READY')}"
                )
        return tc.text_response("\n".join(lines))
