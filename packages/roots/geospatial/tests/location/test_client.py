"""Tests for the Amazon Location Service async client.

Tests mock the fangorn.heartwood.aws client seam to verify API call parameters
without requiring AWS credentials.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.roots.geospatial.location.clients.location import LocationClient

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mock_geo_places_client():
    """Create a mock geo-places boto3 client."""
    client = AsyncMock()
    client.geocode = AsyncMock(
        return_value={
            "ResultItems": [
                {
                    "Position": [-77.0365, 38.8977],
                    "Address": {
                        "Label": "1600 Pennsylvania Ave NW, Washington, DC 20500",
                        "Country": {"Code3": "USA"},
                        "Region": {"Name": "District of Columbia"},
                        "Locality": "Washington",
                    },
                    "Relevance": 0.95,
                    "PlaceId": "place-123",
                }
            ]
        }
    )
    client.reverse_geocode = AsyncMock(
        return_value={
            "ResultItems": [
                {
                    "Position": [-77.0365, 38.8977],
                    "Address": {
                        "Label": "1600 Pennsylvania Ave NW, Washington, DC 20500",
                    },
                    "Relevance": 0.99,
                    "PlaceId": "place-456",
                }
            ]
        }
    )
    client.search_text = AsyncMock(
        return_value={
            "ResultItems": [
                {
                    "Position": [-77.05, 38.89],
                    "Title": "Test Hospital",
                    "Address": {"Label": "123 Medical Ave"},
                    "Categories": [{"Name": "Hospital"}],
                    "PlaceId": "place-789",
                }
            ]
        }
    )
    client.search_nearby = AsyncMock(
        return_value={
            "ResultItems": [
                {
                    "Position": [-77.06, 38.90],
                    "Title": "Nearby Cafe",
                    "Address": {"Label": "456 Coffee St"},
                    "Categories": [{"Name": "Cafe"}],
                    "PlaceId": "place-abc",
                    "Distance": 250.0,
                }
            ]
        }
    )
    return client


@pytest.fixture
def mock_geo_routes_client():
    """Create a mock geo-routes boto3 client."""
    client = AsyncMock()
    client.calculate_routes = AsyncMock(
        return_value={
            "Routes": [
                {
                    "Summary": {"Distance": 5.2, "Duration": 420},
                    "Legs": [
                        {
                            "Distance": 5.2,
                            "Duration": 420,
                            "StartPosition": [-77.0365, 38.8977],
                            "EndPosition": [-77.009, 38.889],
                        }
                    ],
                }
            ]
        }
    )
    client.optimize_waypoints = AsyncMock(
        return_value={
            "OptimizedWaypoints": [
                {"Position": [-77.02, 38.91], "Id": 1},
                {"Position": [-77.03, 38.90], "Id": 0},
            ],
            "Connections": [
                {"Distance": 2.0, "Duration": 180},
                {"Distance": 1.5, "Duration": 120},
                {"Distance": 3.0, "Duration": 240},
            ],
        }
    )
    return client


@pytest.fixture
def location_client():
    """Create a LocationClient instance."""
    return LocationClient(region="us-east-1")


# ============================================================================
# Geocode Tests
# ============================================================================


class TestGeocode:
    """Tests for the geocode method."""

    async def test_geocode_returns_results(
        self, location_client, mock_geo_places_client
    ):
        """Geocode returns results with coordinates."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_places_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            result = await location_client.geocode("White House, Washington DC")

        assert "ResultItems" in result
        assert len(result["ResultItems"]) == 1
        assert result["ResultItems"][0]["Position"] == [-77.0365, 38.8977]
        mock_geo_places_client.geocode.assert_called_once_with(
            QueryText="White House, Washington DC",
            MaxResults=5,
        )

    async def test_geocode_with_bias_position(
        self, location_client, mock_geo_places_client
    ):
        """Geocode passes bias_position when provided."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_places_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            await location_client.geocode(
                "Coffee Shop",
                bias_position=[-77.0, 38.9],
                max_results=3,
            )

        mock_geo_places_client.geocode.assert_called_once_with(
            QueryText="Coffee Shop",
            BiasPosition=[-77.0, 38.9],
            MaxResults=3,
        )


# ============================================================================
# Reverse Geocode Tests
# ============================================================================


class TestReverseGeocode:
    """Tests for the reverse_geocode method."""

    async def test_reverse_geocode_uses_lon_lat_order(
        self, location_client, mock_geo_places_client
    ):
        """Reverse geocode passes coordinates in [lon, lat] order."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_places_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            result = await location_client.reverse_geocode([-77.0365, 38.8977])

        assert "ResultItems" in result
        mock_geo_places_client.reverse_geocode.assert_called_once_with(
            QueryPosition=[-77.0365, 38.8977],
            MaxResults=5,
        )


# ============================================================================
# Search Nearby Tests
# ============================================================================


class TestSearchNearby:
    """Tests for the search_nearby method."""

    async def test_search_nearby_passes_radius(
        self, location_client, mock_geo_places_client
    ):
        """Search nearby passes radius parameter correctly."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_places_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            await location_client.search_nearby(
                position=[-77.0, 38.9],
                radius_meters=5000,
                max_results=10,
            )

        mock_geo_places_client.search_nearby.assert_called_once_with(
            QueryPosition=[-77.0, 38.9],
            QueryRadius=5000,
            MaxResults=10,
        )


# ============================================================================
# Calculate Route Tests
# ============================================================================


class TestCalculateRoute:
    """Tests for the calculate_route method."""

    async def test_calculate_route_basic(self, location_client, mock_geo_routes_client):
        """Calculate route returns route data."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_routes_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            result = await location_client.calculate_route(
                origin=[-77.0365, 38.8977],
                destination=[-77.009, 38.889],
            )

        assert "Routes" in result
        mock_geo_routes_client.calculate_routes.assert_called_once_with(
            Origin=[-77.0365, 38.8977],
            Destination=[-77.009, 38.889],
            TravelMode="Car",
        )

    async def test_calculate_route_with_waypoints(
        self, location_client, mock_geo_routes_client
    ):
        """Calculate route passes waypoints correctly."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_routes_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            await location_client.calculate_route(
                origin=[-77.0365, 38.8977],
                destination=[-77.009, 38.889],
                travel_mode="Walking",
                waypoints=[[-77.02, 38.91]],
            )

        mock_geo_routes_client.calculate_routes.assert_called_once_with(
            Origin=[-77.0365, 38.8977],
            Destination=[-77.009, 38.889],
            TravelMode="Walking",
            Waypoints=[{"Position": [-77.02, 38.91]}],
        )


# ============================================================================
# Optimize Waypoints Tests
# ============================================================================


class TestOptimizeWaypoints:
    """Tests for the optimize_waypoints method."""

    async def test_optimize_waypoints(self, location_client, mock_geo_routes_client):
        """Optimize waypoints passes parameters correctly."""
        mock_ctx = MagicMock()
        mock_ctx.__aenter__ = AsyncMock(return_value=mock_geo_routes_client)
        mock_ctx.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.geospatial.location.clients.location.aws_client",
            return_value=mock_ctx,
        ):
            result = await location_client.optimize_waypoints(
                origin=[-77.0365, 38.8977],
                destination=[-77.009, 38.889],
                waypoints=[[-77.02, 38.91], [-77.03, 38.90]],
                travel_mode="Truck",
            )

        assert "OptimizedWaypoints" in result
        mock_geo_routes_client.optimize_waypoints.assert_called_once_with(
            Origin=[-77.0365, 38.8977],
            Destination=[-77.009, 38.889],
            Waypoints=[
                {"Position": [-77.02, 38.91]},
                {"Position": [-77.03, 38.90]},
            ],
            TravelMode="Truck",
        )
