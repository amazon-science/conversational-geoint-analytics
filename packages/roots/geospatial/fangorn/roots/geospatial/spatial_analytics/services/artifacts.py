"""Companion artifacts: fitted models and intermediate results beside a dataset.

BuildKDE, FindHotspots, MapCorridors and BuildTransitionTable store what they
fitted next to their summary dataset so downstream tools can reuse it: a
``ProductKDE``, its ``KdeGridBounds``, hotspot and corridor dicts, and a
``TransitionTable``. The format is in
:mod:`fangorn.roots.geospatial.spatial_analytics.services.artifact_codec` and never unpickles.

Artifacts are written as the platform role (``aws_client``) and read with the
workspace's read credentials (``workspace_s3_client``).
"""

from __future__ import annotations

from typing import Any

from fangorn.heartwood.aws import aws_client, workspace_s3_client
from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.spatial_analytics.services.artifact_codec import (
    decode_artifact,
    encode_artifact,
)

__all__ = [
    "artifact_uri",
    "load_artifact",
    "save_artifact",
]


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    path = uri.removeprefix("s3://")
    bucket, _, key = path.partition("/")
    return bucket, key


async def save_artifact(uri: str, obj: Any) -> None:
    """Write an object to S3 as a companion artifact (platform role).

    Args:
        uri: S3 URI for the artifact (e.g. ``s3://bucket/path/x.kde.npz``).
        obj: The object to store (see :func:`encode_artifact`).
    """
    bucket, key = _parse_s3_uri(uri)
    body = encode_artifact(obj)
    async with aws_client("s3") as s3:
        await s3.put_object(Bucket=bucket, Key=key, Body=body)
    logger.debug(f"Saved artifact to {uri}")


async def load_artifact(uri: str, workspace_id: str | None) -> Any:
    """Read a companion artifact with the workspace's read credentials.

    Args:
        uri: S3 URI of the artifact, inside ``workspace_id``'s prefix.
        workspace_id: The caller's workspace, which owns the artifact.

    Returns:
        The stored object.

    Raises:
        ArtifactFormatError: If the object is not a valid artifact.
        ScopedStorageUnavailableError: If scoped credentials are on and
            cannot be issued for ``workspace_id``.
    """
    bucket, key = _parse_s3_uri(uri)
    async with workspace_s3_client(workspace_id) as s3:
        response = await s3.get_object(Bucket=bucket, Key=key)
        body = await response["Body"].read()
    logger.debug(f"Loaded artifact from {uri}")
    return decode_artifact(body)


def artifact_uri(parquet_location: str, suffix: str) -> str:
    """Derive a companion artifact URI from a parquet location.

    Args:
        parquet_location: S3 URI of the parquet file
        suffix: Artifact suffix (e.g. ".kde.npz", ".hotspots.npz")

    Returns:
        S3 URI for the companion artifact
    """
    return parquet_location.replace(".parquet", suffix)
