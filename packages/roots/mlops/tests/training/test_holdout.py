"""Tests for where a training Job writes its holdout, and finding it."""

from __future__ import annotations

import pytest
from botocore.exceptions import ClientError

from fangorn.roots.mlops.common.holdouts import holdout_location, is_holdout_location
from fangorn.roots.mlops.training.services.holdout import find_holdout

from ._fake_s3 import FakeS3

KEY = "xylem/ws-1/roots-mlops-training/holdouts/weather-20260101.parquet"
LOCATION = f"s3://data-bucket/{KEY}"


class TestHoldoutLocation:
    def test_it_is_inside_the_workspace_data_folder(self):
        location = holdout_location(
            "weather-20260101",
            workspace_id="ws-1",
            bucket="data-bucket",
            data_prefix="xylem",
        )

        assert location == LOCATION

    @pytest.mark.parametrize(
        ("location", "expected"),
        [
            (LOCATION, True),
            (
                "s3://data-bucket/xylem/ws-2/roots-mlops-training/holdouts/job.parquet",
                False,
            ),
            ("s3://data-bucket/xylem/ws-1/manual/job.parquet", False),
            (
                "s3://data-bucket/xylem/ws-1/roots-mlops-training/holdouts/a/job.parquet",
                False,
            ),
            (
                "s3://data-bucket/xylem/ws-1/roots-mlops-training/holdouts/.parquet",
                False,
            ),
            (
                "s3://data-bucket/xylem/ws-1/roots-mlops-training/holdouts/job.csv",
                False,
            ),
        ],
        ids=["a-jobs", "other-workspace", "outside", "nested", "no-job", "not-parquet"],
    )
    def test_only_a_jobs_holdout_in_this_workspace_counts(self, location, expected):
        assert (
            is_holdout_location(
                location,
                workspace_id="ws-1",
                bucket="data-bucket",
                data_prefix="xylem",
            )
            is expected
        )


class TestFindHoldout:
    @pytest.mark.asyncio
    async def test_the_written_file(self):
        s3 = FakeS3({("data-bucket", KEY): b"PAR1rows"})

        holdout = await find_holdout(s3, LOCATION)

        assert holdout is not None
        assert holdout.model_dump() == {"location": LOCATION, "bytes": 8}

    @pytest.mark.asyncio
    async def test_none_when_nothing_was_written(self):
        assert await find_holdout(FakeS3(), LOCATION) is None

    @pytest.mark.asyncio
    async def test_an_unreadable_file_is_not_taken_for_a_missing_one(self):
        class Forbidden(FakeS3):
            async def head_object(self, **_request) -> dict:
                raise ClientError({"Error": {"Code": "403"}}, "HeadObject")

        with pytest.raises(ClientError):
            await find_holdout(Forbidden(), LOCATION)
