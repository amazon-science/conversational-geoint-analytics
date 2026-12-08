"""Tests for STAC tool registration manager."""

from __future__ import annotations

import pytest

from fangorn.roots.geospatial.stac.models.stac import StacCollectionMetadata, StacExtent
from fangorn.roots.geospatial.stac.services.tool_registration import (
    StacToolRegistrationManager,
)


@pytest.fixture
def tool_manager():
    return StacToolRegistrationManager()


@pytest.fixture
def sentinel_metadata():
    return StacCollectionMetadata(
        id="sentinel-2-l2a",
        title="Sentinel-2 Level-2A",
        description="Global Sentinel-2 surface reflectance data.",
        extent=StacExtent(
            spatial_bbox=[[-180, -90, 180, 90]],
            temporal_interval=[["2015-06-27T00:00:00Z", None]],
        ),
        item_assets={
            "B01": {"title": "Band 1 - Coastal", "type": "image/tiff"},
            "B02": {"title": "Band 2 - Blue", "type": "image/tiff"},
            "B04": {"title": "Band 4 - Red", "type": "image/tiff"},
        },
        summaries={
            "platform": ["sentinel-2a", "sentinel-2b"],
            "instruments": ["msi"],
        },
        keywords=["satellite", "optical", "msi"],
        license="proprietary",
        queryable_properties=["instruments", "platform"],
    )


@pytest.fixture
def landsat_metadata():
    return StacCollectionMetadata(
        id="landsat-c2-l2",
        title="Landsat Collection 2 Level-2",
        description="Landsat Collection 2 Level-2 surface reflectance.",
        extent=StacExtent(
            spatial_bbox=[[-180, -82, 180, 82]],
            temporal_interval=[["1982-08-22T00:00:00Z", None]],
        ),
        keywords=["landsat", "usgs"],
    )


class TestGenerateToolName:
    def test_basic_hyphenated_id(self, tool_manager):
        assert tool_manager.generate_tool_name("sentinel-2-l2a") == "Sentinel2L2a"

    def test_another_hyphenated_id(self, tool_manager):
        assert tool_manager.generate_tool_name("landsat-c2-l2") == "LandsatC2L2"

    def test_underscore_id(self, tool_manager):
        assert tool_manager.generate_tool_name("cop_dem_glo_30") == "CopDemGlo30"

    def test_numeric_start(self, tool_manager):
        assert tool_manager.generate_tool_name("3dep-lidar") == "Stac3depLidar"

    def test_already_clean(self, tool_manager):
        assert tool_manager.generate_tool_name("naip") == "Naip"

    def test_empty_after_cleaning(self, tool_manager):
        assert tool_manager.generate_tool_name("---") == "StacCollection"

    def test_mixed_special_chars(self, tool_manager):
        assert tool_manager.generate_tool_name("goes.16.abi") == "Goes16Abi"


class TestGenerateToolMetadata:
    def test_basic_metadata_generation(self, tool_manager, sentinel_metadata):
        result = tool_manager.generate_tool_metadata(sentinel_metadata)

        assert result["name"] == "Sentinel2L2a"
        assert result["collection_id"] == "sentinel-2-l2a"
        assert "Sentinel-2 Level-2A" in result["description"]
        assert "Global Sentinel-2 surface reflectance" in result["description"]

    def test_description_includes_extent(self, tool_manager, sentinel_metadata):
        result = tool_manager.generate_tool_metadata(sentinel_metadata)
        desc = result["description"]
        assert "Spatial coverage:" in desc
        assert "Temporal coverage:" in desc
        assert "2015-06-27" in desc

    def test_description_includes_platforms(self, tool_manager, sentinel_metadata):
        result = tool_manager.generate_tool_metadata(sentinel_metadata)
        desc = result["description"]
        assert "sentinel-2a" in desc
        assert "sentinel-2b" in desc

    def test_description_includes_assets(self, tool_manager, sentinel_metadata):
        result = tool_manager.generate_tool_metadata(sentinel_metadata)
        desc = result["description"]
        assert "Available assets:" in desc
        assert "B01" in desc

    def test_description_includes_keywords(self, tool_manager, sentinel_metadata):
        result = tool_manager.generate_tool_metadata(sentinel_metadata)
        desc = result["description"]
        assert "Keywords:" in desc
        assert "satellite" in desc

    def test_minimal_metadata(self, tool_manager):
        minimal = StacCollectionMetadata(id="minimal-coll")
        result = tool_manager.generate_tool_metadata(minimal)

        assert result["name"] == "MinimalColl"
        assert result["collection_id"] == "minimal-coll"
        assert "minimal-coll" in result["description"]


class TestCreateToolRegistrationList:
    def test_registers_multiple_collections(
        self, tool_manager, sentinel_metadata, landsat_metadata
    ):
        results = tool_manager.create_tool_registration_list([
            sentinel_metadata,
            landsat_metadata,
        ])

        assert len(results) == 2
        assert results[0]["name"] == "Sentinel2L2a"
        assert results[1]["name"] == "LandsatC2L2"

    def test_stores_collection_id_mapping(self, tool_manager, sentinel_metadata):
        tool_manager.create_tool_registration_list([sentinel_metadata])

        assert tool_manager.get_collection_id("Sentinel2L2a") == "sentinel-2-l2a"

    def test_handles_name_collisions(self, tool_manager):
        # Two collections that produce the same tool name
        coll1 = StacCollectionMetadata(id="test-data", title="Test Data v1")
        coll2 = StacCollectionMetadata(id="test_data", title="Test Data v2")

        results = tool_manager.create_tool_registration_list([coll1, coll2])

        assert len(results) == 2
        names = {r["name"] for r in results}
        assert "TestData" in names
        assert "TestData2" in names

    def test_registration_summary(
        self, tool_manager, sentinel_metadata, landsat_metadata
    ):
        tool_manager.create_tool_registration_list([
            sentinel_metadata,
            landsat_metadata,
        ])

        summary = tool_manager.get_registration_summary()
        assert summary["total_tools"] == 2
        assert len(summary["collections"]) == 2

    def test_get_collection_metadata(self, tool_manager, sentinel_metadata):
        tool_manager.create_tool_registration_list([sentinel_metadata])

        meta = tool_manager.get_collection_metadata("sentinel-2-l2a")
        assert meta is not None
        assert meta.title == "Sentinel-2 Level-2A"

    def test_get_nonexistent_collection(self, tool_manager):
        assert tool_manager.get_collection_id("NoSuchTool") is None
        assert tool_manager.get_collection_metadata("no-such") is None
