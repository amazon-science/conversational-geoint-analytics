"""Tests for ESRI pagination.

Tests the pagination functionality in ESRI query service.
"""

from unittest.mock import AsyncMock, Mock

import pytest

from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.services.query import EsriQueryService


def create_mock_features(
    num_features: int,
    start_id: int = 0,
) -> list[dict]:
    """Create mock ESRI features for testing.

    Args:
        num_features: Number of features to create.
        start_id: Starting ID for features.

    Returns:
        List of mock feature dictionaries.
    """
    return [
        {
            "attributes": {"objectid": start_id + i, "name": f"Feature {start_id + i}"},
            "geometry": {"x": 0.0, "y": 0.0},
        }
        for i in range(num_features)
    ]


@pytest.fixture
def mock_arcgis_client():
    """Create a mock ArcGIS HTTP client."""
    client = Mock(spec=ArcGISHTTPClient)
    client.query_features = AsyncMock()
    return client


@pytest.fixture
def service(mock_arcgis_client):
    """Create an EsriQueryService with mock client."""
    return EsriQueryService(
        arcgis_client=mock_arcgis_client,
        default_max_features=1000,
        default_page_size=100,
    )


class TestEsriQueryServicePagination:
    """Tests for EsriQueryService pagination."""

    @pytest.mark.asyncio
    async def test_retrieve_paginated_accumulates_features(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval accumulates features from multiple pages."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(10, start_id=10)
        page3_features = create_mock_features(5, start_id=20)

        call_count = [0]

        async def mock_query(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return (page1_features, True)  # More available
            elif call_count[0] == 2:
                return (page2_features, True)  # More available
            else:
                return (page3_features, False)  # No more

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
        )

        assert len(result.features) == 25
        assert result.exceeded_transfer_limit is False

    @pytest.mark.asyncio
    async def test_retrieve_paginated_respects_max_features(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval stops at max_features."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(10, start_id=10)

        call_count = [0]

        async def mock_query(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return (page1_features, True)
            else:
                return (page2_features, True)

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=15,
            page_size=10,
        )

        # Should stop after getting 15 features
        assert len(result.features) == 15

    @pytest.mark.asyncio
    async def test_retrieve_paginated_stops_on_exceeded_false(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval stops when exceededTransferLimit is False."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(7, start_id=10)

        call_count = [0]

        async def mock_query(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return (page1_features, True)
            else:
                return (page2_features, False)  # No more results

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
        )

        assert len(result.features) == 17
        assert call_count[0] == 2

    @pytest.mark.asyncio
    async def test_retrieve_paginated_stops_on_partial_page(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval stops when receiving partial page."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(5, start_id=10)  # Partial page

        call_count = [0]

        async def mock_query(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return (page1_features, True)
            else:
                return (page2_features, True)  # Says more, but partial page

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
        )

        # Should stop after partial page
        assert len(result.features) == 15
        assert call_count[0] == 2

    @pytest.mark.asyncio
    async def test_retrieve_paginated_single_page(self, service, mock_arcgis_client):
        """Test paginated retrieval with single page of results."""
        features = create_mock_features(5)
        mock_arcgis_client.query_features.return_value = (features, False)

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
        )

        assert len(result.features) == 5
        mock_arcgis_client.query_features.assert_called_once()

    @pytest.mark.asyncio
    async def test_retrieve_paginated_uses_result_offset(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval passes correct resultOffset."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(5, start_id=10)

        call_count = [0]
        captured_params = []

        async def mock_query(url, params):
            call_count[0] += 1
            captured_params.append(params.copy())
            if call_count[0] == 1:
                return (page1_features, True)
            else:
                return (page2_features, False)

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
        )

        # First call should not have resultOffset
        assert "resultOffset" not in captured_params[0]
        # Second call should have resultOffset=10
        assert captured_params[1]["resultOffset"] == 10

    @pytest.mark.asyncio
    async def test_retrieve_paginated_empty_results(self, service, mock_arcgis_client):
        """Test paginated retrieval with no results."""
        mock_arcgis_client.query_features.return_value = ([], False)

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
        )

        assert len(result.features) == 0
        assert result.exceeded_transfer_limit is False

    @pytest.mark.asyncio
    async def test_retrieve_paginated_calls_progress_callback(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval calls progress callback after each page."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(10, start_id=10)
        page3_features = create_mock_features(5, start_id=20)

        call_count = [0]

        async def mock_query(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return (page1_features, True)
            elif call_count[0] == 2:
                return (page2_features, True)
            else:
                return (page3_features, False)

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        # Track progress callback invocations
        progress_calls = []

        async def track_progress(progress, total, message):
            progress_calls.append((progress, total, message))

        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
            progress_callback=track_progress,
        )

        assert len(result.features) == 25
        # Should have 3 progress calls (one per page)
        assert len(progress_calls) == 3
        # Check progress values
        assert progress_calls[0][0] == 10.0  # 10 features after page 1
        assert progress_calls[1][0] == 20.0  # 20 features after page 2
        assert progress_calls[2][0] == 25.0  # 25 features after page 3
        # Total should be max_features
        assert progress_calls[0][1] == 100.0
        # Messages should include page info
        assert "Page 1" in progress_calls[0][2]
        assert "Page 2" in progress_calls[1][2]
        assert "Page 3" in progress_calls[2][2]

    @pytest.mark.asyncio
    async def test_retrieve_paginated_continues_on_callback_error(
        self, service, mock_arcgis_client
    ):
        """Test paginated retrieval continues if progress callback fails."""
        page1_features = create_mock_features(10, start_id=0)
        page2_features = create_mock_features(5, start_id=10)

        call_count = [0]

        async def mock_query(*args, **kwargs):
            call_count[0] += 1
            if call_count[0] == 1:
                return (page1_features, True)
            else:
                return (page2_features, False)

        mock_arcgis_client.query_features = AsyncMock(side_effect=mock_query)

        # Callback that raises an exception
        async def failing_callback(progress, total, message):
            raise RuntimeError("Callback failed")

        # Should complete despite callback failures
        result = await service.retrieve_paginated(
            url="https://test.com",
            spatial_reference=4326,
            layer=0,
            location=None,
            where_clause="1=1",
            max_features=100,
            page_size=10,
            progress_callback=failing_callback,
        )

        assert len(result.features) == 15


class TestEsriQueryServiceSinglePage:
    """Tests for single-page ESRI queries with pagination metadata."""

    @pytest.mark.asyncio
    async def test_retrieve_returns_exceeded_transfer_limit(
        self, service, mock_arcgis_client
    ):
        """Test single page retrieval returns exceededTransferLimit."""
        features = create_mock_features(10)
        mock_arcgis_client.query_features.return_value = (features, True)

        result = await service.retrieve(
            url="https://test.com",
            spatial_reference=4326,
            max_output=10,
            layer=0,
            location=None,
            where_clause="1=1",
        )

        assert len(result.features) == 10
        assert result.exceeded_transfer_limit is True

    @pytest.mark.asyncio
    async def test_retrieve_with_offset(self, service, mock_arcgis_client):
        """Test single page retrieval with offset."""
        features = create_mock_features(5, start_id=10)
        mock_arcgis_client.query_features.return_value = (features, False)

        result = await service.retrieve(
            url="https://test.com",
            spatial_reference=4326,
            max_output=10,
            layer=0,
            location=None,
            where_clause="1=1",
            result_offset=10,
        )

        assert len(result.features) == 5
        # Verify offset was passed
        call_args = mock_arcgis_client.query_features.call_args
        params = call_args[0][1]
        assert params["resultOffset"] == 10


class TestArcGISHTTPClientPagination:
    """Tests for ArcGIS HTTP client pagination response handling."""

    @pytest.mark.asyncio
    async def test_query_features_returns_exceeded_transfer_limit_true(self):
        """Test query_features returns exceededTransferLimit when True."""
        from unittest.mock import MagicMock

        client = ArcGISHTTPClient()

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "features": [{"attributes": {"id": 1}, "geometry": {"x": 0, "y": 0}}],
            "exceededTransferLimit": True,
        }
        mock_response.raise_for_status = MagicMock()

        client._client.get = AsyncMock(return_value=mock_response)

        features, exceeded = await client.query_features(
            "https://test.com/0/query", {"where": "1=1"}
        )

        assert len(features) == 1
        assert exceeded is True

    @pytest.mark.asyncio
    async def test_query_features_returns_exceeded_transfer_limit_false(self):
        """Test query_features returns exceededTransferLimit when False."""
        from unittest.mock import MagicMock

        client = ArcGISHTTPClient()

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "features": [{"attributes": {"id": 1}, "geometry": {"x": 0, "y": 0}}],
            "exceededTransferLimit": False,
        }
        mock_response.raise_for_status = MagicMock()

        client._client.get = AsyncMock(return_value=mock_response)

        features, exceeded = await client.query_features(
            "https://test.com/0/query", {"where": "1=1"}
        )

        assert len(features) == 1
        assert exceeded is False

    @pytest.mark.asyncio
    async def test_query_features_defaults_exceeded_to_false(self):
        """Test query_features defaults exceededTransferLimit to False."""
        from unittest.mock import MagicMock

        client = ArcGISHTTPClient()

        mock_response = MagicMock()
        mock_response.json.return_value = {
            "features": [{"attributes": {"id": 1}, "geometry": {"x": 0, "y": 0}}],
            # No exceededTransferLimit field
        }
        mock_response.raise_for_status = MagicMock()

        client._client.get = AsyncMock(return_value=mock_response)

        features, exceeded = await client.query_features(
            "https://test.com/0/query", {"where": "1=1"}
        )

        assert len(features) == 1
        assert exceeded is False
