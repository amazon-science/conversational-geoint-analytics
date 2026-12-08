"""Tests for STAC Pydantic models."""

from fangorn.roots.geospatial.stac.models.stac import (
    StacCollectionSummary,
    StacExtent,
    StacItemSummary,
)


class TestStacExtent:
    def test_from_stac(self):
        raw = {
            "spatial": {"bbox": [[-180, -90, 180, 90]]},
            "temporal": {"interval": [["2015-06-27T00:00:00Z", None]]},
        }
        extent = StacExtent.from_stac(raw)

        assert extent.spatial_bbox == [[-180, -90, 180, 90]]
        assert extent.temporal_interval == [["2015-06-27T00:00:00Z", None]]

    def test_from_stac_empty(self):
        extent = StacExtent.from_stac({})
        assert extent.spatial_bbox is None
        assert extent.temporal_interval is None


class TestStacCollectionSummary:
    def test_from_stac_full(self):
        raw = {
            "id": "sentinel-2-l2a",
            "title": "Sentinel-2 Level-2A",
            "description": "Global optical imagery at 10m resolution",
            "license": "proprietary",
            "keywords": ["satellite", "optical", "sentinel"],
            "extent": {
                "spatial": {"bbox": [[-180, -90, 180, 90]]},
                "temporal": {"interval": [["2015-06-27T00:00:00Z", None]]},
            },
        }
        summary = StacCollectionSummary.from_stac(raw)

        assert summary.id == "sentinel-2-l2a"
        assert summary.title == "Sentinel-2 Level-2A"
        assert summary.description == "Global optical imagery at 10m resolution"
        assert summary.license == "proprietary"
        assert "satellite" in summary.keywords
        assert summary.extent is not None
        assert summary.extent.spatial_bbox == [[-180, -90, 180, 90]]

    def test_from_stac_minimal(self):
        raw = {"id": "test-collection"}
        summary = StacCollectionSummary.from_stac(raw)

        assert summary.id == "test-collection"
        assert summary.title is None
        assert summary.extent is None
        assert summary.keywords == []


class TestStacItemSummary:
    def test_from_feature(self):
        feature = {
            "id": "S2A_T38QMD_20240601",
            "collection": "sentinel-2-l2a",
            "bbox": [43.5, 12.0, 44.5, 13.0],
            "geometry": {"type": "Polygon", "coordinates": []},
            "properties": {
                "datetime": "2024-06-01T07:23:00Z",
                "eo:cloud_cover": 12.5,
                "platform": "sentinel-2a",
            },
            "assets": {"B02": {}, "B03": {}, "B04": {}, "thumbnail": {}},
        }
        item = StacItemSummary.from_feature(feature)

        assert item.id == "S2A_T38QMD_20240601"
        assert item.collection == "sentinel-2-l2a"
        assert item.datetime == "2024-06-01T07:23:00Z"
        assert item.bbox == [43.5, 12.0, 44.5, 13.0]
        assert item.cloud_cover == 12.5
        assert item.asset_count == 4
        assert "platform" in item.properties_keys

    def test_from_feature_minimal(self):
        feature = {
            "id": "item-1",
            "properties": {},
            "assets": {},
        }
        item = StacItemSummary.from_feature(feature)

        assert item.id == "item-1"
        assert item.collection is None
        assert item.datetime is None
        assert item.cloud_cover is None
        assert item.asset_count == 0
