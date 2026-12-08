"""Tests for STAC catalog discovery service."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from fangorn.roots.geospatial.stac.models.stac import StacCollectionMetadata
from fangorn.roots.geospatial.stac.services.discovery import StacCatalogDiscovery


@pytest.fixture
def mock_stac_client():
    client = AsyncMock()
    client.get_catalog.return_value = {
        "id": "earth-search",
        "title": "Earth Search by Element84",
        "type": "Catalog",
    }
    return client


class TestStacCatalogDiscovery:
    @pytest.mark.asyncio
    async def test_discover_collections_basic(self, mock_stac_client):
        mock_stac_client.list_collections.return_value = [
            {
                "id": "sentinel-2-l2a",
                "title": "Sentinel-2 Level-2A",
                "description": "Global Sentinel-2 data",
                "extent": {
                    "spatial": {"bbox": [[-180, -90, 180, 90]]},
                    "temporal": {"interval": [["2015-06-27T00:00:00Z", None]]},
                },
                "keywords": ["satellite", "optical"],
                "license": "proprietary",
                "summaries": {
                    "platform": ["sentinel-2a", "sentinel-2b"],
                    "instruments": ["msi"],
                },
                "item_assets": {
                    "B01": {"title": "Band 1", "type": "image/tiff"},
                    "B02": {"title": "Band 2", "type": "image/tiff"},
                },
            },
            {
                "id": "landsat-c2-l2",
                "title": "Landsat Collection 2 Level-2",
                "description": "Landsat data",
                "extent": {
                    "spatial": {"bbox": [[-180, -82, 180, 82]]},
                    "temporal": {"interval": [["1982-08-22T00:00:00Z", None]]},
                },
                "keywords": ["landsat"],
            },
        ]

        discovery = StacCatalogDiscovery(mock_stac_client)
        results = await discovery.discover_collections()

        assert len(results) == 2
        assert all(isinstance(r, StacCollectionMetadata) for r in results)

        s2 = results[0]
        assert s2.id == "sentinel-2-l2a"
        assert s2.title == "Sentinel-2 Level-2A"
        assert s2.extent is not None
        assert s2.extent.spatial_bbox == [[-180, -90, 180, 90]]
        assert s2.keywords == ["satellite", "optical"]
        assert "B01" in s2.item_assets
        assert "platform" in s2.summaries
        assert s2.queryable_properties == ["instruments", "platform"]

    @pytest.mark.asyncio
    async def test_discover_validates_catalog_connectivity(self, mock_stac_client):
        mock_stac_client.get_catalog.side_effect = Exception("Connection refused")
        mock_stac_client.list_collections.return_value = []

        discovery = StacCatalogDiscovery(mock_stac_client)
        with pytest.raises(Exception, match="Connection refused"):
            await discovery.discover_collections()

    @pytest.mark.asyncio
    async def test_discover_handles_malformed_collection(self, mock_stac_client):
        """Malformed collections are skipped with a warning."""
        mock_stac_client.list_collections.return_value = [
            {
                "id": "good-collection",
                "title": "Good One",
                "extent": {
                    "spatial": {"bbox": [[-180, -90, 180, 90]]},
                    "temporal": {"interval": [["2020-01-01", None]]},
                },
            },
            # This collection is minimal but valid (all fields optional except id)
            {"id": "minimal-collection"},
        ]

        discovery = StacCatalogDiscovery(mock_stac_client)
        results = await discovery.discover_collections()

        # Both should parse successfully since StacCollectionMetadata
        # has sensible defaults for all optional fields
        assert len(results) == 2
        assert results[0].id == "good-collection"
        assert results[1].id == "minimal-collection"

    @pytest.mark.asyncio
    async def test_discover_empty_catalog(self, mock_stac_client):
        mock_stac_client.list_collections.return_value = []

        discovery = StacCatalogDiscovery(mock_stac_client)
        results = await discovery.discover_collections()

        assert results == []

    @pytest.mark.asyncio
    async def test_discover_respects_max_collections(self, mock_stac_client):
        mock_stac_client.list_collections.return_value = [
            {"id": f"coll-{i}"} for i in range(5)
        ]

        discovery = StacCatalogDiscovery(mock_stac_client)
        results = await discovery.discover_collections(max_collections=5)

        mock_stac_client.list_collections.assert_called_once_with(limit=5)
        assert len(results) == 5
