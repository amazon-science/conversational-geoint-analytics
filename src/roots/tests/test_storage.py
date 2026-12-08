"""Tests for roots common DatasetStorage.

Tests synchronous utility methods only (URI parsing, location generation).
Async S3 operations are integration tests.
"""

import pytest

from fangorn.roots.core.storage import DatasetStorage


@pytest.fixture
def storage():
    """Provide a DatasetStorage instance with test config."""
    return DatasetStorage(
        bucket="test-bucket",
        prefix="xylem",
        source_name="roots-geospatial-esri",
    )


class TestDatasetStorage:
    def test_get_output_location(self, storage):
        location = storage.get_output_location("ws-abc123", "tc-456")
        assert (
            location
            == "s3://test-bucket/xylem/ws-abc123/roots-geospatial-esri/tc-456.parquet"
        )

    def test_get_output_location_different_workspace(self, storage):
        location = storage.get_output_location("ws-xyz", "ds-789")
        assert "ws-xyz" in location
        assert "ds-789" in location

    def test_parse_s3_uri_valid(self, storage):
        bucket, key = storage._parse_s3_uri("s3://my-bucket/path/to/file.parquet")
        assert bucket == "my-bucket"
        assert key == "path/to/file.parquet"

    def test_parse_s3_uri_invalid_scheme(self, storage):
        with pytest.raises(ValueError, match="Invalid S3 URI"):
            storage._parse_s3_uri("http://my-bucket/path")

    def test_parse_s3_uri_no_key(self, storage):
        with pytest.raises(ValueError, match="Invalid S3 URI"):
            storage._parse_s3_uri("s3://my-bucket")

    def test_prefix_stripping(self):
        storage = DatasetStorage(
            bucket="test-bucket",
            prefix="prefix/",
            source_name="roots-geospatial-esri",
        )
        assert storage.prefix == "prefix"

    def test_nested_prefix_is_preserved_verbatim(self):
        """A prefix may itself contain separators, and they must survive into
        the key rather than being collapsed or stripped like a trailing slash."""
        storage = DatasetStorage(
            bucket="my-bucket",
            prefix="custom/prefix",
            source_name="roots-geospatial-esri",
        )
        location = storage.get_output_location("ws-1", "tc-1")
        assert (
            location
            == "s3://my-bucket/custom/prefix/ws-1/roots-geospatial-esri/tc-1.parquet"
        )

    def test_custom_source_name(self):
        storage = DatasetStorage(
            bucket="test-bucket",
            prefix="data",
            source_name="roots-geospatial-ogc",
        )
        location = storage.get_output_location("ws-1", "ds-1")
        assert "roots-geospatial-ogc" in location


class TestWorkspacePrefix:
    def test_bounds_every_output_location(self, storage):
        prefix = storage.workspace_prefix("ws-abc123")
        assert prefix == "s3://test-bucket/xylem/ws-abc123/roots-geospatial-esri/"
        assert storage.get_output_location("ws-abc123", "tc-1").startswith(prefix)

    @pytest.mark.parametrize(
        ("bucket", "workspace_id"),
        [("", "ws-1"), ("test-bucket", "ws-1/../ws-2")],
        ids=["no-bucket", "malformed-workspace"],
    )
    def test_no_boundary_is_none(self, bucket, workspace_id):
        storage = DatasetStorage(bucket=bucket, prefix="xylem", source_name="r")
        assert storage.workspace_prefix(workspace_id) is None

    def test_iceberg_uses_its_parquet_fallback(self, storage):
        from fangorn.heartwood.iceberg import IcebergCatalogConfig
        from fangorn.roots.core.storage import IcebergStorage

        config = IcebergCatalogConfig(
            catalog_uri="sqlite:///:memory:", warehouse="/tmp/warehouse"
        )
        with_fallback = IcebergStorage(
            config=config, source_name="roots-geospatial-esri", parquet_fallback=storage
        )
        without = IcebergStorage(config=config, source_name="roots-geospatial-esri")
        assert with_fallback.workspace_prefix("ws-1") == storage.workspace_prefix(
            "ws-1"
        )
        assert without.workspace_prefix("ws-1") is None
