"""
Data models for ArcGIS API responses and internal data structures.

This module defines Pydantic models for handling ArcGIS Services API responses
and internal data structures used throughout the configuration generation process.
"""

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, HttpUrl


class GeometryType(str, Enum):
    """Supported geometry types in ArcGIS Feature Services."""

    POINT = "esriGeometryPoint"
    MULTIPOINT = "esriGeometryMultipoint"
    POLYLINE = "esriGeometryPolyline"
    POLYGON = "esriGeometryPolygon"


class FieldType(str, Enum):
    """Supported field types in ArcGIS Feature Services."""

    OID = "esriFieldTypeOID"
    STRING = "esriFieldTypeString"
    INTEGER = "esriFieldTypeInteger"
    SMALL_INTEGER = "esriFieldTypeSmallInteger"
    DOUBLE = "esriFieldTypeDouble"
    SINGLE = "esriFieldTypeSingle"
    DATE = "esriFieldTypeDate"
    GEOMETRY = "esriFieldTypeGeometry"
    BLOB = "esriFieldTypeBlob"
    RASTER = "esriFieldTypeRaster"
    GUID = "esriFieldTypeGUID"
    GLOBAL_ID = "esriFieldTypeGlobalID"


class DomainType(str, Enum):
    """Types of field domains in ArcGIS."""

    CODED_VALUE = "codedValue"
    RANGE = "range"


class CodedValue(BaseModel):
    """Represents a coded value in a coded value domain."""

    name: str
    code: str | int | float


class RangeValue(BaseModel):
    """Represents range constraints for a range domain."""

    min_value: int | float = Field(alias="minValue")
    max_value: int | float = Field(alias="maxValue")


class DomainInfo(BaseModel):
    """Information about field domains."""

    type: DomainType
    name: str | None = None
    coded_values: list[CodedValue] | None = Field(default=None, alias="codedValues")
    range_values: RangeValue | None = None


class FieldDefinition(BaseModel):
    """Represents a field definition from ArcGIS Feature Service."""

    model_config = {"populate_by_name": True}

    name: str
    type: FieldType
    alias: str | None = None
    length: int | None = None
    nullable: bool = True
    editable: bool = True
    domain: DomainInfo | None = None


class SpatialReference(BaseModel):
    """Spatial reference system information."""

    wkid: int | None = None
    latest_wkid: int | None = Field(default=None, alias="latestWkid")
    wkt: str | None = None


class LayerReference(BaseModel):
    """Basic layer reference from services endpoint."""

    id: int
    name: str
    parent_layer_id: int | None = Field(default=None, alias="parentLayerId")
    default_visibility: bool = Field(default=True, alias="defaultVisibility")
    sub_layer_ids: list[int] | None = Field(default=None, alias="subLayerIds")


class LayerInfo(BaseModel):
    """Detailed layer information including fields and metadata."""

    model_config = {"populate_by_name": True}

    id: int
    name: str
    type: str
    description: str | None = None
    geometry_type: GeometryType | None = Field(default=None, alias="geometryType")
    min_scale: float | None = Field(default=None, alias="minScale")
    max_scale: float | None = Field(default=None, alias="maxScale")
    fields: list[FieldDefinition] = Field(default_factory=list)
    capabilities: str | None = None


class ServiceReference(BaseModel):
    """Basic service reference from services endpoint."""

    name: str
    type: str


class ServicesResponse(BaseModel):
    """Response from ArcGIS Services endpoint."""

    current_version: float | None = Field(default=None, alias="currentVersion")
    services: list[ServiceReference] = Field(default_factory=list)
    folders: list[str] = Field(default_factory=list)


class FeatureServiceResponse(BaseModel):
    """Response from ArcGIS Feature Service metadata endpoint."""

    current_version: float | None = Field(default=None, alias="currentVersion")
    service_description: str | None = Field(default=None, alias="serviceDescription")
    has_version_info: bool | None = Field(default=None, alias="hasVersionedData")
    supports_disconnected_editing: bool | None = Field(
        default=None, alias="supportsDisconnectedEditing"
    )
    has_static_data: bool | None = Field(default=None, alias="hasStaticData")
    max_record_count: int | None = Field(default=None, alias="maxRecordCount")
    supported_query_formats: str | None = Field(
        default=None, alias="supportedQueryFormats"
    )
    capabilities: str | None = None
    description: str | None = None
    copyright_text: str | None = Field(default=None, alias="copyrightText")
    spatial_reference: SpatialReference | None = Field(
        default=None, alias="spatialReference"
    )
    initial_extent: dict[str, Any] | None = Field(default=None, alias="initialExtent")
    full_extent: dict[str, Any] | None = Field(default=None, alias="fullExtent")
    layers: list[LayerReference] = Field(default_factory=list)
    tables: list[LayerReference] = Field(default_factory=list)


class LayerResponse(BaseModel):
    """Response from ArcGIS Feature Layer metadata endpoint."""

    model_config = {"populate_by_name": True}

    current_version: float | None = Field(default=None, alias="currentVersion")
    id: int
    name: str
    type: str
    description: str | None = None
    geometry_type: GeometryType | None = Field(default=None, alias="geometryType")
    min_scale: float | None = Field(default=None, alias="minScale")
    max_scale: float | None = Field(default=None, alias="maxScale")
    default_visibility: bool | None = Field(default=None, alias="defaultVisibility")
    extent: dict[str, Any] | None = None
    has_attachments: bool | None = Field(default=None, alias="hasAttachments")
    html_popup_type: str | None = Field(default=None, alias="htmlPopupType")
    display_field: str | None = Field(default=None, alias="displayField")
    type_id_field: str | None = Field(default=None, alias="typeIdField")
    fields: list[FieldDefinition] = Field(default_factory=list)
    indexes: list[dict[str, Any]] | None = None
    relationships: list[dict[str, Any]] | None = None
    capabilities: str | None = None


class ServiceInfo(BaseModel):
    """Internal model for discovered service information."""

    name: str
    url: HttpUrl
    type: str
    folder: str | None = None


class ServiceMetadata(BaseModel):
    """Complete metadata for a Feature Service."""

    service_info: ServiceInfo
    service_response: FeatureServiceResponse | None = None
    layers: list[LayerInfo] = Field(default_factory=list)
    spatial_reference: int | None = None
    capabilities: list[str] = Field(default_factory=list)
    error: str | None = None
    processed_successfully: bool = False


class ProcessingResult(BaseModel):
    """Result of processing all services."""

    total_services: int
    successful_services: int
    failed_services: int
    generated_configs: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
