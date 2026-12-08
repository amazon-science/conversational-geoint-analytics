"""GetExperiment tool — metadata for one MLflow experiment."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.scoping import (
    require_experiment_prefix,
    scope_experiment,
    strip_experiment_prefix,
)
from fangorn.roots.mlops.training.tools._helpers import raise_unless_not_found


@app.tool(
    name="GetExperiment",
    description=dedent("""
        Get details for one MLflow experiment in this workspace.

        Accepts either the experiment name (the short form, without the
        workspace prefix) or the numeric experiment ID.
    """),
)
async def get_experiment(
    ctx: Context,
    experiment: str = Field(description="Experiment name or ID."),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        exp = None
        if experiment.isdigit():
            try:
                exp = await tc.mlflow.get_experiment(experiment)
            except Exception as e:
                raise_unless_not_found(tc, e, f"experiment '{experiment}'")
                exp = None
        if exp is None:
            try:
                exp = await tc.mlflow.get_experiment_by_name(
                    scope_experiment(experiment, workspace_id)
                )
            except Exception as e:
                raise_unless_not_found(tc, e, f"experiment '{experiment}'")
                exp = None
        if exp is None:
            tc.raise_error(
                f"Experiment '{experiment}' not found.",
                ErrorCode.INVOCATION_ERROR,
            )

        require_experiment_prefix(exp.name, workspace_id, "Experiment")

        display_name = strip_experiment_prefix(exp.name, workspace_id)
        lines = [
            f"# Experiment: {display_name}\n",
            f"**ID:** {exp.experiment_id}",
        ]
        if getattr(exp, "tags", None):
            lines.append("\n## Tags")
            for k, v in exp.tags.items():
                lines.append(f"- **{k}:** {v}")
        return tc.text_response("\n".join(lines))
