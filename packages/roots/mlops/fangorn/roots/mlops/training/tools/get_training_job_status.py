"""GetTrainingJobStatus tool — poll a submitted K8s training Job."""

from __future__ import annotations

import json
from textwrap import dedent
from typing import Any

import httpx
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.mlops.training.app import app, tool_scope
from fangorn.roots.mlops.training.services.holdout import find_holdout
from fangorn.roots.mlops.training.services.job_manifest import (
    ENVIRONMENT_RUN_TAGS,
    HOLDOUT_LOCATION_ENV,
    TRAINING_IMAGE_ID_RUN_TAG,
    TRAINING_IMAGE_RUN_TAG,
    extract_model_name,
    job_env,
    parse_job_status,
    pending_reason,
    training_image,
)
from fangorn.roots.mlops.training.services.job_model import job_model_version
from fangorn.roots.mlops.training.services.scoping import (
    require_job_workspace,
    require_valid_job_id,
)


@app.tool(
    name="GetTrainingJobStatus",
    description=dedent("""
        Get the status of a training job.

        Returns status (Pending/Running/Succeeded/Failed), timing, error logs
        on failure, and while Pending the reason its pod has not started. On
        success it also returns the run_id and the exact model_uri
        (models:/<name>/<version>) of the model version this job registered,
        or model_error when it registered none, the training_image the code
        ran in: its image and the image_id digest the node pulled (or
        training_image_error), and the holdout the code wrote, as
        {location, bytes} (or holdout_error). The training image is also
        recorded on the version's run as the fangorn.training_image and
        fangorn.training_image_id tags, which outlive the Job; when that
        fails the result carries training_image_record_error. With the run_id
        comes the environment the run recorded: release, python_version,
        sklearn_version and packages_sha256 (or environment_error).
    """),
)
async def get_training_job_status(
    ctx: Context,
    job_id: str = Field(description="Training job ID"),
) -> list[TextContent]:
    async with tool_scope(ctx) as tc:
        require_valid_job_id(job_id)
        try:
            data = await tc.jobs.get_job(job_id)
        except Exception as e:
            if isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404:
                tc.raise_error(
                    f"Training job {job_id!r} does not exist. A training Job is "
                    "deleted an hour after it finishes, when it is cancelled, "
                    "and by the mlops-reaper when its pod waits too long for "
                    "room on the cluster.",
                    ErrorCode.TRAINING_JOB_NOT_FOUND,
                )
            tc.raise_error(
                f"Could not read training job {job_id!r}: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        require_job_workspace(data, job_id, tc.workspace_id)

        job_status = parse_job_status(data)

        if job_status["status"] in ("Pending", "Running"):
            # The Job counts a pod that waits for a node as active, so only the
            # pod says whether the training code has started.
            try:
                pods = await tc.jobs.list_pods(job_id)
            except Exception:
                pods = []
            reason = pending_reason(pods[0]) if pods else None
            if reason:
                job_status["status"] = "Pending"
                job_status["pending_reason"] = reason

        if job_status["status"] == "Succeeded":
            version = None
            model_name = extract_model_name(data)
            if model_name:
                job_status["model_name"] = model_name
                try:
                    version = await job_model_version(tc.mlflow, model_name, job_id)
                except Exception as e:
                    tc.raise_error(
                        f"Could not look up the model job {job_id} registered: {e}",
                        ErrorCode.CONNECTION_ERROR,
                    )
                if version is None:
                    job_status["model_error"] = (
                        "The job succeeded, but none of its MLflow runs "
                        f"registered a version of {model_name}. The training "
                        "code must log the model with registered_model_name="
                        "os.environ['FANGORN_MODEL_NAME']."
                    )
                else:
                    job_status["run_id"] = version.run_id
                    job_status["model_version"] = version.version
                    job_status["model_uri"] = f"models:/{model_name}/{version.version}"
                    job_status.update(await _run_environment(tc.mlflow, version.run_id))
            try:
                image = training_image(await tc.jobs.list_pods(job_id))
            except Exception as e:
                job_status["training_image_error"] = (
                    f"Could not read the training pod: {e}"
                )
            else:
                if image:
                    job_status["training_image"] = image
                else:
                    job_status["training_image_error"] = (
                        "No pod of this job reports the image digest it ran."
                    )
                if image and version is not None and version.run_id:
                    # The Job and its pod are deleted an hour after it
                    # finishes; the run keeps the image. Written on every
                    # read, so a failed write is retried by the next one.
                    try:
                        await tc.mlflow.set_run_tags(
                            version.run_id,
                            {
                                TRAINING_IMAGE_RUN_TAG: image["image"],
                                TRAINING_IMAGE_ID_RUN_TAG: image["image_id"],
                            },
                        )
                    except Exception as e:
                        job_status["training_image_record_error"] = (
                            "Could not record the training image on run "
                            f"{version.run_id}: {e}"
                        )
            job_status.update(await _holdout_status(tc.s3_session, data))

        if job_status["status"] == "Failed":
            try:
                logs = await tc.jobs.get_pod_logs(job_id, tail=30)
                if logs:
                    job_status["log_tail"] = logs
            except Exception:
                pass

        lines = [
            json.dumps(job_status),
            "",
            f"# Training Job: {job_status['job_id']}",
            "",
            f"**Status:** {job_status['status']}",
        ]
        if job_status.get("started_at"):
            lines.append(f"**Started:** {job_status['started_at']}")
        if job_status.get("completed_at"):
            lines.append(f"**Completed:** {job_status['completed_at']}")
        if job_status.get("model_uri"):
            lines.append(f"**Model:** {job_status['model_uri']}")
            lines.append(f"**Run:** {job_status['run_id']}")
        if job_status.get("model_error"):
            lines.append(f"**Model error:** {job_status['model_error']}")
        if job_status.get("training_image"):
            lines.append(f"**Image:** {job_status['training_image']['image_id']}")
        if job_status.get("holdout"):
            lines.append(f"**Holdout:** {job_status['holdout']['location']}")
        if job_status.get("holdout_error"):
            lines.append(f"**Holdout error:** {job_status['holdout_error']}")
        if job_status.get("pending_reason"):
            lines.append(f"**Waiting:** {job_status['pending_reason']}")
        if job_status.get("error"):
            lines.append(f"**Error:** {job_status['error']}")
        if job_status.get("log_tail"):
            lines.append(f"\n```\n{job_status['log_tail']}\n```")

        return tc.text_response("\n".join(lines))


async def _run_environment(mlflow: Any, run_id: str) -> dict[str, Any]:
    """The environment ``run_id`` recorded, as ``{"environment": ...}``.

    A tag the run lacks is None. An unreadable run gives
    ``{"environment_error": ...}`` instead, and the status still answers.
    """
    try:
        run = await mlflow.get_run(run_id)
    except Exception as e:
        return {"environment_error": f"Could not read run {run_id}: {e}"}
    return {
        "environment": {
            key: run.tags.get(tag) for key, tag in ENVIRONMENT_RUN_TAGS.items()
        }
    }


async def _holdout_status(s3_session: Any, job: dict) -> dict[str, Any]:
    """The holdout a succeeded Job wrote, or why there is none.

    Args:
        s3_session: The server's AWS session.
        job: The Job, as ``get_job`` returns it.

    Returns:
        ``{"holdout": ...}`` or ``{"holdout_error": ...}``; empty for a Job
        submitted before Jobs were given a holdout location.
    """
    location = job_env(job, HOLDOUT_LOCATION_ENV)
    if not location:
        return {}
    try:
        async with s3_session.create_client("s3") as s3:
            holdout = await find_holdout(s3, location)
    except Exception as e:
        return {"holdout_error": f"Could not read the holdout at {location}: {e}"}
    if holdout is None:
        return {
            "holdout_error": (
                "The job succeeded, but its training code wrote no holdout. It "
                "must write the held-out rows, as callers will send them plus "
                f"the label column, to os.environ['{HOLDOUT_LOCATION_ENV}'] "
                "with df.to_parquet."
            )
        }
    return {"holdout": holdout.model_dump()}
