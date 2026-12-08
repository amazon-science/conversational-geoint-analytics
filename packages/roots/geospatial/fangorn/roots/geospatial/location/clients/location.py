"""Async client for Amazon Location Service.

Wraps the geo-places and geo-routes APIs using async AWS clients
(fangorn.heartwood.aws).
All coordinates use [longitude, latitude] order, which matches both Amazon
Location Service and Fangorn's internal convention.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fangorn.heartwood.aws import aws_client
from fangorn.heartwood.logging import logger


class LocationClient:
    """Async client for Amazon Location Service.

    Uses geo-places for geocoding/search and geo-routes for routing.

    With unified credentials architecture:
    - AWS credentials are shared across all services
    - AWS_ENDPOINT_URL_S3 is set for S3/MinIO operations only
    - geo-places and geo-routes automatically use real AWS (no endpoint URL)
    """

    def __init__(self, region: str) -> None:
        self._region = region

    @asynccontextmanager
    async def _aws_client(self, service: str) -> AsyncIterator:
        """Create a geo-places or geo-routes client.

        boto3 automatically uses AWS credentials from environment.
        Since AWS_ENDPOINT_URL_S3 is service-specific (S3 only),
        geo-places and geo-routes will use their default AWS endpoints.
        """
        async with aws_client(service, region_name=self._region) as client:
            yield client

    async def geocode(
        self,
        query_text: str,
        bias_position: list[float] | None = None,
        max_results: int = 5,
    ) -> dict:
        """Geocode an address or place name to coordinates.

        Args:
            query_text: Address or place name to geocode.
            bias_position: Optional [longitude, latitude] to bias results.
            max_results: Maximum number of results.

        Returns:
            Raw API response dict.
        """
        params: dict = {
            "QueryText": query_text,
            "MaxResults": max_results,
        }
        if bias_position:
            params["BiasPosition"] = bias_position

        logger.debug(f"Geocoding: {query_text}")
        async with self._aws_client("geo-places") as client:
            return await client.geocode(**params)

    async def reverse_geocode(
        self,
        position: list[float],
        max_results: int = 5,
    ) -> dict:
        """Reverse geocode coordinates to an address.

        Args:
            position: [longitude, latitude] coordinates.
            max_results: Maximum number of results.

        Returns:
            Raw API response dict.
        """
        params: dict = {
            "QueryPosition": position,
            "MaxResults": max_results,
        }

        logger.debug(f"Reverse geocoding: [{position[0]}, {position[1]}]")
        async with self._aws_client("geo-places") as client:
            return await client.reverse_geocode(**params)

    async def search_text(
        self,
        query_text: str,
        bias_position: list[float] | None = None,
        filter_bounding_box: list[float] | None = None,
        max_results: int = 50,
    ) -> dict:
        """Search for places by text query.

        Args:
            query_text: Text to search for.
            bias_position: Optional [longitude, latitude] to bias results.
            filter_bounding_box: Optional [minLon, minLat, maxLon, maxLat].
            max_results: Maximum number of results.

        Returns:
            Raw API response dict.
        """
        params: dict = {
            "QueryText": query_text,
            "MaxResults": max_results,
        }
        if bias_position:
            params["BiasPosition"] = bias_position
        if filter_bounding_box:
            params["Filter"] = {"BoundingBox": filter_bounding_box}

        logger.debug(f"Searching places: {query_text}")
        async with self._aws_client("geo-places") as client:
            return await client.search_text(**params)

    async def search_nearby(
        self,
        position: list[float],
        radius_meters: int,
        max_results: int = 50,
    ) -> dict:
        """Search for places near a location.

        Args:
            position: [longitude, latitude] center point.
            radius_meters: Search radius in meters.
            max_results: Maximum number of results.

        Returns:
            Raw API response dict.
        """
        params: dict = {
            "QueryPosition": position,
            "QueryRadius": radius_meters,
            "MaxResults": max_results,
        }

        logger.debug(
            f"Searching nearby: [{position[0]}, {position[1]}], radius={radius_meters}m"
        )
        async with self._aws_client("geo-places") as client:
            return await client.search_nearby(**params)

    async def calculate_route(
        self,
        origin: list[float],
        destination: list[float],
        travel_mode: str = "Car",
        waypoints: list[list[float]] | None = None,
    ) -> dict:
        """Calculate a route between two points.

        Args:
            origin: [longitude, latitude] start point.
            destination: [longitude, latitude] end point.
            travel_mode: Travel mode (Car, Truck, Walking, Scooter).
            waypoints: Optional list of [longitude, latitude] waypoints.

        Returns:
            Raw API response dict.
        """
        params: dict = {
            "Origin": origin,
            "Destination": destination,
            "TravelMode": travel_mode,
        }
        if waypoints:
            params["Waypoints"] = [{"Position": wp} for wp in waypoints]

        logger.debug(
            f"Calculating route: [{origin[0]}, {origin[1]}] -> "
            f"[{destination[0]}, {destination[1]}], mode={travel_mode}"
        )
        async with self._aws_client("geo-routes") as client:
            return await client.calculate_routes(**params)

    async def optimize_waypoints(
        self,
        origin: list[float],
        destination: list[float],
        waypoints: list[list[float]],
        travel_mode: str = "Car",
    ) -> dict:
        """Optimize waypoint ordering for a route.

        Args:
            origin: [longitude, latitude] start point.
            destination: [longitude, latitude] end point.
            waypoints: List of [longitude, latitude] waypoints to optimize.
            travel_mode: Travel mode (Car, Truck, Walking, Scooter).

        Returns:
            Raw API response dict.
        """
        params: dict = {
            "Origin": origin,
            "Destination": destination,
            "Waypoints": [{"Position": wp} for wp in waypoints],
            "TravelMode": travel_mode,
        }

        logger.debug(f"Optimizing {len(waypoints)} waypoints, mode={travel_mode}")
        async with self._aws_client("geo-routes") as client:
            return await client.optimize_waypoints(**params)
