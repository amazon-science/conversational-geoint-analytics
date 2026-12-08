"""ListRegisteredModels tool — registered models in this workspace."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.scoping import (
    model_prefix,
    strip_model_prefix,
)


@app.tool(
    name="ListRegisteredModels",
    description=dedent("""
        List registered models in this workspace.

        A registered model is a versioned, named model. Each
        Train call with the same model_name adds a new
        version to the same registered model.
    """),
)
async def list_registered_models(
    ctx: Context,
    max_results: int = Field(default=50, description="Max models to return."),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        try:
            all_models = await tc.mlflow.list_registered_models(
                max_results=min(max_results * 4, 1000)
            )
        except Exception as e:
            tc.raise_error(f"Failed to list models: {e}", ErrorCode.CONNECTION_ERROR)

        prefix = model_prefix(workspace_id)
        scoped = [m for m in all_models if m.name.startswith(prefix)][:max_results]

        if not scoped:
            return tc.text_response("No registered models in this workspace.")

        lines = [f"# Registered Models ({len(scoped)})\n"]
        for model in scoped:
            display = strip_model_prefix(model.name, workspace_id)
            lines.append(f"**{display}**")
            if getattr(model, "description", None):
                lines.append(f"  {model.description}")
        return tc.text_response("\n".join(lines))
