"""ListExperiments tool — MLflow experiments in this workspace."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.scoping import (
    experiment_prefix,
    strip_experiment_prefix,
)


@app.tool(
    name="ListExperiments",
    description=dedent("""
        List MLflow experiments in this workspace.

        Experiments group related training runs. Use ListRuns to drill
        into an experiment and see individual runs with their metrics.
    """),
)
async def list_experiments(
    ctx: Context,
    max_results: int = Field(
        default=50, description="Max experiments to return (1-100)."
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        try:
            # Fetch extra to leave room after prefix filtering.
            all_exps = await tc.mlflow.list_experiments(
                max_results=min(max_results * 4, 1000)
            )
        except Exception as e:
            tc.raise_error(
                f"Failed to list experiments: {e}", ErrorCode.CONNECTION_ERROR
            )

        prefix = experiment_prefix(workspace_id)
        scoped = [e for e in all_exps if e.name.startswith(prefix)][:max_results]

        if not scoped:
            return tc.text_response("No experiments in this workspace.")

        lines = [f"# MLflow Experiments ({len(scoped)})\n"]
        for exp in scoped:
            display_name = strip_experiment_prefix(exp.name, workspace_id)
            lines.append(f"**{display_name}** — id: {exp.experiment_id}")
        return tc.text_response("\n".join(lines))
