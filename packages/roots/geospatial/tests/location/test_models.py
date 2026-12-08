"""Tests for Roots Location response models.

Tests parsing of Amazon Location Service API responses into Pydantic models
and text formatting for LLM consumption.
"""

from fangorn.roots.geospatial.location.models.responses import (
    Address,
    GeocodeResult,
    PlaceResult,
    RouteLeg,
    RouteResult,
)

# ============================================================================
# Address Tests
# ============================================================================


class TestAddress:
    """Tests for the Address model."""

    def test_from_api_full_address(self):
        """Parse a complete address from API response."""
        data = {
            "Label": "1600 Pennsylvania Ave NW, Washington, DC 20500",
            "Country": {"Code3": "USA"},
            "Region": {"Name": "District of Columbia"},
            "SubRegion": {"Name": "Washington"},
            "Locality": "Washington",
            "PostalCode": "20500",
            "Street": "Pennsylvania Ave NW",
        }
        address = Address.from_api(data)
        assert address.label == "1600 Pennsylvania Ave NW, Washington, DC 20500"
        assert address.country == "USA"
        assert address.region == "District of Columbia"
        assert address.sub_region == "Washington"
        assert address.locality == "Washington"
        assert address.postal_code == "20500"
        assert address.street == "Pennsylvania Ave NW"

    def test_from_api_minimal(self):
        """Parse an address with minimal fields."""
        data = {"Label": "Some Place"}
        address = Address.from_api(data)
        assert address.label == "Some Place"
        assert address.country == ""
        assert address.region == ""

    def test_from_api_empty(self):
        """Parse an empty address dict."""
        address = Address.from_api({})
        assert address.label == ""
        assert address.country == ""


# ============================================================================
# GeocodeResult Tests
# ============================================================================


class TestGeocodeResult:
    """Tests for the GeocodeResult model."""

    def test_from_api_item(self):
        """Parse a geocode result from API item."""
        item = {
            "Position": [-77.0365, 38.8977],
            "Address": {
                "Label": "1600 Pennsylvania Ave NW, Washington, DC 20500",
                "Country": {"Code3": "USA"},
            },
            "Relevance": 0.95,
            "PlaceId": "place-123",
        }
        result = GeocodeResult.from_api_item(item)
        assert result.longitude == -77.0365
        assert result.latitude == 38.8977
        assert result.relevance == 0.95
        assert result.place_id == "place-123"
        assert "Pennsylvania" in result.address.label

    def test_from_api_item_minimal(self):
        """Parse a geocode result with minimal fields."""
        item = {"Position": [-122.4194, 37.7749]}
        result = GeocodeResult.from_api_item(item)
        assert result.longitude == -122.4194
        assert result.latitude == 37.7749
        assert result.relevance == 0.0
        # None, not "": a missing PlaceId is absence of identity, and a blank
        # sentinel would let the place tools declare a blank identity column.
        assert result.place_id is None

    def test_to_text_formatting(self):
        """Text output includes coordinates and relevance."""
        result = GeocodeResult(
            longitude=-77.0365,
            latitude=38.8977,
            address=Address(label="White House"),
            relevance=0.95,
        )
        text = result.to_text()
        assert "White House" in text
        assert "-77.0365" in text
        assert "38.8977" in text
        assert "0.95" in text

    def test_to_text_no_label(self):
        """Text output uses coordinates when no label is available."""
        result = GeocodeResult(
            longitude=-77.0,
            latitude=38.9,
            address=Address(),
            relevance=0.5,
        )
        text = result.to_text()
        assert "38.9" in text
        assert "-77.0" in text


# ============================================================================
# PlaceResult Tests
# ============================================================================


class TestPlaceResult:
    """Tests for the PlaceResult model."""

    def test_from_api_item(self):
        """Parse a place result from API item."""
        item = {
            "Position": [-77.05, 38.89],
            "Title": "Test Hospital",
            "Address": {"Label": "123 Medical Ave"},
            "Categories": [{"Name": "Hospital"}, {"Name": "Healthcare"}],
            "PlaceId": "place-789",
            "Distance": 500.0,
        }
        result = PlaceResult.from_api_item(item)
        assert result.longitude == -77.05
        assert result.latitude == 38.89
        assert result.title == "Test Hospital"
        assert result.categories == ["Hospital", "Healthcare"]
        assert result.distance_meters == 500.0

    def test_from_api_item_empty_categories(self):
        """Parse a place result with no categories."""
        item = {"Position": [-77.0, 38.9], "Title": "Test"}
        result = PlaceResult.from_api_item(item)
        assert result.categories == []

    def test_to_text_with_distance(self):
        """Text output includes distance when available."""
        result = PlaceResult(
            longitude=-77.0,
            latitude=38.9,
            title="Coffee Shop",
            address=Address(label="123 Main St"),
            categories=["Cafe"],
            distance_meters=250.0,
        )
        text = result.to_text()
        assert "Coffee Shop" in text
        assert "123 Main St" in text
        assert "Cafe" in text
        assert "250m" in text

    def test_to_text_without_distance(self):
        """Text output works without distance."""
        result = PlaceResult(
            longitude=-77.0,
            latitude=38.9,
            title="Museum",
            address=Address(),
        )
        text = result.to_text()
        assert "Museum" in text
        assert "Distance" not in text


# ============================================================================
# RouteResult Tests
# ============================================================================


class TestRouteResult:
    """Tests for the RouteResult model."""

    def test_from_api_response(self):
        """Parse a route result from API response."""
        response = {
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
        result = RouteResult.from_api_response(response)
        assert result.distance_meters == 5200.0
        assert result.duration_seconds == 420
        assert len(result.legs) == 1
        assert result.legs[0].distance_meters == 5200.0

    def test_from_api_response_empty(self):
        """Parse an empty route response."""
        result = RouteResult.from_api_response({"Routes": []})
        assert result.distance_meters == 0
        assert result.duration_seconds == 0
        assert result.legs == []

    def test_to_text_short_route(self):
        """Text formatting for a route under 1 hour."""
        result = RouteResult(
            distance_meters=5200,
            duration_seconds=420,
            legs=[
                RouteLeg(
                    distance_meters=5200,
                    duration_seconds=420,
                    start_position=[-77.0, 38.9],
                    end_position=[-77.01, 38.89],
                )
            ],
        )
        text = result.to_text()
        assert "5.2 km" in text
        assert "7min" in text

    def test_to_text_long_route(self):
        """Text formatting for a route over 1 hour."""
        result = RouteResult(
            distance_meters=150000,
            duration_seconds=7200,
        )
        text = result.to_text()
        assert "150.0 km" in text
        assert "2h" in text
        assert "0min" in text
