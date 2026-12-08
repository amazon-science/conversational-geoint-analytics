"""Finding the held-out rows a training Job wrote for its model to be evaluated on.

Each Job is given its own location (:mod:`fangorn.roots.mlops.common.holdouts`). The training
code writes one parquet file there: the rows it scored the model on, as callers
will send them, with the label.
"""

from __future__ import annotations

from typing import Any

from botocore.exceptions import ClientError

from fangorn.roots.core.s3 import is_missing_object, parse_s3_uri
from fangorn.roots.mlops.training.models import TrainingHoldout


async def find_holdout(s3: Any, location: str) -> TrainingHoldout | None:
    """The holdout at ``location``, or None when nothing was written there.

    Args:
        s3: An aiobotocore S3 client.
        location: The ``s3://`` URI the Job was given.

    Returns:
        The holdout, or None for a missing object.

    Raises:
        ClientError: For any failure other than a missing object.
    """
    bucket, key = parse_s3_uri(location)
    try:
        head = await s3.head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if is_missing_object(e):
            return None
        raise
    return TrainingHoldout(location=location, bytes=head["ContentLength"])
