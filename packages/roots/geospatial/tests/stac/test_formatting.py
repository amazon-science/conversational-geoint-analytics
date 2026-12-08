"""Tests for STAC response formatting."""

from fangorn.roots.geospatial.stac.models.stac import (
    StacCollectionSummary,
    StacExtent,
    StacItemSummary,
)
from fangorn.roots.geospatial.stac.services.formatting import (
    format_collections,
    format_item_detail,
    format_items,
)


class TestFormatCollections:
    def test_empty(self):
        result = format_collections([])
        assert "No collections found" in result

    def test_single_collection(self):
        summaries = [
            StacCollectionSummary(
                id="sentinel-2-l2a",
                title="Sentinel-2 L2A",
                description="Optical imagery",
                license="proprietary",
                keywords=["satellite"],
                extent=StacExtent(
                    spatial_bbox=[[-180, -90, 180, 90]],
                    temporal_interval=[["2015-06-27T00:00:00Z", None]],
                ),
            )
        ]
        result = format_collections(summaries)

        assert "Sentinel-2 L2A" in result
        assert "`sentinel-2-l2a`" in result
        assert "Optical imagery" in result
        assert "proprietary" in result
        assert "satellite" in result


class TestFormatItems:
    def test_empty(self):
        result = format_items([], "sentinel-2-l2a")
        assert "No items found" in result
        assert "sentinel-2-l2a" in result

    def test_items_with_cloud_cover(self):
        items = [
            StacItemSummary(
                id="scene-001",
                collection="sentinel-2-l2a",
                datetime="2024-06-01T07:23:00Z",
                bbox=[43.5, 12.0, 44.5, 13.0],
                cloud_cover=5.2,
                asset_count=12,
            )
        ]
        result = format_items(items, "sentinel-2-l2a")

        assert "scene-001" in result
        assert "2024-06-01" in result
        assert "5.2%" in result
        assert "12" in result


class TestFormatItemDetail:
    def test_full_item(self):
        feature = {
            "id": "S2A_T38QMD_20240601",
            "collection": "sentinel-2-l2a",
            "bbox": [43.5, 12.0, 44.5, 13.0],
            "geometry": {"type": "Polygon", "coordinates": []},
            "properties": {
                "datetime": "2024-06-01T07:23:00Z",
                "eo:cloud_cover": 5.2,
                "platform": "sentinel-2a",
            },
            "assets": {
                "B04": {
                    "title": "Band 4 (Red)",
                    "type": "image/tiff; application=geotiff",
                    "roles": ["data"],
                    "href": "s3://bucket/B04.tif",
                },
                "thumbnail": {
                    "title": "Thumbnail",
                    "type": "image/png",
                    "roles": ["thumbnail"],
                    "href": "https://example.com/thumb.png",
                },
            },
        }
        result = format_item_detail(feature)

        assert "S2A_T38QMD_20240601" in result
        assert "sentinel-2-l2a" in result
        assert "sentinel-2a" in result
        assert "Band 4 (Red)" in result
        assert "Thumbnail" in result
