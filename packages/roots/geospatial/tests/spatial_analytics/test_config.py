"""Tests for the spatial analytics config."""

from fangorn.roots.geospatial.spatial_analytics.config import (
    SpatialAnalyticsWorkerConfig,
)


class TestConfig:
    def test_defaults(self):
        config = SpatialAnalyticsWorkerConfig(
            s3_bucket="test-bucket",
            warden_url="http://warden:8000",
        )
        assert config.server_name == "roots-geospatial-spatial-analytics"
        assert config.s3_prefix == "xylem"
        assert config.max_kde_observations == 500_000

    def test_env_prefix(self):
        assert (
            SpatialAnalyticsWorkerConfig.model_config["env_prefix"]
            == "ROOTS_SPATIAL_ANALYTICS_"
        )
