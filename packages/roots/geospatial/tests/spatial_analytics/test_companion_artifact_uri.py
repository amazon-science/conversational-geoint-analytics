"""Companion artifacts are loaded as models, so their key must stay in the workspace.

``companion_artifact_uri`` builds the key from the caller's workspace and the
dataset id; the id is the one caller-controlled part, so the resulting URI must
be canonical and inside this server's prefix for the caller's workspace.
"""

from __future__ import annotations

import os

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.utils import is_in_workspace_layouts

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from fangorn.roots.core.storage import DatasetStorage  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
    companion_artifact_uri,  # noqa: E402
)

WS = "ws-0123456789ab"


@pytest.fixture
def storage() -> DatasetStorage:
    return DatasetStorage(
        bucket="test-bucket",
        prefix="xylem",
        source_name="roots-geospatial-spatial-analytics",
    )


class TestCompanionArtifactUri:
    def test_key_is_inside_the_callers_workspace(self, storage):
        uri = companion_artifact_uri(storage, "kde-1", WS, ".kde.npz")
        assert uri == (
            f"s3://test-bucket/xylem/{WS}/roots-geospatial-spatial-analytics/kde-1.kde.npz"
        )
        assert is_in_workspace_layouts(uri, workspace_id=WS, bucket="test-bucket")

    @pytest.mark.parametrize(
        "dataset_id",
        [
            "",
            "../../ws-ba9876543210/roots-geospatial-spatial-analytics/kde-1",
            "../roots-geospatial-geoprocessing/kde-1",
            "a/../../../ws-ba9876543210/x",
            "a\\b",
            "%2e%2e/%2e%2e/ws-ba9876543210/x",
            "a%2fb",
            "a//b",
        ],
    )
    def test_id_that_could_leave_the_workspace_is_refused(self, storage, dataset_id):
        with pytest.raises(McpError):
            companion_artifact_uri(storage, dataset_id, WS, ".kde.npz")

    @pytest.mark.parametrize("dataset_id", ["a/b", "kde-*", "100%", ".."])
    def test_literal_key_inside_the_workspace_is_allowed(self, storage, dataset_id):
        """Containment, not a character denylist, decides: these stay put."""
        uri = companion_artifact_uri(storage, dataset_id, WS, ".kde.npz")
        assert uri.startswith(
            f"s3://test-bucket/xylem/{WS}/roots-geospatial-spatial-analytics/"
        )

    def test_storage_without_a_boundary_refuses(self):
        storage = DatasetStorage(
            bucket="", prefix="xylem", source_name="roots-geospatial-spatial-analytics"
        )
        with pytest.raises(McpError):
            companion_artifact_uri(storage, "kde-1", WS, ".kde.npz")
