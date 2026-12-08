"""Workspace data-prefix formatting, shared by every gate that enforces it.

The prefix a workspace's datasets live under is a *security boundary*: it is
what bounds a request-supplied ``location`` before a pod holding workspace AWS
credentials reads it. Two independent gates enforce it — the capabilities
server before dispatch (``fangorn.roots.mlops.capabilities._dynamic.validate_dataset_refs``)
and the predictor harness inside the pod (``FANGORN_WORKSPACE_PREFIX``, set by
``fangorn.roots.mlops.training.tools.deploy``).

They used to interpolate the same f-string separately, which is how they came
to disagree: the two servers read their own ``s3_prefix``, and the chart sets
those to different values. One formatter here means a divergence has to be
introduced deliberately rather than by omission.

Both are the ``{data_prefix}/{workspace_id}/`` layout of
:mod:`fangorn.heartwood.utils.workspace_layout` — the one definition of where a
workspace's data lives — and :func:`is_under_prefix` is its containment test,
so a key that is not canonical (``//``, ``.``/``..`` segments, encoded or
backslash separators) is refused here exactly as the layout check refuses it.
"""

from __future__ import annotations

from fangorn.heartwood.utils import is_under_prefix, workspace_data_prefix

__all__ = ["format_workspace_data_prefix", "is_under_prefix"]


def format_workspace_data_prefix(
    bucket: str | None, prefix: str, workspace_id: str
) -> str | None:
    """Build the ``s3://`` prefix a workspace's datasets sit under.

    Mirrors the key layout ``{prefix}/{workspace_id}/{source}/...`` that
    :class:`~fangorn.roots.core.storage.parquet.DatasetStorage` and xylem's
    ``S3ObjectHandler`` write (``fangorn.heartwood.utils.workspace_data_prefix``).

    Args:
        bucket: The data bucket. Falsy means no bucket is configured.
        prefix: The data prefix datasets are written under (``xylem``).
        workspace_id: The workspace whose data boundary is being built.

    Returns:
        The prefix with no trailing slash, or ``None`` when ``bucket`` is
        falsy or the bucket or workspace id is malformed. ``None`` means **the
        boundary cannot be computed** — callers must fail closed rather than
        skip the check, since an unbounded read is the fail-open direction.
    """
    if not bucket:
        return None
    try:
        data_prefix = workspace_data_prefix(
            workspace_id, bucket=bucket, data_prefix=prefix
        )
    except ValueError:
        return None
    return data_prefix.rstrip("/")
