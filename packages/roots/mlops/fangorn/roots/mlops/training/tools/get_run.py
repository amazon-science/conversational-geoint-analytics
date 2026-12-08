"""GetRun tool — params, metrics, tags for one MLflow run."""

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
from fangorn.roots.mlops.training.tools._helpers import raise_unless_not_found


@app.tool(
    name="GetRun",
    description=dedent("""
        Get details for one MLflow run in this workspace.

        Returns parameters (hyperparameters), metrics, tags, and
        artifact location.
    """),
)
async def get_run(
    ctx: Context,
    run_id: str = Field(description="MLflow run ID."),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id
        try:
            run = await tc.mlflow.get_run(run_id)
        except Exception as e:
            raise_unless_not_found(tc, e, f"run '{run_id}'")
            tc.raise_error(f"Run not found: {e}", ErrorCode.INVOCATION_ERROR)

        # Enforce workspace via the parent experiment's prefix.
        try:
            exp = await tc.mlflow.get_experiment(run.experiment_id)
        except Exception as e:
            raise_unless_not_found(tc, e, f"the experiment of run '{run_id}'")
            exp = None
        if exp is None or not exp.name.startswith(experiment_prefix(workspace_id)):
            tc.raise_error(
                f"Run '{run_id}' does not belong to workspace {workspace_id}",
                ErrorCode.WORKSPACE_ACCESS_DENIED,
            )

        lines = [f"# Run: {run.run_id}\n"]
        lines.append(f"**Status:** {run.status}")
        lines.append(
            f"**Experiment:** {strip_experiment_prefix(exp.name, workspace_id)}"
        )
        if run.artifact_uri:
            lines.append(f"**Artifacts:** {run.artifact_uri}")
        if run.params:
            lines.append("\n## Parameters")
            for p in run.params:
                lines.append(f"- **{p.key}:** {p.value}")
        if run.metrics:
            lines.append("\n## Metrics")
            for m in run.metrics:
                val = f"{m.value:.6f}" if isinstance(m.value, float) else m.value
                lines.append(f"- **{m.key}:** {val}")
        if run.tags:
            # Hide MLflow internal tags and workspace plumbing.
            visible = {
                k: v
                for k, v in run.tags.items()
                if not k.startswith("mlflow.") and k != "fangorn.execution_id"
            }
            if visible:
                lines.append("\n## Tags")
                for k, v in visible.items():
                    lines.append(f"- **{k}:** {v}")
        return tc.text_response("\n".join(lines))
