"""Tests for the roots spatial_analytics integration layer.

Verifies that:
1. The services/__init__.py re-exports resolve correctly
2. The lifespan wires storage with this server's own source name
3. All tool modules can be imported (MCP registration succeeds)

The ``detect_cycles`` adapter is covered in ``test_patterns_tools.py``
(``TestDetectCyclesAdapter``), which asserts the full returned dict rather than
key presence; the weaker copy that used to live here was removed as part of #742.
"""

import asyncio
import os
from unittest.mock import AsyncMock, patch

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://localhost:8010")

import pandas as pd

from ._state import restore_app_state  # noqa: F401


class TestServicesReExports:
    """Verify services/__init__.py properly re-exports from fangorn.roots.geospatial.science."""

    def test_resolve_col(self):
        from fangorn.roots.geospatial.spatial_analytics.services import resolve_col

        df = pd.DataFrame({"TIMESTAMP": [1], "lat": [2]})
        assert resolve_col(df, "TIMESTAMP") == "TIMESTAMP"
        assert resolve_col(df, "timestamp") == "TIMESTAMP"  # case-insensitive
        assert resolve_col(df, "lat") == "lat"

    def test_resolve_col_missing_raises_descriptive_error(self):
        """A missing required column raises a message that names the column,
        lists what IS present, and points at the *_col override — so a caller
        (or an agent) can self-heal in one step instead of hitting a cryptic
        ``KeyError: 'latitude'`` later at ``df[col]`` access."""
        import pytest

        from fangorn.roots.geospatial.spatial_analytics.services import resolve_col

        df = pd.DataFrame({"LAT": [1.0], "LON": [2.0], "CRAFT_ID": ["a"]})
        with pytest.raises(KeyError) as exc:
            resolve_col(df, "latitude")
        msg = str(exc.value)
        assert "latitude" in msg
        assert "LAT" in msg and "LON" in msg  # available columns surfaced
        assert "_col" in msg  # points at the override

    def test_resolve_col_optional_returns_name_unchanged(self):
        """``required=False`` preserves the old passthrough for sites that
        resolve a column up front but only use it on some code paths."""
        from fangorn.roots.geospatial.spatial_analytics.services import resolve_col

        df = pd.DataFrame({"LAT": [1.0]})
        assert resolve_col(df, "speed", required=False) == "speed"

    def test_signal_functions_accessible(self):
        from fangorn.roots.geospatial.spatial_analytics.services import (
            analyze_circular,
            analyze_distribution,
            analyze_periodicity,
            analyze_spatial,
            analyze_trend,
            estimate_bandwidth,
        )

        assert callable(analyze_periodicity)
        assert callable(analyze_spatial)
        assert callable(analyze_circular)
        assert callable(analyze_distribution)
        assert callable(analyze_trend)
        assert callable(estimate_bandwidth)


class TestStorageWiring:
    """The lifespan must build storage with this server's own source name.

    ``source_name`` is the third segment of every output S3 key
    (``{prefix}/{workspace_id}/{source_name}/{dataset_id}.parquet``), so it
    decides where this server's datasets land and where a consumer looks for
    them. It is wired once, in the lifespan, and nothing downstream re-checks it.

    Pinned here because the test that appeared to cover it did not. Until #742,
    ``test_corroboration.py`` asserted the path convention against
    ``roots-geospatial-geoprocessing`` — the name from before the tool moved to this server in
    5200f4bd. It passed because it constructed its own ``DatasetStorage`` with
    that value and asserted it back, so the real wiring was free to disagree,
    and did.
    """

    def test_lifespan_registers_storage_under_the_spatial_analytics_source_name(self):
        from fangorn.roots.geospatial.spatial_analytics.app import app, lifespan

        with (
            patch(
                "fangorn.roots.geospatial.spatial_analytics.app.StorageFactory"
            ) as factory,
            patch(
                "fangorn.roots.geospatial.spatial_analytics.app.AsyncDuckDBPool"
            ) as pool,
            patch("fangorn.roots.geospatial.spatial_analytics.app.CorrelationService"),
        ):
            pool.return_value.shutdown = AsyncMock()

            async def run() -> None:
                async with lifespan(app):
                    pass

            asyncio.run(run())

        assert factory.from_config.call_count == 1
        assert factory.from_config.call_args.kwargs["source_name"] == (
            "roots-geospatial-spatial-analytics"
        )

    def test_source_name_reaches_the_output_path(self):
        """The wired name is what a consumer sees in the key, not just a kwarg."""
        from fangorn.roots.core import DatasetStorage

        storage = DatasetStorage(
            bucket="b", prefix="xylem", source_name="roots-geospatial-spatial-analytics"
        )
        assert storage.get_output_location("ws-1", "tc-1") == (
            "s3://b/xylem/ws-1/roots-geospatial-spatial-analytics/tc-1.parquet"
        )


class TestToolRegistration:
    """Verify all tool modules import successfully."""

    def test_all_tools_register(self):
        import fangorn.roots.geospatial.spatial_analytics.tools  # noqa: F401
        from fangorn.roots.geospatial.spatial_analytics.app import app

        tool_names = list(app._tool_manager._tools.keys())
        assert len(tool_names) == 20

        # Verify key tools are present
        expected = [
            "AnalyzeSignal",
            "BuildKDE",
            "FindHotspots",
            "EvaluateDensity",
            "SegmentTracks",
            "TagVisits",
            "ExtractCorridors",
            "AnalyzeDwell",
            "BuildODMatrix",
            "ScoreAnomaly",
            "FindAnomalousEntities",
            "ProfileEntity",
            "DetectCycles",
            "ProfileRegion",
            "CompareDistributions",
            "ScorePattern",
            "SpaceTimeCorroboration",
            "BuildTransitionTable",
            "PredictTrajectory",
            "DetectRouteDeviations",
        ]
        for name in expected:
            assert name in tool_names, f"Missing tool: {name}"
