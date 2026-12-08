"""Spatial dimensional capability."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import field_validator, model_validator

from fangorn.heartwood.models.dimensions.base import ColumnBound, DimensionInfo, Hint


class SpatialInfo(DimensionInfo):
    """Spatial dimensional capability.

    Reference frame: CRS.  Coverage: bounding box extent.
    Column bindings are populated for STRUCTURED data (None for BLOB/UNSTRUCTURED).
    Query context (query_extent) records the spatial bounds of the originating query.
    """

    crs: str = "EPSG:4326"
    extent: list[float] | None = None
    resolution: str | None = None
    geometry_column: Annotated[str | None, Hint, ColumnBound] = None
    latitude_column: Annotated[str | None, Hint, ColumnBound] = None
    longitude_column: Annotated[str | None, Hint, ColumnBound] = None

    # --- Query context ---
    query_extent: str | None = None
    """WKT of the query geometry that produced this data."""

    @field_validator("crs")
    @classmethod
    def validate_crs(cls, v: str) -> str:
        if not re.match(r"^EPSG:\d+$|^urn:ogc:def:crs:", v):
            raise ValueError(
                f"CRS must be EPSG:<code> or urn:ogc:def:crs:... format, got '{v}'"
            )
        return v

    @field_validator("extent")
    @classmethod
    def validate_extent(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return v
        if len(v) != 4:
            raise ValueError(f"Extent must have exactly 4 values, got {len(v)}")
        min_lon, min_lat, max_lon, max_lat = v
        if min_lon > max_lon:
            raise ValueError(f"Extent minLon ({min_lon}) must be <= maxLon ({max_lon})")
        if min_lat > max_lat:
            raise ValueError(f"Extent minLat ({min_lat}) must be <= maxLat ({max_lat})")
        return v

    @model_validator(mode="after")
    def validate_coordinate_columns(self) -> SpatialInfo:
        has_lat = self.latitude_column is not None
        has_lon = self.longitude_column is not None
        if has_lat != has_lon:
            raise ValueError(
                "latitude_column and longitude_column must both be set or both be None"
            )
        return self

    def propagate(self, output_columns: set[str]) -> SpatialInfo | None:
        """Spatial survives when its geometry or coordinate binding does.

        The lat/lon pair propagates atomically — a transform that keeps
        only one coordinate column has not preserved the spatial property,
        so the pair drops together (the same both-or-neither rule
        ``validate_coordinate_columns`` enforces at construction).
        """
        geometry = (
            self.geometry_column if self.geometry_column in output_columns else None
        )
        pair_survives = (
            self.latitude_column in output_columns
            and self.longitude_column in output_columns
        )
        if geometry is None and not pair_survives:
            return None
        # The frame travels with the bindings. A surviving coordinate pair is two
        # plain numeric columns, so the input's declaration is the only thing that
        # says what their numbers mean — defaulting the CRS here would silently
        # reread a projected easting/northing as degrees.
        return SpatialInfo(
            crs=self.crs,
            geometry_column=geometry,
            latitude_column=self.latitude_column if pair_survives else None,
            longitude_column=self.longitude_column if pair_survives else None,
        )

    def overlaps(self, other: DimensionInfo) -> bool:
        if not isinstance(other, SpatialInfo):
            return False
        if not self.extent or not other.extent:
            return True  # Unknown extent — assume possible overlap
        return not (
            self.extent[2] < other.extent[0]
            or self.extent[0] > other.extent[2]
            or self.extent[3] < other.extent[1]
            or self.extent[1] > other.extent[3]
        )

    def contains_point(self, lon: float, lat: float) -> bool:
        """Is a point within this extent?"""
        if not self.extent:
            return True
        return (
            self.extent[0] <= lon <= self.extent[2]
            and self.extent[1] <= lat <= self.extent[3]
        )

    @property
    def summary(self) -> str:
        if self.extent:
            return f"spatial({self.crs}, extent={self.extent})"
        return f"spatial({self.crs})"
