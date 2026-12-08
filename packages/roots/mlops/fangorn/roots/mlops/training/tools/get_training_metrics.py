"""GetTrainingMetrics tool — MLflow metrics for a trained/registered model."""

from __future__ import annotations

import json
from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.job_manifest import extract_model_name
from fangorn.roots.mlops.training.services.job_model import job_model_version
from fangorn.roots.mlops.training.services.scoping import (
    require_job_workspace,
    require_model_prefix,
    require_valid_job_id,
    scope_model,
    strip_model_prefix,
)


@app.tool(
    name="GetTrainingMetrics",
    description=dedent("""
        Get the MLflow metrics (F1, precision, recall, etc.) logged by a
        completed training job's registered model.

        With a job_id, reads the run of the model version that job
        registered; with a model_name, the run of the model's latest
        registered version. Call this after
        ml.job_status(job_id) reports "Succeeded" — pass either the
        model_name from ml.train()'s result, or the job_id itself.
    """),
)
async def get_training_metrics(
    ctx: Context,
    model_name: str | None = Field(
        default=None,
        description="Registered model name (short form or workspace-scoped) "
        "— the model_name returned by ml.train(). Exactly one of "
        "model_name/job_id is required.",
    ),
    job_id: str | None = Field(
        default=None,
        description="Training job ID — the job_id returned by ml.train() or "
        "ml.job_status(). Resolved to the model name via the Job's spec. "
        "Exactly one of model_name/job_id is required.",
    ),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        workspace_id = tc.workspace_id

        if bool(model_name) == bool(job_id):
            tc.raise_error(
                "Pass exactly one of model_name or job_id.",
                ErrorCode.QUERY_ERROR,
            )

        if job_id:
            require_valid_job_id(job_id)
            try:
                job_data = await tc.jobs.get_job(job_id)
            except Exception as e:
                tc.raise_error(f"Job not found: {e}", ErrorCode.INVOCATION_ERROR)
            # JobClient.get_job() fetches by name with no workspace scoping;
            # check the Job's label before reading anything from it.
            require_job_workspace(job_data, job_id, workspace_id)
            scoped = extract_model_name(job_data)
            if not scoped:
                tc.raise_error(
                    f"Job '{job_id}' has no associated model name.",
                    ErrorCode.INVOCATION_ERROR,
                )
            model_name = strip_model_prefix(scoped, workspace_id)
        else:
            scoped = scope_model(model_name, workspace_id)

        # Enforce model ownership before any MLflow call. On the job_id path
        # the Job label check above already ran; this also covers a Job in
        # the caller's workspace whose env names another workspace's model.
        require_model_prefix(scoped, workspace_id, "Registered model")

        try:
            if job_id:
                job_version = await job_model_version(tc.mlflow, scoped, job_id)
                versions = [job_version] if job_version else []
            else:
                versions = await tc.mlflow.get_latest_versions(scoped)
        except Exception as e:
            tc.raise_error(
                f"Failed to look up model '{model_name}': {e}",
                ErrorCode.CONNECTION_ERROR,
            )

        if not versions:
            found_by = f"by job '{job_id}' " if job_id else ""
            tc.raise_error(
                f"No registered version found {found_by}for model '{model_name}'. "
                "The training script must call mlflow.<flavor>.log_model(..., "
                "registered_model_name=...) for metrics to be reachable.",
                ErrorCode.INVOCATION_ERROR,
            )

        latest = max(versions, key=lambda v: int(v.version))
        if not latest.run_id:
            tc.raise_error(
                f"Model '{model_name}' version {latest.version} has no "
                "associated MLflow run.",
                ErrorCode.INVOCATION_ERROR,
            )

        try:
            run = await tc.mlflow.get_run(latest.run_id)
        except Exception as e:
            tc.raise_error(f"Run not found: {e}", ErrorCode.INVOCATION_ERROR)

        metrics = {m.key: m.value for m in run.metrics}

        response_data = {
            "model_name": model_name,
            "version": latest.version,
            "run_id": run.run_id,
            "metrics": metrics,
        }

        lines = [
            json.dumps(response_data),
            "",
            f"# Training Metrics: {model_name} (v{latest.version})",
            "",
            f"**Run:** {run.run_id}",
        ]
        if metrics:
            lines.append("\n## Metrics")
            for key, value in metrics.items():
                val = f"{value:.6f}" if isinstance(value, float) else value
                lines.append(f"- **{key}:** {val}")
        else:
            lines.append("\n_No metrics logged for this run._")

        return tc.text_response("\n".join(lines))
