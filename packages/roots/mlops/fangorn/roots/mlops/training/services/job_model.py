"""Find the model version a training Job registered."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.roots.mlops.training.services.job_manifest import JOB_RUN_TAG

if TYPE_CHECKING:
    from fangorn.roots.mlops.training.clients.mlflow_client import MLflowClient
    from fangorn.roots.mlops.training.models.registry import ModelVersion

# How many of the model's newest versions are checked. A Job's status is read
# within an hour of it finishing (the Job's TTL), so its version is among them.
_NEWEST_VERSIONS = 20


async def job_model_version(
    mlflow: MLflowClient, model_name: str, job_id: str
) -> ModelVersion | None:
    """The newest version of ``model_name`` that one of the Job's runs registered.

    Every run a training Job starts carries the ``fangorn.job_id`` tag, so a
    version is the Job's when its run has that tag. Versions other Jobs
    registered meanwhile are skipped.

    Args:
        mlflow: The MLflow client.
        model_name: The Job's workspace-scoped registered model name.
        job_id: The Job's name.

    Returns:
        The version, or None when none of the newest versions is the Job's.
    """
    versions = await mlflow.search_model_versions(
        f"name = '{model_name}'",
        max_results=_NEWEST_VERSIONS,
        order_by=["version_number DESC"],
    )
    for version in sorted(versions, key=lambda v: int(v.version), reverse=True):
        if not version.run_id:
            continue
        run = await mlflow.get_run(version.run_id)
        if run.tags.get(JOB_RUN_TAG) == job_id:
            return version
    return None
