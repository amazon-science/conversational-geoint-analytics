"""Where a training Job writes the held-out rows its model is evaluated on.

roots-mlops-training gives each Job its own location and reports what was written
there; roots-mlops-capabilities reads it to evaluate a candidate endpoint. Both take
the layout from here, inside the workspace's data folder, where a predictor
pod cannot read it on its own.
"""

from __future__ import annotations

from fangorn.heartwood.utils import workspace_data_prefix

__all__ = ["HOLDOUT_FOLDER", "holdout_location", "is_holdout_location"]

HOLDOUT_FOLDER = "roots-mlops-training/holdouts"
_SUFFIX = ".parquet"


def holdout_location(
    job_id: str, *, workspace_id: str, bucket: str, data_prefix: str
) -> str:
    """Where a training Job writes its holdout.

    Args:
        job_id: The Job's name.
        workspace_id: Workspace the Job runs in.
        bucket: The data bucket.
        data_prefix: Prefix workspace datasets live under.

    Returns:
        The file's ``s3://`` URI.
    """
    return f"{_folder(workspace_id, bucket, data_prefix)}{job_id}{_SUFFIX}"


def is_holdout_location(
    location: str, *, workspace_id: str, bucket: str, data_prefix: str
) -> bool:
    """Whether ``location`` is a Job's holdout in this workspace's holdout folder.

    Args:
        location: An ``s3://`` URI.
        workspace_id: The caller's workspace.
        bucket: The data bucket.
        data_prefix: Prefix workspace datasets live under.

    Returns:
        True for ``<folder>/<job>.parquet``, with no deeper path.
    """
    folder = _folder(workspace_id, bucket, data_prefix)
    if not location.startswith(folder) or not location.endswith(_SUFFIX):
        return False
    job_id = location[len(folder) : -len(_SUFFIX)]
    return bool(job_id) and "/" not in job_id


def _folder(workspace_id: str, bucket: str, data_prefix: str) -> str:
    prefix = workspace_data_prefix(workspace_id, bucket=bucket, data_prefix=data_prefix)
    return f"{prefix}{HOLDOUT_FOLDER}/"
