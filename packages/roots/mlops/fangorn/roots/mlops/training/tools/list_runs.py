"""ListRuns tool — MLflow runs within an experiment."""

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
    name="ListRuns",
    description=dedent("""
        List MLflow runs within an experiment in this workspace.

        Each run carries params (hyperparameters), metrics (accuracy,
        loss, etc.), and tags. Ordered by most recent first.
    """),
)
async def list_runs(
    ctx: Context,
    experiment: str = Field(description="Experiment name or ID."),
    max_results: int = Field(default=20, description="Max runs to return."),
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

        try:
            runs = await tc.mlflow.search_runs(
                experiment_ids=[exp.experiment_id],
                max_results=max_results,
                order_by=["start_time DESC"],
            )
        except Exception as e:
            tc.raise_error(f"Failed to list runs: {e}", ErrorCode.CONNECTION_ERROR)

        display_name = strip_experiment_prefix(exp.name, workspace_id)
        if not runs:
            return tc.text_response(f"No runs in experiment '{display_name}'.")

        lines = [f"# Runs in {display_name} ({len(runs)})\n"]
        for run in runs:
            lines.append(f"**{run.run_id[:12]}…** — {run.status}")
            metric_map = {m.key: m.value for m in (run.metrics or [])}
            if metric_map:
                sample = ", ".join(
                    f"{k}={v:.4f}" if isinstance(v, float) else f"{k}={v}"
                    for k, v in list(metric_map.items())[:3]
                )
                lines.append(f"  metrics: {sample}")
            lines.append("")
        return tc.text_response("\n".join(lines))
