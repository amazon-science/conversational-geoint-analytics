"""OGC type definitions and enumerations.

This module provides enums and type definitions for OGC services,
including WFS versions, filter types, and request methods.
"""

from enum import Enum

from pydantic import BaseModel, Field, computed_field


class WFSVersion(str, Enum):
    """Supported WFS protocol versions."""

    VERSION_1_0_0 = "1.0.0"
    VERSION_1_1_0 = "1.1.0"
    VERSION_2_0_0 = "2.0.0"


class WFSFilterNamespace(str, Enum):
    """XML filter namespaces for different WFS versions."""

    OGC = "ogc"
    FES = "fes"

    @classmethod
    def from_version(cls, version: WFSVersion) -> "WFSFilterNamespace":
        """Get the appropriate filter namespace for a WFS version.

        Args:
            version: WFS version

        Returns:
            Filter namespace (ogc for 1.x, fes for 2.0)

        Raises:
            ValueError: If version is not supported
        """
        match version:
            case WFSVersion.VERSION_1_0_0:
                return cls.OGC
            case WFSVersion.VERSION_1_1_0:
                return cls.OGC
            case WFSVersion.VERSION_2_0_0:
                return cls.FES
            case _:
                raise ValueError(f"No namespace for WFS version {version}")


class WFSCapability(str, Enum):
    """WFS service capabilities."""

    # All versions
    GET_CAPABILITIES = "GetCapabilities"
    DESCRIBE_FEATURE_TYPE = "DescribeFeatureType"
    GET_FEATURE = "GetFeature"
    TRANSACTION = "Transaction"
    LOCK_FEATURE = "LockFeature"
    # 1.1.0
    GET_GML_OBJECT = "GetGmlObject"
    # 2.0.0
    GET_FEATURE_WITH_LOCK = "GetFeatureWithLock"
    GET_PROPERTY_VALUE = "GetPropertyValue"
    CREATE_STORED_QUERY = "CreateStoredQuery"
    DROP_STORED_QUERY = "DropStoredQuery"
    LIST_STORED_QUERIES = "ListStoredQueries"
    DESCRIBE_STORED_QUERIES = "DescribeStoredQueries"
    IMPLEMENTS_PAGING = "ImplementsResultPaging"


class GMLVersion(str, Enum):
    """GML versions corresponding to WFS versions."""

    VERSION_2_1_2 = "2.1.2"
    VERSION_3_1_1 = "3.1.1"
    VERSION_3_2_0 = "3.2.0"


WFS_GML_MAP: dict[WFSVersion, GMLVersion] = {
    WFSVersion.VERSION_1_0_0: GMLVersion.VERSION_2_1_2,
    WFSVersion.VERSION_1_1_0: GMLVersion.VERSION_3_1_1,
    WFSVersion.VERSION_2_0_0: GMLVersion.VERSION_3_2_0,
}

# GML namespace URIs. GML 2 (WFS 1.0.0) and GML 3.1 (WFS 1.1.0) share the
# base namespace; GML 3.2 (WFS 2.0.0) is versioned in the URI.
GML_2_NAMESPACE = "http://www.opengis.net/gml"
GML_32_NAMESPACE = "http://www.opengis.net/gml/3.2"


class WFSFeatureIdentity(BaseModel):
    """The feature identifier a WFS version publishes, per the WFS/GML spec.

    Every WFS feature type derives from ``gml:AbstractFeatureType`` and so
    carries a mandatory feature identifier. Its spelling is version-specific:
    the unqualified ``fid`` attribute in WFS 1.0.0 (GML 2), and ``gml:id`` in
    WFS 1.1.0 (GML 3.1) and 2.0.0 (GML 3.2). Servers emit it as the GeoJSON
    ``feature["id"]``, which the pipeline materializes into a stable
    ``feature_id`` column. This is a spec-defined, version-determined property —
    read from the DescribeFeatureType schema, never probed from feature data.
    """

    label: str = Field(
        description="Human-readable identifier name, e.g. 'gml:id' or 'fid'.",
    )
    attribute: str = Field(
        description="Local XML attribute carrying the id ('id' or 'fid').",
    )
    namespace: str | None = Field(
        default=None,
        description=(
            "Namespace URI of the id attribute — the GML namespace for "
            "'gml:id'; None for the unqualified WFS 1.0.0 'fid'."
        ),
    )
    column: str = Field(
        default="feature_id",
        description="Materialized identity column name in persisted datasets.",
    )


# Per-version feature identifier, keyed by WFS version. WFS 1.0.0/GML 2 uses the
# 'fid' attribute; WFS 1.1.0/2.0.0 use 'gml:id' (differing only by GML namespace).
WFS_IDENTITY_MAP: dict[WFSVersion, WFSFeatureIdentity] = {
    WFSVersion.VERSION_1_0_0: WFSFeatureIdentity(
        label="fid", attribute="fid", namespace=None
    ),
    WFSVersion.VERSION_1_1_0: WFSFeatureIdentity(
        label="gml:id", attribute="id", namespace=GML_2_NAMESPACE
    ),
    WFSVersion.VERSION_2_0_0: WFSFeatureIdentity(
        label="gml:id", attribute="id", namespace=GML_32_NAMESPACE
    ),
}


# Preferred output formats for GetFeature requests, in order of preference.
# Auto-negotiation selects the first match from server's advertised formats.
# JSON-based formats are prioritized; GML is fallback only.
PREFERRED_OUTPUT_FORMATS: list[str] = [
    "GEOJSON",  # ESRI/ArcGIS servers (uppercase)
    "application/json",  # Standard WFS JSON
    "json",  # Some servers use simple "json"
    "application/geo+json",  # GeoJSON media type
    "text/xml; subtype=gml/3.2",  # GML 3.2
    "application/gml+xml; version=3.2",  # GML 3.2 alternate
    "GML3",  # GML 3 shorthand
    "GML2",  # GML 2 shorthand
]


class WFSFilterType(str, Enum):
    """Types of WFS query filters."""

    CQL = "CQL"
    XML = "XML"
    NONE = "NONE"


class RequestMethod(str, Enum):
    """HTTP request methods for WFS operations."""

    GET = "GET"
    POST = "POST"


class SpatialFilterFunction(str, Enum):
    """Spatial filter functions for WFS queries."""

    INTERSECTS = "INTERSECTS"
    WITHIN = "WITHIN"
    DISJOINT = "DISJOINT"
    CONTAINS = "CONTAINS"
    BBOX = "BBOX"


class WFSQueryOptions(BaseModel):
    """Options for WFS query execution."""

    xml_get: bool = Field(
        default=True,
        description="Support XML filter via GET request.",
    )
    xml_post: bool = Field(
        default=True,
        description="Support XML filter via POST request.",
    )
    cql: bool = Field(
        default=False,
        description="Support CQL filter.",
    )
    paging: bool = Field(
        default=False,
        description="Support result paging.",
    )
    wfs_version: WFSVersion = Field(
        default=WFSVersion.VERSION_2_0_0,
        description="WFS version to use.",
    )
    gml_version: GMLVersion = Field(
        default=GMLVersion.VERSION_3_2_0,
        description="GML version to use.",
    )


class WFSLink(BaseModel):
    """Link in WFS response for pagination."""

    title: str | None = None
    href: str
    rel: str
    type: str | None = None


class WFSCRSProperties(BaseModel, extra="allow"):
    """CRS properties in WFS response."""

    name: str | None = None


class WFSCRS(BaseModel):
    """Coordinate Reference System in WFS response."""

    type: str | None = None
    properties: WFSCRSProperties | None = None

    @computed_field
    def crs(self) -> str | None:
        """Extract CRS name from properties."""
        if self.properties:
            return self.properties.name
        return None


class WFSGetFeatureRequest(BaseModel):
    """Request parameters for WFS GetFeature operation."""

    url: str = Field(
        description="URL of the WFS request.",
    )
    method: RequestMethod = Field(
        description="HTTP method for the request.",
    )
    params: dict = Field(
        default_factory=dict,
        description="URL query parameters.",
    )
    post_body: dict | str | None = Field(
        default=None,
        description="POST request body. Dict for CQL, string for XML.",
    )
    filter_type: WFSFilterType = Field(
        default=WFSFilterType.NONE,
        description="Type of filter used in the request.",
    )


class WFSGetFeatureResponse(BaseModel):
    """Response from WFS GetFeature operation."""

    method: RequestMethod = Field(
        description="HTTP method used for the request.",
    )
    url: str = Field(
        description="URL of the WFS request.",
    )
    post_body: dict | str | None = Field(
        default=None,
        description="POST request body if POST was used.",
    )
