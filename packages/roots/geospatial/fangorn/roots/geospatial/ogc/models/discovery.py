"""OGC service discovery models.

This module provides models for representing discovered WFS service
metadata, layers, and schemas.
"""

from pydantic import BaseModel, Field

from fangorn.roots.geospatial.ogc.models.types import WFSVersion


class WFSLayerSchema(BaseModel):
    """Schema information for a WFS layer.

    Contains property definitions, required fields, and geometry information
    extracted from DescribeFeatureType responses.
    """

    properties: dict[str, str] = Field(
        default_factory=dict,
        description="Property name to type mapping.",
    )
    required: list[str] = Field(
        default_factory=list,
        description="List of required property names.",
    )
    geometry: str | None = Field(
        default=None,
        description="Geometry type (Point, Polygon, etc.).",
    )
    geometry_column: str | None = Field(
        default=None,
        description="Name of the geometry property.",
    )
    identity_column: str | None = Field(
        default=None,
        description=(
            "Materialized feature-identity column name ('feature_id') when the "
            "feature type derives from gml:AbstractFeatureType and so publishes "
            "the WFS/GML feature identifier; None for anonymous feature types."
        ),
    )
    identity_source: str | None = Field(
        default=None,
        description=(
            "The WFS/GML feature identifier the layer publishes — 'gml:id' "
            "(WFS 1.1.0/2.0.0) or 'fid' (WFS 1.0.0); None when anonymous."
        ),
    )

    def __repr__(self) -> str:
        """Return string representation of the schema."""
        text = "properties:\n"
        for k, v in self.properties.items():
            if k in self.required:
                text += "(required) "
            text += f"  {k}: {v}\n"
        text += f"geometry type: {self.geometry}\n"
        text += f"geometry property: {self.geometry_column}"
        return text

    def __str__(self) -> str:
        return repr(self)


class LayerInfo(BaseModel):
    """Information about a WFS layer.

    Contains metadata discovered from GetCapabilities response.
    """

    typename: str = Field(
        description="Layer typename (namespace:name format).",
    )
    title: str | None = Field(
        default=None,
        description="Human-readable layer title.",
    )
    abstract: str | None = Field(
        default=None,
        description="Layer description/abstract.",
    )
    crs: str | None = Field(
        default=None,
        description="Default coordinate reference system.",
    )
    crs_options: list[str] = Field(
        default_factory=list,
        description="Available CRS options for the layer.",
    )
    bbox_wgs84: list[float] | None = Field(
        default=None,
        description="Bounding box in WGS84 [minx, miny, maxx, maxy].",
    )
    geometry_type: str | None = Field(
        default=None,
        description="Geometry type if known.",
    )
    layer_schema: WFSLayerSchema | None = Field(
        default=None,
        description="Layer schema from DescribeFeatureType.",
    )
    identity_published: bool = Field(
        default=False,
        description=(
            "Whether this layer publishes the WFS/GML feature identifier "
            "(gml:id for WFS 1.1.0/2.0.0, fid for WFS 1.0.0) — derived from the "
            "DescribeFeatureType schema's derivation from gml:AbstractFeatureType, "
            "not probed from feature data."
        ),
    )
    identity_column: str | None = Field(
        default=None,
        description=(
            "Materialized identity column name ('feature_id') when the layer "
            "publishes a feature identifier; None when anonymous."
        ),
    )
    identity_source: str | None = Field(
        default=None,
        description="Identifier source: 'gml:id' or 'fid'; None when anonymous.",
    )

    def __repr__(self) -> str:
        """Return string representation of the layer."""
        layer_repr = f"typename: {self.typename}"
        if self.title:
            layer_repr += f"\ntitle: {self.title}"
        if self.abstract:
            layer_repr += f"\ndescription: {self.abstract}"
        if self.crs:
            layer_repr += f"\ncrs: {self.crs}"
        if self.bbox_wgs84:
            layer_repr += f"\nbbox (WGS84): {self.bbox_wgs84}"
        return layer_repr


class ServiceMetadata(BaseModel):
    """Complete metadata for a WFS service.

    Contains service-level information and discovered layers.
    """

    url: str = Field(
        description="WFS service URL.",
    )
    version: WFSVersion = Field(
        description="Negotiated WFS version.",
    )
    title: str | None = Field(
        default=None,
        description="Service title.",
    )
    abstract: str | None = Field(
        default=None,
        description="Service description/abstract.",
    )
    layers: list[LayerInfo] = Field(
        default_factory=list,
        description="Discovered layers.",
    )
    capabilities: list[str] = Field(
        default_factory=list,
        description="Supported WFS operations.",
    )
    supports_paging: bool = Field(
        default=False,
        description="Whether the service supports result paging.",
    )
    supports_paging_with_start_index: bool = Field(
        default=False,
        description="Whether paging can use startIndex parameter (WFS 1.1.0+).",
    )
    supports_cql: bool = Field(
        default=False,
        description="Whether the service supports CQL filters.",
    )
    spatial_operators: list[str] = Field(
        default_factory=list,
        description="Spatial operators supported by the service (e.g. BBOX, Intersects).",
    )
