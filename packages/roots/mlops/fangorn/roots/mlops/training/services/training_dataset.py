"""The identity of the dataset a training Job reads.

A Job reads every object at its input location: the object itself, or each
object under it as a folder. An Iceberg table is read as its ``data/`` folder,
files no current snapshot names included, so the objects say what was read and
a snapshot id would not.

The manifest lists them sorted by key, one ``s3://<bucket>/<key>\\t<size>\\t<etag>``
line each, the ETag without its quotes: what ``aws s3api list-objects-v2``
reports. Its SHA-256 names the dataset as Train found it, and the manifest is
stored once under that digest, so the identity can be checked after the
objects change.
"""

from __future__ import annotations

import hashlib
from typing import Any

from botocore.exceptions import ClientError

from fangorn.roots.core.s3 import is_missing_object
from fangorn.roots.mlops.training.models import TrainingDataset
from fangorn.roots.mlops.training.services.artifact_digest import write_once

# Each object costs a manifest line and Train lists them inside its tool call.
MAX_INPUT_OBJECTS = 100_000

# S3 keys may hold any of these, and a manifest line cannot: a key with one
# could make two different sets of objects list as the same manifest.
_LINE_BREAKING = ("\t", "\n", "\r")


class TooManyInputObjectsError(ValueError):
    """The location holds more objects than a manifest records."""


class NoInputObjectsError(ValueError):
    """Nothing at the location for a training Job to read."""


class UnrecordableKeyError(ValueError):
    """An object's key holds a character a manifest line cannot."""


async def list_input_objects(s3: Any, location: str) -> list[dict[str, Any]]:
    """The objects a training Job reads at ``location``.

    Args:
        s3: An aiobotocore S3 client.
        location: An ``s3://`` URI of an object or a folder.

    Returns:
        ``{"Key", "Size", "ETag"}`` for each object.

    Raises:
        NoInputObjectsError: Nothing is there.
        TooManyInputObjectsError: More than :data:`MAX_INPUT_OBJECTS` are.
        UnrecordableKeyError: A key holds a tab or a line break.
    """
    bucket, _, key = location.removeprefix("s3://").partition("/")
    if key and not key.endswith("/"):
        try:
            head = await s3.head_object(Bucket=bucket, Key=key)
        except ClientError as e:
            if not is_missing_object(e):
                raise
        else:
            _require_recordable(key, location)
            return [{"Key": key, "Size": head["ContentLength"], "ETag": head["ETag"]}]
        key += "/"
    objects = []
    paginator = s3.get_paginator("list_objects_v2")
    async for page in paginator.paginate(Bucket=bucket, Prefix=key):
        for obj in page.get("Contents", []):
            if obj["Key"].endswith("/"):
                continue
            _require_recordable(obj["Key"], location)
            objects.append({k: obj[k] for k in ("Key", "Size", "ETag")})
            if len(objects) > MAX_INPUT_OBJECTS:
                raise TooManyInputObjectsError(
                    f"{location} holds more than {MAX_INPUT_OBJECTS} objects."
                )
    if not objects:
        raise NoInputObjectsError(f"No objects at {location}.")
    return objects


def manifest(bucket: str, objects: list[dict[str, Any]]) -> str:
    """The manifest of objects in ``bucket``, one line per object."""
    return "".join(
        f"s3://{bucket}/{obj['Key']}\t{obj['Size']}\t{_unquoted(obj['ETag'])}\n"
        for obj in sorted(objects, key=lambda o: o["Key"])
    )


def _unquoted(etag: str) -> str:
    return etag.strip('"')


def _require_recordable(key: str, location: str) -> None:
    if any(char in key for char in _LINE_BREAKING):
        raise UnrecordableKeyError(
            f"An object at {location} has a tab or a line break in its key."
        )


async def record_training_dataset(
    s3: Any,
    *,
    location: str,
    dataset_id: str | None,
    bucket: str,
    prefix: str,
    workspace_id: str,
) -> TrainingDataset:
    """List what a training Job will read and store its manifest.

    The manifest goes to ``s3://<bucket>/<prefix>/<workspace>/<sha256>.txt``,
    written once.

    Args:
        s3: An aiobotocore S3 client.
        location: The ``s3://`` location the Job reads.
        dataset_id: The catalogue id of the dataset, if it has one.
        bucket: Bucket to store the manifest in.
        prefix: Key prefix for manifests.
        workspace_id: Workspace the Job runs in.

    Returns:
        The dataset's identity.

    Raises:
        NoInputObjectsError: Nothing is at ``location``.
        TooManyInputObjectsError: Too much is.
        UnrecordableKeyError: A key holds a tab or a line break.
    """
    objects = await list_input_objects(s3, location)
    text = manifest(location.removeprefix("s3://").partition("/")[0], objects)
    digest = hashlib.sha256(text.encode()).hexdigest()
    key = f"{prefix}/{workspace_id}/{digest}.txt"
    await write_once(
        s3.put_object,
        Bucket=bucket,
        Key=key,
        Body=text.encode(),
        ContentType="text/plain; charset=utf-8",
    )
    return TrainingDataset(
        id=dataset_id,
        location=location,
        objects=len(objects),
        bytes=sum(obj["Size"] for obj in objects),
        manifest_sha256=digest,
        manifest_uri=f"s3://{bucket}/{key}",
    )
