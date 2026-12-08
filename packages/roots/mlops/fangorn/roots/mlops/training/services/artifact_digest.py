"""Listing, write-once copies and content digests for the files endpoints serve.

An artifact is every object under one S3 prefix. A digest is the SHA-256 of a
manifest in ``sha256sum`` format: one ``<sha256>  <path>`` line per file,
sorted by path, the path relative to the prefix. The same files give the same
digest under any prefix, so a digest can name the prefix they are written to,
and a copy is checked by hashing it again. Predictor code is digested as it is
uploaded; model files are not read at deploy time.

Writes into a prefix that names its content carry ``If-None-Match: *``, so S3
never replaces an object there. A refused write (412) means the key already
holds the same file.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from typing import Any

from botocore.exceptions import ClientError


def manifest_digest(file_sha256s: dict[str, str]) -> str:
    """The digest of files given as relative path → SHA-256.

    Args:
        file_sha256s: Each file's SHA-256, keyed by its path in the artifact.

    Returns:
        The SHA-256 of their manifest, as hex.
    """
    manifest = "".join(
        f"{sha256}  {path}\n" for path, sha256 in sorted(file_sha256s.items())
    )
    return hashlib.sha256(manifest.encode()).hexdigest()


async def list_artifact(s3: Any, bucket: str, prefix: str) -> dict[str, dict]:
    """The objects under ``prefix``, keyed by their path relative to it.

    Directory markers (keys ending in ``/``) are left out.

    Args:
        s3: An aiobotocore S3 client.
        bucket: The bucket.
        prefix: The key prefix, without a trailing slash.

    Returns:
        Each object's ``list_objects_v2`` entry, keyed by relative path.
    """
    objects = {}
    paginator = s3.get_paginator("list_objects_v2")
    async for page in paginator.paginate(Bucket=bucket, Prefix=f"{prefix}/"):
        for obj in page.get("Contents", []):
            rel = obj["Key"][len(prefix) :].lstrip("/")
            if rel and not obj["Key"].endswith("/"):
                objects[rel] = obj
    return objects


async def write_once(write: Callable[..., Awaitable[Any]], **request: Any) -> None:
    """Run ``put_object`` or ``copy_object`` without replacing an object.

    Args:
        write: The client's ``put_object`` or ``copy_object``.
        **request: The request's parameters.

    Raises:
        ClientError: For any failure other than the key already existing.
    """
    try:
        await write(IfNoneMatch="*", **request)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") != "PreconditionFailed":
            raise
