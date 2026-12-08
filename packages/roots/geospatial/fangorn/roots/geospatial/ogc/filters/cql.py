"""CQL filter builder implementation.

This module provides a CQL (Common Query Language) filter builder
for WFS services that support CQL filtering (e.g., GeoServer).
"""

from shapely import wkt
from shapely.ops import transform

from fangorn.roots.core.geometry import WGS84_SRID
from fangorn.roots.geospatial.ogc.models.types import SpatialFilterFunction


def _flip_coordinates(x: float, y: float, z: float | None = None) -> tuple:
    """Flip coordinates from lon,lat to lat,lon order.

    Args:
        x: X coordinate (longitude).
        y: Y coordinate (latitude).
        z: Optional Z coordinate.

    Returns:
        Tuple of flipped coordinates.
    """
    if z is not None:
        return (y, x, z)
    return (y, x)


def convert_wkt_to_lat_lon(wkt_string: str) -> str:
    """Convert WKT from lon,lat to lat,lon coordinate order.

    Some WFS services expect coordinates in lat,lon order (axis order).
    This function flips the coordinate order in a WKT string.

    Args:
        wkt_string: WKT string with lon,lat coordinates.

    Returns:
        WKT string with lat,lon coordinates.
    """
    geom = wkt.loads(wkt_string)
    flipped_geom = transform(_flip_coordinates, geom)
    return wkt.dumps(flipped_geom)


class CQLFilterBuilder:
    """CQL filter builder for WFS services.

    Builds CQL filter expressions for spatial and attribute filtering.
    CQL is supported by GeoServer and other WFS implementations.

    Example:
        builder = CQLFilterBuilder()
        spatial = builder.build_spatial_filter(
            "POLYGON((-122 37, -122 38, -121 38, -121 37, -122 37))",
            geometry_property="the_geom",
        )
        # Returns: "INTERSECTS(the_geom, SRID=4326;POLYGON((-122 37, -122 38, ...)))"
    """

    def __init__(self, use_lat_lon: bool = False):
        """Initialize the CQL filter builder.

        Args:
            use_lat_lon: If True, flip coordinates to lat,lon order.
        """
        self._use_lat_lon = use_lat_lon

    def build_spatial_filter(
        self,
        geometry_wkt: str,
        geometry_property: str = "geometry",
        function: SpatialFilterFunction = SpatialFilterFunction.INTERSECTS,
    ) -> str:
        """Build a CQL spatial filter expression.

        The geometry is tagged with an explicit ``SRID=`` prefix (EWKT). Without
        it the server evaluates the WKT in the layer's native CRS, so a layer in
        Web Mercator reads degrees as metres and a whole-world polygon collapses
        to a tiny box that matches nothing. Tagging it makes the server reproject
        the filter geometry instead.

        Args:
            geometry_wkt: WKT representation of the filter geometry.
            geometry_property: Name of the geometry property to filter on.
            function: Spatial function to apply (INTERSECTS, WITHIN, etc.).

        Returns:
            CQL spatial filter expression.

        Example:
            >>> builder = CQLFilterBuilder()
            >>> builder.build_spatial_filter(
            ...     "POINT(-122 37)",
            ...     "location",
            ...     SpatialFilterFunction.WITHIN,
            ... )
            'WITHIN(location, SRID=4326;POINT(-122 37))'
        """
        wkt_value = geometry_wkt
        if self._use_lat_lon:
            wkt_value = convert_wkt_to_lat_lon(wkt_value)

        return f"{function.value}({geometry_property}, SRID={WGS84_SRID};{wkt_value})"

    def build(
        self,
        geometry_wkt: str,
        function: SpatialFilterFunction,
        geometry_property: str = "geometry",
    ) -> str:
        """Build a CQL spatial filter (SpatialFilterBuilder protocol).

        Args:
            geometry_wkt: WKT representation of the filter geometry.
            function: Spatial function to apply.
            geometry_property: Name of the geometry property.

        Returns:
            CQL spatial filter expression.
        """
        return self.build_spatial_filter(
            geometry_wkt=geometry_wkt,
            geometry_property=geometry_property,
            function=function,
        )

    def build_attribute_filter(
        self,
        expression: str,
    ) -> str:
        """Build a CQL attribute filter expression.

        For CQL, the expression is used as-is since CQL syntax
        is already human-readable.

        Args:
            expression: CQL attribute filter expression.

        Returns:
            The same expression (CQL is already in the right format).

        Example:
            >>> builder = CQLFilterBuilder()
            >>> builder.build_attribute_filter("name = 'test' AND status = 1")
            "name = 'test' AND status = 1"
        """
        return expression

    def combine_filters(
        self,
        spatial_filter: str | None,
        attribute_filter: str | None,
    ) -> str | None:
        """Combine spatial and attribute CQL filters.

        Args:
            spatial_filter: CQL spatial filter expression or None.
            attribute_filter: CQL attribute filter expression or None.

        Returns:
            Combined CQL filter expression, or None if both inputs are None.

        Example:
            >>> builder = CQLFilterBuilder()
            >>> builder.combine_filters(
            ...     "INTERSECTS(geom, POINT(0 0))",
            ...     "name = 'test'",
            ... )
            "INTERSECTS(geom, POINT(0 0)) AND name = 'test'"
        """
        if spatial_filter and attribute_filter:
            return f"{spatial_filter} AND {attribute_filter}"
        elif spatial_filter:
            return spatial_filter
        elif attribute_filter:
            return attribute_filter
        return None

    def combine(
        self,
        spatial_filter: str,
        other_filter: str | None,
    ) -> str:
        """Combine a spatial filter with another filter (SpatialFilterBuilder protocol).

        Args:
            spatial_filter: The spatial filter expression.
            other_filter: Another filter to combine with, or None.

        Returns:
            Combined filter expression.
        """
        if not other_filter:
            return spatial_filter
        return f"{spatial_filter} AND {other_filter}"
