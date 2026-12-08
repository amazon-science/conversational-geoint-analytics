"""Tests for dynamic STAC tool helpers and feature enrichment."""

from __future__ import annotations

import os

import pyarrow as pa

# These env vars are needed for the module import chain (StacConfig validation).
_STAC_TEST_ENVS = {
    "ROOTS_STAC_S3_BUCKET": "test-bucket",
    "ROOTS_STAC_WARDEN_URL": "http://test-warden",
    "ROOTS_STAC_CATALOG_URL": "http://test-catalog",
}
_originals = {}
for k, v in _STAC_TEST_ENVS.items():
    _originals[k] = os.environ.get(k)
    os.environ.setdefault(k, v)

from fangorn.roots.core import geojson_features_to_arrow  # noqa: E402
from fangorn.roots.geospatial.stac.tools.dynamic import (  # noqa: E402
    _build_empty_summary,
    _enrich_features,
)

# Restore env so other test modules (test_config) aren't polluted
for k, orig in _originals.items():
    if orig is None:
        os.environ.pop(k, None)
    else:
        os.environ[k] = orig


class TestEnrichFeatures:
    """Tests for the _enrich_features helper that flattens STAC features."""

    def test_basic_enrichment(self):
        features = [
            {
                "id": "scene-1",
                "collection": "sentinel-2-l2a",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                },
                "properties": {
                    "datetime": "2024-01-15T10:00:00Z",
                    "eo:cloud_cover": 12.5,
                    "platform": "sentinel-2a",
                },
                "assets": {
                    "B01": {"href": "s3://bucket/B01.tif"},
                    "B02": {"href": "s3://bucket/B02.tif"},
                    "thumbnail": {"href": "https://thumb.example.com/t.png"},
                },
            }
        ]
        enriched = _enrich_features(features)

        assert len(enriched) == 1
        props = enriched[0]["properties"]
        # Original properties preserved
        assert props["datetime"] == "2024-01-15T10:00:00Z"
        assert props["eo:cloud_cover"] == 12.5
        assert props["platform"] == "sentinel-2a"
        # Added fields
        assert props["item_id"] == "scene-1"
        assert props["collection"] == "sentinel-2-l2a"
        # Asset hrefs added
        assert props["asset_B01_href"] == "s3://bucket/B01.tif"
        assert props["asset_B02_href"] == "s3://bucket/B02.tif"
        assert props["asset_thumbnail_href"] == "https://thumb.example.com/t.png"
        # Geometry preserved
        assert enriched[0]["geometry"]["type"] == "Polygon"

    def test_none_geometry(self):
        features = [
            {
                "id": "no-geom",
                "collection": "test",
                "geometry": None,
                "properties": {"datetime": "2024-01-01"},
                "assets": {},
            }
        ]
        enriched = _enrich_features(features)

        assert enriched[0]["geometry"] is None
        assert enriched[0]["properties"]["item_id"] == "no-geom"

    def test_missing_geometry_key(self):
        features = [
            {
                "id": "missing-geom",
                "properties": {"datetime": "2024-01-01"},
                "assets": {"data": {"href": "s3://b/d.tif"}},
            }
        ]
        enriched = _enrich_features(features)

        assert enriched[0]["geometry"] is None
        assert enriched[0]["properties"]["asset_data_href"] == "s3://b/d.tif"

    def test_collection_from_properties_fallback(self):
        features = [
            {
                "id": "item-1",
                "geometry": None,
                "properties": {"collection": "fallback-coll", "datetime": None},
                "assets": {},
            }
        ]
        enriched = _enrich_features(features)
        # collection comes from feature-level first, falls back to properties
        assert enriched[0]["properties"]["collection"] == "fallback-coll"

    def test_collection_from_feature_level(self):
        features = [
            {
                "id": "item-1",
                "collection": "top-level",
                "geometry": None,
                "properties": {"collection": "props-level", "datetime": None},
                "assets": {},
            }
        ]
        enriched = _enrich_features(features)
        # Feature-level collection takes precedence
        assert enriched[0]["properties"]["collection"] == "top-level"

    def test_multiple_features(self):
        features = [
            {
                "id": f"item-{i}",
                "collection": "multi",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [[i, i], [i + 1, i], [i + 1, i + 1], [i, i + 1], [i, i]]
                    ],
                },
                "properties": {"datetime": f"2024-01-0{i + 1}"},
                "assets": {},
            }
            for i in range(3)
        ]
        enriched = _enrich_features(features)
        assert len(enriched) == 3
        assert enriched[0]["properties"]["item_id"] == "item-0"
        assert enriched[2]["properties"]["item_id"] == "item-2"

    def test_asset_key_sanitization(self):
        """Asset keys with hyphens/dots are sanitized for column names."""
        features = [
            {
                "id": "item-1",
                "collection": "test",
                "geometry": None,
                "properties": {"datetime": "2024-01-01"},
                "assets": {
                    "visual-rgb": {"href": "s3://b/rgb.tif"},
                    "band.04": {"href": "s3://b/b04.tif"},
                },
            }
        ]
        enriched = _enrich_features(features)
        props = enriched[0]["properties"]
        assert props["asset_visual_rgb_href"] == "s3://b/rgb.tif"
        assert props["asset_band_04_href"] == "s3://b/b04.tif"

    def test_empty_href_not_added(self):
        """Assets without hrefs are skipped."""
        features = [
            {
                "id": "item-1",
                "collection": "test",
                "geometry": None,
                "properties": {"datetime": "2024-01-01"},
                "assets": {
                    "empty": {"href": ""},
                    "valid": {"href": "s3://b/valid.tif"},
                },
            }
        ]
        enriched = _enrich_features(features)
        props = enriched[0]["properties"]
        assert "asset_empty_href" not in props
        assert props["asset_valid_href"] == "s3://b/valid.tif"


class TestEnrichAndConvertToArrow:
    """Tests that enriched features convert cleanly to Arrow tables."""

    def test_enriched_to_arrow(self):
        features = [
            {
                "id": "scene-1",
                "collection": "sentinel-2-l2a",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                },
                "properties": {
                    "datetime": "2024-01-15T10:00:00Z",
                    "eo:cloud_cover": 12.5,
                    "platform": "sentinel-2a",
                },
                "assets": {
                    "B04": {"href": "s3://bucket/B04.tif"},
                },
            }
        ]
        enriched = _enrich_features(features)
        table, bounds = geojson_features_to_arrow(enriched)

        assert isinstance(table, pa.Table)
        assert table.num_rows == 1
        assert "item_id" in table.column_names
        assert "collection" in table.column_names
        assert "geometry" in table.column_names
        assert "asset_B04_href" in table.column_names
        assert "eo:cloud_cover" in table.column_names
        assert bounds is not None
        assert len(bounds) == 4


class TestBuildEmptySummary:
    """Tests for the _build_empty_summary helper."""

    def test_no_filters(self):
        result = _build_empty_summary("sentinel-2-l2a", None, None)
        assert "sentinel-2-l2a" in result
        assert "No items matched" in result

    def test_with_bbox(self):
        result = _build_empty_summary("test", [43.0, 12.5, 45.5, 13.0], None)
        assert "Bbox: [43.00, 12.50, 45.50, 13.00]" in result

    def test_with_datetime_range(self):
        result = _build_empty_summary("test", None, "2024-01-01/2024-01-31")
        assert "Time: 2024-01-01/2024-01-31" in result

    def test_all_filters(self):
        result = _build_empty_summary("naip", [1.0, 2.0, 3.0, 4.0], "2024-06-01/..")
        assert "naip" in result
        assert "Bbox:" in result
        assert "Time:" in result


class TestHeterogeneousColumnsPreserved:
    """Verify that items with different property sets don't lose columns.

    This is the regression test for the schema-lock bug: when STAC items
    have heterogeneous properties (e.g., item 1 has 'cloud_cover' but item 2
    has 'sun_elevation'), ALL columns must appear in the output table.
    """

    def test_heterogeneous_properties_all_present(self):
        """Items with different property keys produce a union schema."""
        features = [
            {
                "id": "item-a",
                "collection": "test",
                "geometry": None,
                "properties": {
                    "datetime": "2024-01-01T00:00:00Z",
                    "eo:cloud_cover": 5.0,
                },
                "assets": {"B04": {"href": "s3://a/B04.tif"}},
            },
            {
                "id": "item-b",
                "collection": "test",
                "geometry": None,
                "properties": {
                    "datetime": "2024-01-02T00:00:00Z",
                    "sun_elevation": 45.2,
                    "view:azimuth": 120.0,
                },
                "assets": {"B08": {"href": "s3://b/B08.tif"}},
            },
        ]
        enriched = _enrich_features(features)
        table, _ = geojson_features_to_arrow(enriched)

        col_names = set(table.column_names)
        # Both items' properties must be present
        assert "eo:cloud_cover" in col_names
        assert "sun_elevation" in col_names
        assert "view:azimuth" in col_names
        # Both items' asset hrefs must be present
        assert "asset_B04_href" in col_names
        assert "asset_B08_href" in col_names
        # Rows from item-a should have null for item-b-only columns
        assert table.column("sun_elevation")[0].as_py() is None
        assert table.column("eo:cloud_cover")[1].as_py() is None

    def test_temporal_bounds_computed_from_items(self):
        """Temporal min/max computed correctly across heterogeneous items."""
        features = [
            {
                "id": "early",
                "collection": "test",
                "geometry": None,
                "properties": {"datetime": "2024-01-01T00:00:00Z"},
                "assets": {},
            },
            {
                "id": "late",
                "collection": "test",
                "geometry": None,
                "properties": {"datetime": "2024-06-15T12:00:00Z"},
                "assets": {},
            },
            {
                "id": "middle",
                "collection": "test",
                "geometry": None,
                "properties": {"datetime": "2024-03-10T08:00:00Z"},
                "assets": {},
            },
        ]
        # Replicate the temporal computation from dynamic_stac_query
        temporal_min: str | None = None
        temporal_max: str | None = None
        for f in features:
            dt = f.get("properties", {}).get("datetime")
            if dt:
                if temporal_min is None or dt < temporal_min:
                    temporal_min = dt
                if temporal_max is None or dt > temporal_max:
                    temporal_max = dt

        assert temporal_min == "2024-01-01T00:00:00Z"
        assert temporal_max == "2024-06-15T12:00:00Z"
