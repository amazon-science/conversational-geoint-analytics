"""Response models for Amazon Location Service results.

These models parse raw API responses into structured data for tool outputs.
Coordinate convention: [longitude, latitude] throughout.
"""

from collections.abc import Sequence

from pydantic import BaseModel, Field


class Address(BaseModel):
    """Parsed address from Amazon Location Service."""

    label: str = Field(default="", description="Full formatted address")
    country: str = Field(default="", description="Country code")
    region: str = Field(default="", description="State or region")
    sub_region: str = Field(default="", description="County or sub-region")
    locality: str = Field(default="", description="City or locality")
    postal_code: str = Field(default="", description="Postal code")
    street: str = Field(default="", description="Street address")

    @classmethod
    def from_api(cls, data: dict) -> "Address":
        """Parse an address from API response.

        Args:
            data: Address dict from Amazon Location Service response.

        Returns:
            Parsed Address model.
        """
        return cls(
            label=data.get("Label", ""),
            country=data.get("Country", {}).get("Code3", ""),
            region=data.get("Region", {}).get("Name", ""),
            sub_region=data.get("SubRegion", {}).get("Name", ""),
            locality=data.get("Locality", ""),
            postal_code=data.get("PostalCode", ""),
            street=data.get("Street", ""),
        )


class GeocodeResult(BaseModel):
    """Single geocode result with coordinates and address."""

    longitude: float = Field(description="Longitude (X)")
    latitude: float = Field(description="Latitude (Y)")
    address: Address = Field(description="Parsed address")
    relevance: float = Field(default=0.0, description="Relevance score 0-1")
    place_id: str | None = Field(
        default=None,
        description="Amazon Location Place ID; None when the provider omits it",
    )

    @classmethod
    def from_api_item(cls, item: dict) -> "GeocodeResult":
        """Parse a geocode result from API response item.

        Args:
            item: Single result item from geocode/reverse_geocode response.

        Returns:
            Parsed GeocodeResult.
        """
        position = item.get("Position", [0.0, 0.0])
        return cls(
            longitude=position[0],
            latitude=position[1],
            address=Address.from_api(item.get("Address", {})),
            relevance=item.get("Relevance", 0.0),
            # None, not "" — a missing PlaceId means the row has no
            # source-guaranteed identity, and a blank sentinel would let a
            # declared identity be blank/duplicated downstream.
            place_id=item.get("PlaceId") or None,
        )

    def to_text(self) -> str:
        """Format as text for LLM consumption."""
        label = self.address.label or f"{self.latitude}, {self.longitude}"
        return (
            f"- {label}\n"
            f"  Coordinates: [{self.longitude}, {self.latitude}]\n"
            f"  Relevance: {self.relevance:.2f}"
        )


class PlaceResult(BaseModel):
    """Single place search result with coordinates and metadata."""

    longitude: float = Field(description="Longitude (X)")
    latitude: float = Field(description="Latitude (Y)")
    title: str = Field(default="", description="Place name")
    address: Address = Field(description="Parsed address")
    categories: list[str] = Field(default_factory=list, description="Place categories")
    place_id: str | None = Field(
        default=None,
        description="Amazon Location Place ID; None when the provider omits it",
    )
    distance_meters: float | None = Field(
        default=None, description="Distance from search point in meters"
    )

    @classmethod
    def from_api_item(cls, item: dict) -> "PlaceResult":
        """Parse a place result from API search response item.

        Args:
            item: Single result item from search_text/search_nearby response.

        Returns:
            Parsed PlaceResult.
        """
        position = item.get("Position", [0.0, 0.0])
        categories = [
            cat.get("Name", "") for cat in item.get("Categories", []) if cat.get("Name")
        ]
        return cls(
            longitude=position[0],
            latitude=position[1],
            title=item.get("Title", ""),
            address=Address.from_api(item.get("Address", {})),
            categories=categories,
            # None, not "" — see GeocodeResult.from_api_item.
            place_id=item.get("PlaceId") or None,
            distance_meters=item.get("Distance"),
        )

    def to_text(self) -> str:
        """Format as text for LLM consumption."""
        parts = [f"- {self.title or 'Unknown'}"]
        if self.address.label:
            parts.append(f"  Address: {self.address.label}")
        parts.append(f"  Coordinates: [{self.longitude}, {self.latitude}]")
        if self.categories:
            parts.append(f"  Categories: {', '.join(self.categories)}")
        if self.distance_meters is not None:
            parts.append(f"  Distance: {self.distance_meters:.0f}m")
        return "\n".join(parts)


class RouteLeg(BaseModel):
    """Single leg of a route."""

    distance_meters: float = Field(description="Leg distance in meters")
    duration_seconds: float = Field(description="Leg duration in seconds")
    start_position: list[float] = Field(description="Start [lon, lat]")
    end_position: list[float] = Field(description="End [lon, lat]")

    def to_text(self) -> str:
        """Format as text for LLM consumption."""
        km = self.distance_meters / 1000
        minutes = self.duration_seconds / 60
        return f"  Leg: {km:.1f} km, {minutes:.1f} min"


class RouteResult(BaseModel):
    """Route calculation result with distance, duration, and legs."""

    distance_meters: float = Field(description="Total distance in meters")
    duration_seconds: float = Field(description="Total duration in seconds")
    legs: list[RouteLeg] = Field(default_factory=list, description="Route legs")

    @classmethod
    def from_api_response(cls, response: dict) -> "RouteResult":
        """Parse a route result from API response.

        Args:
            response: Full calculate_routes API response.

        Returns:
            Parsed RouteResult.
        """
        routes = response.get("Routes", [])
        if not routes:
            return cls(distance_meters=0, duration_seconds=0, legs=[])

        route = routes[0]
        summary = route.get("Summary", {})
        legs = []
        for leg_data in route.get("Legs", []):
            legs.append(
                RouteLeg(
                    distance_meters=leg_data.get("Distance", 0) * 1000,
                    duration_seconds=leg_data.get("Duration", 0),
                    start_position=leg_data.get("StartPosition", [0.0, 0.0]),
                    end_position=leg_data.get("EndPosition", [0.0, 0.0]),
                )
            )

        return cls(
            distance_meters=summary.get("Distance", 0) * 1000,
            duration_seconds=summary.get("Duration", 0),
            legs=legs,
        )

    def to_text(self) -> str:
        """Format as text for LLM consumption."""
        km = self.distance_meters / 1000
        minutes = self.duration_seconds / 60
        hours = int(minutes // 60)
        remaining_min = int(minutes % 60)

        if hours > 0:
            duration_str = f"{hours}h {remaining_min}min"
        else:
            duration_str = f"{remaining_min}min"

        parts = [f"Route: {km:.1f} km, {duration_str}"]
        if self.legs:
            parts.append(f"Legs: {len(self.legs)}")
            for i, leg in enumerate(self.legs, 1):
                leg_km = leg.distance_meters / 1000
                leg_min = leg.duration_seconds / 60
                parts.append(f"  Leg {i}: {leg_km:.1f} km, {leg_min:.1f} min")
        return "\n".join(parts)


def place_identity_column(
    results: Sequence[GeocodeResult | PlaceResult],
) -> str | None:
    """Declare ``place_id`` as the row identity, but only when it holds.

    Amazon Location returns ``PlaceId`` per result item, but the field is
    not mandatory in every response shape, and a single query can return
    the same place twice (a geocode and its own reverse match). A declared
    identity must be present and unique on every emitted row, so this
    checks the values actually about to be written rather than trusting
    the field's existence. This is not a name-based guess: the column is
    known by construction — only its qualification as an identity is in
    question.

    Args:
        results: The parsed result models, in emitted row order.

    Returns:
        ``"place_id"`` when every row carries a distinct, non-empty place
        id; None when the source cannot guarantee identity for this frame.
    """
    ids = [r.place_id for r in results]
    if not ids or any(not pid for pid in ids):
        return None
    if len(set(ids)) != len(ids):
        return None
    return "place_id"
