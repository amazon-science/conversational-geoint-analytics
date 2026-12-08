"""An in-memory S3 for the deploy-path tests.

Covers what the deploy and train paths call on an aiobotocore client: the
``list_objects_v2`` paginator, ``head_object``, ``get_object`` with a streaming
body, and ``put_object`` and ``copy_object``, which refuse to replace an object
under ``IfNoneMatch="*"`` the way S3 does (412 ``PreconditionFailed``). ETags
are the quoted MD5 S3 gives a single-part upload. Every write is recorded,
refused or not, and so is every read.
"""

from __future__ import annotations

import hashlib
from typing import Any

from botocore.exceptions import ClientError


class _Body:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def __aenter__(self) -> _Body:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def read(self, amt: int = -1) -> bytes:
        size = len(self._data) if amt < 0 else amt
        chunk, self._data = self._data[:size], self._data[size:]
        return chunk


class _Paginator:
    def __init__(self, s3: FakeS3) -> None:
        self._s3 = s3

    async def paginate(self, *, Bucket: str, Prefix: str):  # noqa: N803
        yield {
            "Contents": [
                {"Key": key, "Size": len(data), "ETag": etag(data)}
                for (bucket, key), data in sorted(self._s3.objects.items())
                if bucket == Bucket and key.startswith(Prefix)
            ]
        }


class FakeS3:
    """An S3 client and the session that opens it."""

    def __init__(self, objects: dict[tuple[str, str], bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.writes: list[dict[str, Any]] = []
        self.reads: list[str] = []

    def create_client(self, *_args: Any, **_kwargs: Any) -> FakeS3:
        return self

    async def __aenter__(self) -> FakeS3:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    def get_paginator(self, _name: str) -> _Paginator:
        return _Paginator(self)

    async def head_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        data = self.objects.get((Bucket, Key))
        if data is None:
            raise ClientError(
                {
                    "Error": {"Code": "404", "Message": "Not Found"},
                    "ResponseMetadata": {"HTTPStatusCode": 404},
                },
                "HeadObject",
            )
        return {"ContentLength": len(data), "ETag": etag(data)}

    async def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        self.reads.append(Key)
        return {"Body": _Body(self.objects[(Bucket, Key)])}

    async def put_object(self, **request: Any) -> dict:
        self._write(request, request["Body"])
        return {}

    async def copy_object(self, **request: Any) -> dict:
        source = request["CopySource"]
        self._write(request, self.objects[(source["Bucket"], source["Key"])])
        return {}

    def written_keys(self) -> list[str]:
        """Keys whose write landed."""
        return [w["Key"] for w in self.writes if w["landed"]]

    def _write(self, request: dict[str, Any], data: bytes) -> None:
        target = (request["Bucket"], request["Key"])
        landed = not (request.get("IfNoneMatch") == "*" and target in self.objects)
        self.writes.append({**request, "landed": landed})
        if not landed:
            raise ClientError(
                {
                    "Error": {"Code": "PreconditionFailed", "Message": "exists"},
                    "ResponseMetadata": {"HTTPStatusCode": 412},
                },
                "PutObject",
            )
        self.objects[target] = data


def etag(data: bytes) -> str:
    """The ETag S3 gives an object uploaded in one part."""
    return f'"{hashlib.md5(data, usedforsecurity=False).hexdigest()}"'
