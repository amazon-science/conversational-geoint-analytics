"""Tests for the workspace key-layout definitions."""

import pytest

from fangorn.heartwood.iceberg import IcebergCatalogConfig, IcebergTableNaming
from fangorn.heartwood.models import Workspace
from fangorn.heartwood.utils import (
    ICEBERG_WAREHOUSE_PREFIX,
    is_in_workspace_layouts,
    is_under_prefix,
    require_in_workspace_layouts,
    workspace_data_prefix,
    workspace_layout_prefixes,
    workspace_namespace,
)

WS = "ws-0123456789ab"
NS = "ws_0123456789ab"
OTHER = "ws-ba9876543210"
BUCKET = "fangorn-dev-data"


def _check(location: str, *, workspace_id: str = WS, **kwargs: str) -> bool:
    return is_in_workspace_layouts(
        location, workspace_id=workspace_id, bucket=BUCKET, **kwargs
    )


class TestWorkspaceLayoutPrefixes:
    def test_three_layouts_end_in_slash(self):
        assert workspace_layout_prefixes(WS, bucket=BUCKET) == (
            f"s3://{BUCKET}/xylem/{WS}/",
            f"s3://{BUCKET}/xylem/iceberg/{NS}/",
            f"s3://{BUCKET}/{WS}/",
        )

    def test_custom_data_prefix(self):
        prefixes = workspace_layout_prefixes(WS, bucket=BUCKET, data_prefix="/x/y/")
        assert prefixes[0] == f"s3://{BUCKET}/x/y/{WS}/"

    def test_empty_data_prefix_dedupes_with_root_layout(self):
        assert workspace_layout_prefixes(WS, bucket=BUCKET, data_prefix="") == (
            f"s3://{BUCKET}/{WS}/",
            f"s3://{BUCKET}/xylem/iceberg/{NS}/",
        )

    @pytest.mark.parametrize("bucket", ["", "a/b", "b*", "s3://b", "-b"])
    def test_malformed_bucket_fails_closed(self, bucket):
        with pytest.raises(ValueError, match="bucket"):
            workspace_layout_prefixes(WS, bucket=bucket)

    @pytest.mark.parametrize(
        "workspace_id",
        ["", "ws/1", "ws-*", "..", "ws 1", "ws?", "-ws", "ws[1]", "ws-1\n", "ws_1"],
    )
    def test_malformed_workspace_id_fails_closed(self, workspace_id):
        with pytest.raises(ValueError, match="workspace id"):
            workspace_layout_prefixes(workspace_id, bucket=BUCKET)

    @pytest.mark.parametrize("workspace_id", ["xylem", "iceberg"])
    def test_workspace_id_naming_a_shared_prefix_is_refused(self, workspace_id):
        """``xylem`` would own ``s3://b/xylem/`` — every workspace's data."""
        with pytest.raises(ValueError, match="workspace id"):
            workspace_layout_prefixes(workspace_id, bucket=BUCKET)

    @pytest.mark.parametrize("workspace_id", ["ws-0123456789ab", "ws-1", "ws-a"])
    def test_workspace_id_matches_the_workspace_model(self, workspace_id):
        Workspace(id=workspace_id, name="w")
        assert workspace_layout_prefixes(workspace_id, bucket=BUCKET)

    def test_iceberg_naming_shares_the_definition(self):
        assert workspace_namespace(WS) == NS
        assert IcebergTableNaming.namespace(WS) == NS
        assert IcebergCatalogConfig.warehouse_for_bucket(BUCKET) == (
            f"s3://{BUCKET}/{ICEBERG_WAREHOUSE_PREFIX}"
        )


class TestInsideLayouts:
    @pytest.mark.parametrize(
        "location",
        [
            f"s3://{BUCKET}/xylem/{WS}/roots-platform-analytics/abc.parquet",
            f"s3://{BUCKET}/xylem/{WS}/uploads/abc.html",
            f"s3://{BUCKET}/xylem/iceberg/{NS}/roots_esri_abc",
            f"s3://{BUCKET}/xylem/iceberg/{NS}/roots_esri_abc/",
            f"s3://{BUCKET}/xylem/iceberg/{NS}/t/metadata/v1.metadata.json",
            f"s3://{BUCKET}/{WS}/ais/**/*.parquet",
            f"s3://{BUCKET}/{WS}/ais/year=*/month=*/*.parquet",
            f"s3://{BUCKET}/{WS}/feed/key=a%20b/part-0.parquet",
            f"s3://{BUCKET}/xylem/{WS}/*",
        ],
    )
    def test_accepted(self, location):
        assert _check(location)
        require_in_workspace_layouts(location, workspace_id=WS, bucket=BUCKET)


class TestOutsideLayouts:
    @pytest.mark.parametrize(
        "location",
        [
            # another workspace, in each layout
            f"s3://{BUCKET}/xylem/{OTHER}/src/a.parquet",
            f"s3://{BUCKET}/xylem/iceberg/{OTHER.replace('-', '_')}/t",
            f"s3://{BUCKET}/{OTHER}/feed/*.parquet",
            # the workspace segment somewhere other than a layout
            f"s3://{BUCKET}/xylem/data/{WS}/src/a.parquet",
            f"s3://{BUCKET}/{OTHER}/{WS}/a.parquet",
            f"s3://{BUCKET}/predictors/{WS}/model.tar.gz",
            f"s3://{BUCKET}/xylem/iceberg/{WS}/t",
            # a prefix of the workspace id is not the workspace
            f"s3://{BUCKET}/xylem/{WS}0/a.parquet",
            f"s3://{BUCKET}/{WS[:-1]}/a.parquet",
            # the layout root itself, not something inside it
            f"s3://{BUCKET}/xylem/{WS}/",
            f"s3://{BUCKET}/xylem/{WS}",
            f"s3://{BUCKET}/{WS}",
        ],
    )
    def test_refused(self, location):
        assert not _check(location)
        with pytest.raises(ValueError, match="workspace namespace"):
            require_in_workspace_layouts(location, workspace_id=WS, bucket=BUCKET)

    @pytest.mark.parametrize(
        "location",
        [
            # globs before the workspace segment
            f"s3://{BUCKET}/*/{WS}/a.parquet",
            f"s3://{BUCKET}/xylem/*/a.parquet",
            f"s3://{BUCKET}/xylem/ws-*/a.parquet",
            f"s3://{BUCKET}/**/a.parquet",
            f"s3://{BUCKET}/xylem/{WS[:-1]}?/a.parquet",
            f"s3://{BUCKET}/xylem/{WS[:-1]}[ab]/a.parquet",
            f"s3://{BUCKET}/xylem/iceberg/*/t",
        ],
    )
    def test_glob_cannot_reach_the_workspace_segment(self, location):
        assert not _check(location)


class TestNonCanonical:
    @pytest.mark.parametrize(
        ("location", "reason"),
        [
            ("", "empty"),
            (f"S3://{BUCKET}/xylem/{WS}/a", "S3 URI"),
            (f"s3a://{BUCKET}/xylem/{WS}/a", "S3 URI"),
            (f"/xylem/{WS}/a.parquet", "S3 URI"),
            (f"file:///{BUCKET}/xylem/{WS}/a", "S3 URI"),
            ("s3://", "bucket and key"),
            (f"s3://{BUCKET}", "bucket and key"),
            (f"s3://{BUCKET}/", "bucket and key"),
            (f"s3:///xylem/{WS}/a", "bucket and key"),
            (f"s3://other/xylem/{WS}/a.parquet", "storage bucket"),
            (f"s3://{BUCKET}.evil/xylem/{WS}/a", "storage bucket"),
            (f"s3://{BUCKET}:443/xylem/{WS}/a", "storage bucket"),
            (f"s3://user@{BUCKET}/xylem/{WS}/a", "storage bucket"),
            (f"s3://{BUCKET}//xylem/{WS}/a", "Empty path segments"),
            (f"s3://{BUCKET}/xylem//{WS}/a", "Empty path segments"),
            (f"s3://{BUCKET}/xylem/{WS}//a", "Empty path segments"),
            (f"s3://{BUCKET}/xylem/{WS}/a//", "Empty path segments"),
            (f"s3://{BUCKET}/xylem/{WS}/../{OTHER}/a", "traversal"),
            (f"s3://{BUCKET}/xylem/{WS}/..", "traversal"),
            (f"s3://{BUCKET}/xylem/{WS}/./a", "traversal"),
            (f"s3://{BUCKET}/xylem/{WS}/%2e%2e/{OTHER}/a", "Encoded"),
            (f"s3://{BUCKET}/xylem/{WS}/%2E%2E%2F{OTHER}/a", "Encoded"),
            (f"s3://{BUCKET}/xylem/{WS}/..%5c{OTHER}", "Encoded"),
            (f"s3://{BUCKET}/xylem/{WS}/a\\..\\b", "backslash"),
        ],
    )
    def test_refused_with_reason(self, location, reason):
        with pytest.raises(ValueError, match=reason):
            require_in_workspace_layouts(location, workspace_id=WS, bucket=BUCKET)
        assert not _check(location)

    def test_message_does_not_echo_the_location(self):
        location = f"s3://{BUCKET}/xylem/{OTHER}/secret-name.parquet"
        with pytest.raises(ValueError) as exc:
            require_in_workspace_layouts(location, workspace_id=WS, bucket=BUCKET)
        assert OTHER not in str(exc.value)
        assert "secret-name" not in str(exc.value)

    def test_unconfigured_bucket_refuses_everything(self):
        with pytest.raises(ValueError, match="bucket"):
            require_in_workspace_layouts(
                f"s3://{BUCKET}/xylem/{WS}/a.parquet", workspace_id=WS, bucket=""
            )

    def test_missing_workspace_refuses_everything(self):
        assert not is_in_workspace_layouts(
            f"s3://{BUCKET}/xylem//a.parquet", workspace_id="", bucket=BUCKET
        )


class TestSinglePrefix:
    """The data layout alone, for checks narrower than all three layouts."""

    def test_data_prefix_is_the_first_layout(self):
        prefix = workspace_data_prefix(WS, bucket=BUCKET)
        assert prefix == f"s3://{BUCKET}/xylem/{WS}/"
        assert workspace_layout_prefixes(WS, bucket=BUCKET)[0] == prefix

    def test_empty_data_prefix_is_the_bucket_root_layout(self):
        assert workspace_data_prefix(WS, bucket=BUCKET, data_prefix="/") == (
            f"s3://{BUCKET}/{WS}/"
        )

    @pytest.mark.parametrize(
        "location",
        [
            f"s3://{BUCKET}/xylem/{WS}//a.parquet",
            f"s3://{BUCKET}/xylem/{WS}/../{OTHER}/a.parquet",
            f"s3://{BUCKET}/xylem/{WS}/%2e%2e/{OTHER}/a.parquet",
            f"s3://{BUCKET}/xylem/{WS}/a\\..\\b",
            f"s3://{BUCKET}/xylem/{WS}/",
            f"s3://{BUCKET}/xylem/{WS}0/a.parquet",
        ],
    )
    def test_refuses_what_the_layout_check_refuses(self, location):
        prefix = workspace_data_prefix(WS, bucket=BUCKET)
        assert not is_under_prefix(location, prefix)
        assert not _check(location)

    def test_accepts_an_object_and_a_directory_inside(self):
        prefix = workspace_data_prefix(WS, bucket=BUCKET)
        assert is_under_prefix(f"{prefix}src/a.parquet", prefix)
        assert is_under_prefix(f"{prefix}src/tbl/", prefix.rstrip("/"))

    @pytest.mark.parametrize("prefix", ["", "/", "s3://", "/etc"])
    def test_non_s3_prefix_admits_nothing(self, prefix):
        assert not is_under_prefix("/etc/passwd", prefix)
        assert not is_under_prefix("s3://b/k", prefix)
