"""Streaming S3 reads for synchronous Textract calls.

Textract's synchronous API takes the document as request bytes rather than
an S3 pointer, so the worker streams the object into memory here. Bounded
by ``max_bytes`` (checked against ``ContentLength`` up front and again as
chunks accumulate) so an oversized object fails fast instead of ballooning
the pod's memory.
"""

from __future__ import annotations

from fangorn.heartwood.aws import workspace_s3_client
from fangorn.heartwood.logging import logger


class ObjectTooLargeError(Exception):
    """The S3 object exceeds the caller's byte cap."""

    def __init__(self, limit_bytes: int, observed_bytes: int | None = None) -> None:
        detail = (
            f"object is {observed_bytes} bytes"
            if observed_bytes is not None
            else "size exceeded while streaming"
        )
        super().__init__(f"S3 object exceeds {limit_bytes} byte limit ({detail})")
        self.limit_bytes = limit_bytes
        self.observed_bytes = observed_bytes


async def read_object_bytes(
    region: str,
    bucket: str,
    key: str,
    *,
    workspace_id: str | None,
    max_bytes: int,
    chunk_bytes: int,
) -> bytes:
    """Stream an S3 object into memory, enforcing a hard byte cap.

    Both bounds are caller-supplied rather than module constants so they
    stay operator-tunable through ``TextAnalysisWorkerConfig`` — this module
    has no opinion about the right values for a given pod.

    Args:
        region: AWS region for the S3 client.
        bucket: Source bucket.
        key: Source object key.
        workspace_id: The caller's workspace, which owns the object. With
            scoped storage credentials on, the read signs with its read-only
            credentials.
        max_bytes: Hard ceiling on the returned byte count.
        chunk_bytes: Read granularity while streaming the body.

    Returns:
        The object's full contents.

    Raises:
        ObjectTooLargeError: If ``ContentLength`` or the streamed bytes
            exceed ``max_bytes``.
        ScopedStorageUnavailableError: If scoped credentials are on and
            cannot be issued for ``workspace_id``.
    """
    logger.debug(f"Reading s3 object: bucket={bucket}, key={key}")
    async with workspace_s3_client(workspace_id, region_name=region) as s3:
        response = await s3.get_object(Bucket=bucket, Key=key)
        content_length = response.get("ContentLength")
        if content_length is not None and content_length > max_bytes:
            raise ObjectTooLargeError(max_bytes, observed_bytes=content_length)

        chunks: list[bytes] = []
        total = 0
        async for chunk in response["Body"].iter_chunks(chunk_bytes):
            total += len(chunk)
            if total > max_bytes:
                raise ObjectTooLargeError(max_bytes, observed_bytes=total)
            chunks.append(chunk)
        return b"".join(chunks)
