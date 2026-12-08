"""Tests for workspace-scoped S3 location validation."""

import pytest

from fangorn.heartwood.enums import DataStructure, TableFormat
from fangorn.xylem.domain.exceptions import ObjectLocationDeniedException
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.location_validation import (
    check_workspace_location,
    validate_stored_location,
    validate_workspace_location,
    workspace_read_expr,
)

BUCKET = "fangorn-datastore"
PREFIX = "xylem"
WORKSPACE = "ws-0123456789ab"
WS_NS = "ws_0123456789ab"
OTHER = "ws-ba9876543210"


class TestValidateWorkspaceLocation:
    """Tests for validate_workspace_location."""

    def test_valid_location(self):
        validate_workspace_location(
            f"s3://fangorn-datastore/xylem/{WORKSPACE}/source/data.parquet",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )

    def test_valid_location_nested_path(self):
        validate_workspace_location(
            f"s3://fangorn-datastore/xylem/{WORKSPACE}/ingest/sub/dir/file.csv",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )

    def test_valid_glob_pattern(self):
        validate_workspace_location(
            f"s3://fangorn-datastore/xylem/{WORKSPACE}/test-source/**/*.parquet",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )

    def test_wrong_bucket_raises(self):
        with pytest.raises(ValueError, match="workspace storage bucket"):
            validate_workspace_location(
                f"s3://evil-bucket/xylem/{WORKSPACE}/src/data.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_cross_tenant_prefix_raises(self):
        with pytest.raises(ValueError, match="workspace namespace"):
            validate_workspace_location(
                f"s3://fangorn-datastore/xylem/{OTHER}/stolen/data.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_path_traversal_raises(self):
        with pytest.raises(ValueError):
            validate_workspace_location(
                f"s3://fangorn-datastore/xylem/{WORKSPACE}/../{OTHER}/stolen.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_triple_slash_raises(self):
        with pytest.raises(ValueError, match="bucket and key"):
            validate_workspace_location(
                f"s3:///fangorn-datastore/xylem/{WORKSPACE}/data.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_empty_location_raises(self):
        with pytest.raises(ValueError, match="cannot be empty"):
            validate_workspace_location(
                "",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_non_s3_uri_raises(self):
        with pytest.raises(ValueError, match="S3 URI"):
            validate_workspace_location(
                "https://example.com/data.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_missing_key_raises(self):
        with pytest.raises(ValueError, match="bucket and key"):
            validate_workspace_location(
                "s3://fangorn-datastore",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_prefix_without_workspace_raises(self):
        with pytest.raises(ValueError, match="workspace namespace"):
            validate_workspace_location(
                "s3://fangorn-datastore/xylem/data.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_valid_iceberg_underscore_workspace(self):
        """Iceberg namespace uses underscored workspace ID."""
        validate_workspace_location(
            f"s3://fangorn-datastore/xylem/iceberg/{WS_NS}/roots_aspen_plan_abc",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )

    def test_valid_bucket_root_layout(self):
        """Registered glob datasets and demo feeds live under ``<ws>/`` at the root."""
        validate_workspace_location(
            f"s3://fangorn-datastore/{WORKSPACE}/ais/year=*/*.parquet",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )

    def test_custom_data_prefix(self):
        validate_workspace_location(
            f"s3://fangorn-datastore/custom/{WORKSPACE}/src/data.parquet",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix="custom",
        )

    @pytest.mark.parametrize(
        "location",
        [
            # Accepted before the layouts were pinned: the workspace segment
            # anywhere in the key was enough.
            f"s3://fangorn-datastore/xylem/data/{WORKSPACE}/src/data.parquet",
            f"s3://fangorn-datastore/roots-aspen/{WORKSPACE}/x/plan.parquet",
            f"s3://fangorn-datastore/{OTHER}/{WORKSPACE}/data.parquet",
            f"s3://fangorn-datastore/xylem/iceberg/{WORKSPACE}/table",
            f"s3://fangorn-datastore/predictors/{WORKSPACE}/model",
        ],
    )
    def test_workspace_segment_outside_a_layout_raises(self, location):
        with pytest.raises(ValueError, match="workspace namespace"):
            validate_workspace_location(
                location,
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    @pytest.mark.parametrize(
        "location",
        [
            f"s3://fangorn-datastore/xylem//{WORKSPACE}/data.parquet",
            f"s3://fangorn-datastore/xylem/{WORKSPACE}//data.parquet",
        ],
    )
    def test_empty_segment_raises(self, location):
        with pytest.raises(ValueError, match="Empty path segments"):
            validate_workspace_location(
                location,
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    @pytest.mark.parametrize(
        "location",
        [
            f"s3://fangorn-datastore/*/{WORKSPACE}/src/data.parquet",
            f"s3://fangorn-datastore/**/{WORKSPACE}/src/data.parquet",
            f"s3://fangorn-datastore/xylem/ws-?/{WORKSPACE}/src/data.parquet",
            f"s3://fangorn-datastore/xylem/[a-z]s-2/{WORKSPACE}/data.parquet",
            f"s3://fangorn-datastore/xylem/*/iceberg/{WS_NS}/table",
            f"s3://fangorn-datastore/xylem/{WORKSPACE[:-1]}?/data.parquet",
        ],
    )
    def test_glob_before_workspace_segment_raises(self, location):
        """A glob ahead of the workspace segment matches other workspaces."""
        with pytest.raises(ValueError, match="workspace namespace"):
            validate_workspace_location(
                location,
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )

    def test_glob_spanning_workspaces_raises(self):
        with pytest.raises(ValueError, match="workspace namespace"):
            validate_workspace_location(
                "s3://fangorn-datastore/xylem/**/*.parquet",
                expected_bucket=BUCKET,
                workspace_id=WORKSPACE,
                data_prefix=PREFIX,
            )


class TestCheckWorkspaceLocation:
    """Tests for the non-raising bool wrapper."""

    def test_valid_returns_true(self):
        assert check_workspace_location(
            f"s3://fangorn-datastore/xylem/{WORKSPACE}/src/data.parquet",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )

    def test_invalid_returns_false(self):
        assert not check_workspace_location(
            f"s3://evil-bucket/xylem/{WORKSPACE}/src/data.parquet",
            expected_bucket=BUCKET,
            workspace_id=WORKSPACE,
            data_prefix=PREFIX,
        )


def _meta(location: str, workspace_id: str = WORKSPACE) -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="ds-1",
        workspace_id=workspace_id,
        source="src",
        structure=DataStructure.STRUCTURED,
        table_format=TableFormat.PARQUET,
        location=location,
    )


class TestStoredLocation:
    """Tests for the read-side check of a catalogued location."""

    @pytest.mark.parametrize(
        "location",
        [
            f"s3://fangorn-datastore/xylem/{OTHER}/src/data.parquet",
            f"s3://evil-bucket/xylem/{WORKSPACE}/src/data.parquet",
            "s3://fangorn-datastore/xylem/*/src/data.parquet",
            "",
        ],
        ids=["other-workspace", "other-bucket", "glob-across-workspaces", "empty"],
    )
    def test_foreign_location_is_denied(self, location):
        with pytest.raises(ObjectLocationDeniedException, match="Location denied"):
            validate_stored_location(
                _meta(location), expected_bucket=BUCKET, data_prefix=PREFIX
            )
        with pytest.raises(ObjectLocationDeniedException):
            workspace_read_expr(
                _meta(location), expected_bucket=BUCKET, data_prefix=PREFIX
            )

    def test_checked_against_owning_workspace(self):
        meta = _meta(
            f"s3://fangorn-datastore/xylem/{OTHER}/src/data.parquet",
            workspace_id=OTHER,
        )
        validate_stored_location(meta, expected_bucket=BUCKET, data_prefix=PREFIX)

    def test_read_expr_for_own_location(self):
        location = f"s3://fangorn-datastore/xylem/{WORKSPACE}/src/data.parquet"
        expr = workspace_read_expr(
            _meta(location), expected_bucket=BUCKET, data_prefix=PREFIX
        )
        assert expr.startswith("read_parquet(")
        assert location in expr
