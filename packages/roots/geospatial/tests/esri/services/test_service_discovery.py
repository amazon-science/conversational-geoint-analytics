"""
Basic tests for the service discovery engine.

This module provides simple tests to verify the service discovery functionality
works correctly with mock data and real ArcGIS services.
"""

from unittest.mock import AsyncMock, patch

import pytest

from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models.discovery import (
    ServiceMetadata,
    ServiceReference,
)
from fangorn.roots.geospatial.esri.services.service_engine import (
    ProgressTracker,
    ServiceDiscoveryEngine,
    _service_name_from_url,
)


class TestProgressTracker:
    """Test the progress tracking functionality."""

    def test_progress_tracker_initialization(self):
        """Test progress tracker initialization."""
        tracker = ProgressTracker(100)
        assert tracker.total_items == 100
        assert tracker.completed_items == 0
        assert tracker.failed_items == 0

    @pytest.mark.asyncio
    async def test_progress_updates(self):
        """Test progress update functionality."""
        tracker = ProgressTracker(10)

        await tracker.update_progress(success=True)
        assert tracker.completed_items == 1
        assert tracker.failed_items == 0

        await tracker.update_progress(success=False)
        assert tracker.completed_items == 1
        assert tracker.failed_items == 1

        stats = tracker.get_statistics()
        assert stats["total_items"] == 10
        assert stats["completed_items"] == 1
        assert stats["failed_items"] == 1
        assert stats["total_processed"] == 2


class TestServiceDiscoveryEngine:
    """Test the service discovery engine."""

    def test_engine_initialization(self):
        """Test engine initialization with custom parameters."""
        arcgis_client = ArcGISHTTPClient(timeout=60, max_retries=2)
        engine = ServiceDiscoveryEngine(
            arcgis_client=arcgis_client, max_concurrent_requests=5
        )

        assert engine.max_concurrent_requests == 5
        assert engine.arcgis_client.max_retries == 2

    def test_filter_feature_services(self):
        """Test filtering of Feature Services from service list."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        services = [
            ServiceReference(name="FeatureService1", type="FeatureServer"),
            ServiceReference(name="MapService1", type="MapServer"),
            ServiceReference(name="FeatureService2", type="FeatureServer"),
            ServiceReference(name="ImageService1", type="ImageServer"),
        ]

        feature_services = engine._filter_feature_services(
            services, "http://example.com/rest/services"
        )

        assert len(feature_services) == 2
        assert all(service.type == "FeatureServer" for service in feature_services)
        assert feature_services[0].name == "FeatureService1"
        assert feature_services[1].name == "FeatureService2"

    def test_filter_services_with_folders(self):
        """Test filtering services that include folder paths."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        services = [
            ServiceReference(name="folder1/FeatureService1", type="FeatureServer"),
            ServiceReference(name="FeatureService2", type="FeatureServer"),
        ]

        feature_services = engine._filter_feature_services(
            services, "http://example.com/rest/services"
        )

        assert len(feature_services) == 2
        assert feature_services[0].name == "FeatureService1"
        assert feature_services[0].folder == "folder1"
        assert feature_services[1].name == "FeatureService2"
        assert feature_services[1].folder is None


class TestServiceNameFromUrl:
    """Cover the URL→name helper used by analyze_service_urls."""

    @pytest.mark.parametrize(
        "url, expected",
        [
            (
                "https://services9.arcgis.com/RHVPKKiFTONKtxq3/arcgis/rest/services/USGS_Seismic_Data_v1/FeatureServer",
                "USGS_Seismic_Data_v1",
            ),
            (
                "https://example.com/server/rest/services/folder/MyService/FeatureServer/",
                "folder/MyService",
            ),
            (
                "https://example.com/rest/services/Plain/FeatureServer/0",
                "Plain",
            ),
            ("https://example.com/something/Else", "Else"),
        ],
    )
    def test_name_extraction(self, url, expected):
        assert _service_name_from_url(url) == expected


class TestAnalyzeServiceUrls:
    """Bypass directory crawl when service_urls is provided."""

    @pytest.mark.asyncio
    async def test_empty_list_returns_empty(self):
        """Defensive: empty input must not call analyze_multiple_services."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)
        result = await engine.analyze_service_urls([])
        assert result == []

    @pytest.mark.asyncio
    async def test_passes_service_infos_to_analyzer(self):
        """Each URL must produce one ServiceInfo handed to analyze_multiple_services.

        This is the core contract: when the upstream directory returns
        services: [] (or is gated), we still register tools by going
        directly to each FeatureServer URL. The integration tests rely on
        ASAM_events_V1 being discoverable via this path.
        """
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        urls = [
            "https://services9.arcgis.com/RHVPKKiFTONKtxq3/arcgis/rest/services/USGS_Seismic_Data_v1/FeatureServer",
            "https://services9.arcgis.com/RHVPKKiFTONKtxq3/arcgis/rest/services/ASAM_events_V1/FeatureServer",
        ]

        # Stub analyze_multiple_services so we don't hit the network — the
        # contract we're verifying is what ServiceInfos get passed in.
        captured_services = []

        async def fake_analyze(services):
            captured_services.extend(services)
            return [
                ServiceMetadata(
                    service_info=s,
                    processed_successfully=True,
                )
                for s in services
            ]

        with patch.object(
            engine,
            "analyze_multiple_services",
            new=AsyncMock(side_effect=fake_analyze),
        ):
            result = await engine.analyze_service_urls(urls)

        assert len(captured_services) == 2
        assert [s.name for s in captured_services] == [
            "USGS_Seismic_Data_v1",
            "ASAM_events_V1",
        ]
        assert all(s.type == "FeatureServer" for s in captured_services)
        assert all(s.folder is None for s in captured_services)
        assert [str(s.url) for s in captured_services] == urls
        assert len(result) == 2
        assert all(m.processed_successfully for m in result)
