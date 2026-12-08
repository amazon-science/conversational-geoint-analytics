"""Fangorn's S3 transfer primitives.

The two transfer operations the platform's write paths actually need,
built on the plain botocore operation API: land an in-memory payload
durably (multipart, abort-on-any-failure so no orphaned parts accrue
storage cost — the same discipline as roots' streaming blob writer) and
stream an object to local disk without buffering it in memory.
Deliberately NOT a port of boto3's transfer manager: no threads, no
part concurrency, no progress callbacks — a minimal contract we own.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fangorn.heartwood.logging import logger

# S3 requires multipart parts >= 5 MiB (except the last); 64 MiB keeps the
# part count low for the ~100 MiB+ payloads this is used for.
_MULTIPART_PART_BYTES = 64 * 1024 * 1024
_DOWNLOAD_CHUNK_BYTES = 8 * 1024 * 1024


async def multipart_upload_bytes(
    s3: Any,
    *,
    bucket: str,
    key: str,
    body: bytes,
    content_type: str | None = None,
    metadata: dict[str, str] | None = None,
    part_bytes: int = _MULTIPART_PART_BYTES,
) -> None:
    """Upload an in-memory payload via multipart, aborting on any failure.

    Args:
        s3: An async S3 client (from :func:`fangorn.heartwood.aws.aws_client`).
        bucket: Target bucket.
        key: Target key.
        body: Full payload bytes.
        content_type: Optional ContentType for the object.
        metadata: Optional object metadata.
        part_bytes: Part size; must be >= 5 MiB per the S3 API.
    """
    create_kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if content_type:
        create_kwargs["ContentType"] = content_type
    if metadata:
        create_kwargs["Metadata"] = metadata

    create = await s3.create_multipart_upload(**create_kwargs)
    upload_id = create["UploadId"]
    parts: list[dict[str, Any]] = []
    try:
        # range() is empty for a zero-length body; S3 permits a single empty
        # part, so fall through to the not-parts flush below.
        for number, start in enumerate(range(0, len(body), part_bytes), start=1):
            resp = await s3.upload_part(
                Bucket=bucket,
                Key=key,
                PartNumber=number,
                UploadId=upload_id,
                Body=body[start : start + part_bytes],
            )
            parts.append({"ETag": resp["ETag"], "PartNumber": number})
        if not parts:
            resp = await s3.upload_part(
                Bucket=bucket, Key=key, PartNumber=1, UploadId=upload_id, Body=b""
            )
            parts.append({"ETag": resp["ETag"], "PartNumber": 1})

        await s3.complete_multipart_upload(
            Bucket=bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={"Parts": parts},
        )
    except BaseException:
        # Transport error or cancellation — drop the partial upload so no
        # orphaned parts accrue storage cost.
        try:
            await s3.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        except Exception:
            logger.warning(
                "Failed to abort multipart upload after error",
                bucket=bucket,
                key=key,
                upload_id=upload_id,
            )
        raise


async def download_to_path(
    s3: Any,
    *,
    bucket: str,
    key: str,
    path: str,
    chunk_bytes: int = _DOWNLOAD_CHUNK_BYTES,
) -> None:
    """Stream an S3 object to a local file without buffering it in memory.

    Args:
        s3: An async S3 client (from :func:`fangorn.heartwood.aws.aws_client`).
        bucket: Source bucket.
        key: Source key.
        path: Local filesystem destination.
        chunk_bytes: Read size per chunk.
    """
    response = await s3.get_object(Bucket=bucket, Key=key)
    stream = response["Body"]
    with open(path, "wb") as f:
        while True:
            chunk = await stream.read(chunk_bytes)
            if not chunk:
                break
            # File writes block; keep them off the event loop.
            await asyncio.to_thread(f.write, chunk)
