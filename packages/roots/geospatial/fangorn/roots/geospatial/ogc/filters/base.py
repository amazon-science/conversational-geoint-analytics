"""Filter builder protocol definition.

This module defines the protocol (interface) that all filter builders
must implement, enabling consistent behavior for spatial and attribute filters.
"""

from typing import Protocol, runtime_checkable

from fangorn.roots.geospatial.ogc.models.types import SpatialFilterFunction


@runtime_checkable
class FilterBuilder(Protocol):
    """Protocol defining the interface for WFS filter builders.

    All filter builder implementations (CQL, XML) must conform to this protocol
    to ensure consistent behavior regardless of the filter format.
    """

    def build_spatial_filter(
        self,
        geometry_wkt: str,
        geometry_property: str = "geometry",
        function: SpatialFilterFunction = SpatialFilterFunction.INTERSECTS,
    ) -> str:
        """Build a spatial filter expression.

        Args:
            geometry_wkt: WKT representation of the filter geometry.
            geometry_property: Name of the geometry property to filter on.
            function: Spatial function to apply (INTERSECTS, WITHIN, etc.).

        Returns:
            Filter expression string in the appropriate format (CQL or XML).
        """
        ...

    def build_attribute_filter(self, expression: str) -> str | None:
        """Build an attribute filter expression from CQL.

        Args:
            expression: CQL attribute filter expression (e.g. "name = 'test'").

        Returns:
            The expression in this builder's format, or None where the builder
            cannot express it.
        """
        ...

    def combine_filters(
        self,
        spatial_filter: str | None,
        attribute_filter: str | None,
    ) -> str | None:
        """Combine spatial and attribute filters.

        Args:
            spatial_filter: Spatial filter expression or None.
            attribute_filter: Attribute filter expression or None.

        Returns:
            Combined filter expression, or None if both inputs are None.
        """
        ...


@runtime_checkable
class SpatialFilterBuilder(Protocol):
    """Protocol for building spatial filter expressions.

    This is a simpler protocol focused only on spatial filtering,
    used by components that only need spatial filter capabilities.
    """

    def build(
        self,
        geometry_wkt: str,
        function: SpatialFilterFunction,
        geometry_property: str = "geometry",
    ) -> str:
        """Build a spatial filter expression.

        Args:
            geometry_wkt: WKT representation of the filter geometry.
            function: Spatial function to apply.
            geometry_property: Name of the geometry property.

        Returns:
            Spatial filter expression string.
        """
        ...

    def combine(
        self,
        spatial_filter: str,
        other_filter: str | None,
    ) -> str:
        """Combine a spatial filter with another filter.

        Args:
            spatial_filter: The spatial filter expression.
            other_filter: Another filter to combine with, or None.

        Returns:
            Combined filter expression.
        """
        ...
