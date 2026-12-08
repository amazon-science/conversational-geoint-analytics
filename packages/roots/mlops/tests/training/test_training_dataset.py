"""Tests for the identity of the dataset a training Job reads."""

from __future__ import annotations

import hashlib

import pytest
from botocore.exceptions import ClientError

from fangorn.roots.mlops.training.models import TrainingDataset
from fangorn.roots.mlops.training.services import training_dataset
from fangorn.roots.mlops.training.services.training_dataset import (
    NoInputObjectsError,
    TooManyInputObjectsError,
    UnrecordableKeyError,
    list_input_objects,
    record_training_dataset,
)

from ._fake_s3 import FakeS3, etag

BUCKET = "data-bucket"
TABLE = "xylem/iceberg/ws_1/roots_vessels"


def _record(s3: FakeS3, location: str):
    return record_training_dataset(
        s3,
        location=location,
        dataset_id="ds-1",
        bucket="platform-bucket",
        prefix="mlops/manifests",
        workspace_id="ws-1",
    )


class TestWhatTheJobReads:
    @pytest.mark.asyncio
    async def test_an_object_is_read_alone(self):
        s3 = FakeS3({
            (BUCKET, "xylem/ws-1/up/ds-1.parquet"): b"rows",
            (BUCKET, "xylem/ws-1/up/ds-1.parquet.bak"): b"old",
        })

        objects = await list_input_objects(
            s3, f"s3://{BUCKET}/xylem/ws-1/up/ds-1.parquet"
        )

        assert [o["Key"] for o in objects] == ["xylem/ws-1/up/ds-1.parquet"]

    @pytest.mark.asyncio
    async def test_a_folder_is_every_object_under_it(self):
        """An Iceberg table is read as its data/ folder, so files no snapshot
        names are part of what the Job reads; its metadata is not."""
        s3 = FakeS3({
            (BUCKET, f"{TABLE}/data/"): b"",
            (BUCKET, f"{TABLE}/data/a.parquet"): b"a",
            (BUCKET, f"{TABLE}/data/expired.parquet"): b"e",
            (BUCKET, f"{TABLE}/metadata/v1.metadata.json"): b"{}",
        })

        objects = await list_input_objects(s3, f"s3://{BUCKET}/{TABLE}/data/")

        assert [o["Key"] for o in objects] == [
            f"{TABLE}/data/a.parquet",
            f"{TABLE}/data/expired.parquet",
        ]

    @pytest.mark.asyncio
    async def test_a_location_that_is_no_object_is_a_folder(self):
        s3 = FakeS3({
            (BUCKET, "xylem/ws-1/ds/part-0.parquet"): b"0",
            (BUCKET, "xylem/ws-1/ds-other/part-0.parquet"): b"x",
        })

        objects = await list_input_objects(s3, f"s3://{BUCKET}/xylem/ws-1/ds")

        assert [o["Key"] for o in objects] == ["xylem/ws-1/ds/part-0.parquet"]

    @pytest.mark.asyncio
    async def test_nothing_there_is_refused(self):
        with pytest.raises(NoInputObjectsError):
            await list_input_objects(FakeS3(), f"s3://{BUCKET}/xylem/ws-1/gone/")

    @pytest.mark.asyncio
    async def test_more_than_the_cap_is_refused(self, monkeypatch):
        monkeypatch.setattr(training_dataset, "MAX_INPUT_OBJECTS", 2)
        s3 = FakeS3({(BUCKET, f"{TABLE}/data/{n}.parquet"): b"x" for n in range(3)})

        with pytest.raises(TooManyInputObjectsError):
            await list_input_objects(s3, f"s3://{BUCKET}/{TABLE}/data/")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("char", ["\t", "\n", "\r"], ids=["tab", "lf", "cr"])
    @pytest.mark.parametrize(
        ("location", "key"),
        [
            (f"s3://{BUCKET}/{TABLE}/data/", f"{TABLE}/data/a{{c}}b.parquet"),
            (f"s3://{BUCKET}/xylem/ws-1/a{{c}}b.parquet", "xylem/ws-1/a{c}b.parquet"),
        ],
        ids=["in-a-folder", "the-object-itself"],
    )
    async def test_a_key_that_would_break_a_manifest_line_is_refused(
        self, char: str, location: str, key: str
    ):
        """A tab or a line break in a key could make two different sets of
        objects list as the same manifest."""
        s3 = FakeS3({(BUCKET, key.format(c=char)): b"x"})

        with pytest.raises(UnrecordableKeyError):
            await list_input_objects(s3, location.format(c=char))

    @pytest.mark.asyncio
    async def test_an_unreadable_object_is_not_taken_for_a_folder(self):
        class Forbidden(FakeS3):
            async def head_object(self, **_request) -> dict:
                raise ClientError({"Error": {"Code": "403"}}, "HeadObject")

        with pytest.raises(ClientError):
            await list_input_objects(Forbidden(), f"s3://{BUCKET}/xylem/ws-1/x.parquet")


class TestRecordTrainingDataset:
    @pytest.mark.asyncio
    async def test_the_manifest_is_stored_under_its_digest(self):
        files = {f"{TABLE}/data/b.parquet": b"bb", f"{TABLE}/data/a.parquet": b"a"}
        s3 = FakeS3({(BUCKET, key): data for key, data in files.items()})

        dataset = await _record(s3, f"s3://{BUCKET}/{TABLE}/data/")

        # Recomputable from a list-objects-v2 listing: sorted by key, quotes
        # off the ETag.
        expected = ""
        for name in sorted(files):
            md5 = etag(files[name]).strip('"')
            expected += f"s3://{BUCKET}/{name}\t{len(files[name])}\t{md5}\n"
        digest = hashlib.sha256(expected.encode()).hexdigest()
        key = f"mlops/manifests/ws-1/{digest}.txt"
        assert s3.objects[("platform-bucket", key)] == expected.encode()
        assert dataset.model_dump() == {
            "id": "ds-1",
            "location": f"s3://{BUCKET}/{TABLE}/data/",
            "objects": 2,
            "bytes": 3,
            "manifest_sha256": digest,
            "manifest_uri": f"s3://platform-bucket/{key}",
        }

    @pytest.mark.asyncio
    async def test_the_same_objects_are_recorded_once(self):
        s3 = FakeS3({(BUCKET, f"{TABLE}/data/a.parquet"): b"a"})

        first = await _record(s3, f"s3://{BUCKET}/{TABLE}/data/")
        second = await _record(s3, f"s3://{BUCKET}/{TABLE}/data/")

        assert first == second
        assert len(s3.written_keys()) == 1
        assert all(w["IfNoneMatch"] == "*" for w in s3.writes)

    @pytest.mark.asyncio
    async def test_a_changed_object_is_a_different_dataset(self):
        s3 = FakeS3({(BUCKET, f"{TABLE}/data/a.parquet"): b"a"})
        before = await _record(s3, f"s3://{BUCKET}/{TABLE}/data/")
        s3.objects[(BUCKET, f"{TABLE}/data/a.parquet")] = b"A"

        after = await _record(s3, f"s3://{BUCKET}/{TABLE}/data/")

        assert after.manifest_sha256 != before.manifest_sha256
        assert len(s3.written_keys()) == 2

    def test_its_run_tags_name_every_field(self):
        dataset = TrainingDataset(
            location="s3://b/k",
            objects=1,
            bytes=2,
            manifest_sha256="abc",
            manifest_uri="s3://p/m.txt",
        )

        assert dataset.run_tags() == {
            "fangorn.dataset.location": "s3://b/k",
            "fangorn.dataset.objects": "1",
            "fangorn.dataset.bytes": "2",
            "fangorn.dataset.manifest_sha256": "abc",
            "fangorn.dataset.manifest_uri": "s3://p/m.txt",
        }
