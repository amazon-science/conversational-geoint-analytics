"""Dataset object classes for Xylem.

Provides concrete implementations for storing and serializing datasets.
"""

import json
from abc import ABC, abstractmethod
from io import BytesIO
from typing import Any, TypeAlias

import geopandas as gpd
import numpy as np
from geojson_pydantic import FeatureCollection
from pyarrow.lib import ArrowInvalid
from shapely.errors import ShapelyError
from shapely.geometry import shape
from shapely.ops import unary_union

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.dimensions import SpatialInfo
from fangorn.heartwood.utils import SafeEncoder
from fangorn.xylem.domain.models import WorkspaceObjectMeta

ALLOWED_OBJECT_TYPES: TypeAlias = FeatureCollection | gpd.GeoDataFrame


class DatasetObject(ABC):
    """Abstract base class for dataset objects."""

    data: ALLOWED_OBJECT_TYPES
    meta: WorkspaceObjectMeta

    def __init__(self, data: ALLOWED_OBJECT_TYPES, meta: WorkspaceObjectMeta):
        self.data = data
        self.meta = meta
        self.meta.info = self._generate_info()

    @abstractmethod
    def _build_details(self) -> str:
        raise NotImplementedError("Must be implemented by a subclass")

    def _generate_info(self) -> str:
        info = self.meta._generate_info()
        info += "\n" + self._build_details()
        return info

    def __repr__(self) -> str:
        self.meta.info = self._generate_info()
        return self.meta.info

    def __str__(self):
        return self.__repr__()

    def serialize(self) -> dict:
        """Serialize object data as a dictionary."""
        raise NotImplementedError("Must be implemented by a subclass")

    @classmethod
    def read(cls, data: bytes) -> ALLOWED_OBJECT_TYPES:
        raise NotImplementedError("Must be implemented by a subclass")

    @abstractmethod
    def write(cls) -> bytes:
        raise NotImplementedError("Must be implemented by a subclass")

    @property
    def empty(self) -> bool:
        raise NotImplementedError("Must be implemented by a sublcass")


class ParquetStorageMixin:
    """Mixin for parquet storage operations."""

    def write_parquet_bytes(self, df: gpd.pd.DataFrame) -> bytes:
        try:
            for col in df.select_dtypes(include=["object", "string"]):
                if df[col].dtype == "object":
                    # astype(str) blows up on array-valued cells — leave those.
                    try:
                        empty_mask = df[col].astype(str) == ""
                        if empty_mask.any():
                            df.loc[empty_mask, col] = np.nan
                    except (ValueError, TypeError):
                        logger.warning(f"Skipping complex object column: {col}")
                else:
                    empty_mask = df[col] == ""
                    if empty_mask.any():
                        df.loc[empty_mask, col] = np.nan

            logger.trace("writing parquet to buffer")
            buffer = BytesIO()
            df.to_parquet(buffer, compression="snappy")
            buffer.seek(0)
            logger.trace("returning buffer value")
            return buffer.getvalue()
        except ArrowInvalid:
            logger.exception(df.head(5))
            raise

    @classmethod
    def read_parquet_bytes(cls, data: bytes) -> gpd.pd.DataFrame:
        buffer = BytesIO(data)
        return gpd.pd.read_parquet(buffer)


class GeoParquetStorageMixin(ParquetStorageMixin):
    """Mixin for geoparquet storage operations."""

    @classmethod
    def read_parquet_bytes(cls, data: bytes) -> gpd.pd.DataFrame:
        buffer = BytesIO(data)
        return gpd.read_parquet(buffer)


class TableObject(DatasetObject, ParquetStorageMixin):
    """Dataset object for tabular data."""

    meta: WorkspaceObjectMeta
    data: gpd.pd.DataFrame

    @property
    def table_name(self):
        return self.meta.table_name

    @property
    def empty(self) -> bool:
        return self.data.empty

    def _build_details(self) -> str:
        details = f"<table name>{self.meta.table_name}</table name>"
        details += f"\n<columns>{self.data.columns}</columns>"
        return details

    def serialize(self) -> dict:
        return self.data.to_dict()

    @classmethod
    def read(cls, data: bytes) -> gpd.pd.DataFrame:
        table = cls.read_parquet_bytes(data)
        return table

    def write(self) -> bytes:
        return self.write_parquet_bytes(self.data)


class SpatialTableObject(DatasetObject, GeoParquetStorageMixin):
    """Dataset object for spatial data."""

    meta: WorkspaceObjectMeta
    data: FeatureCollection | gpd.GeoDataFrame

    def __init__(
        self,
        data: FeatureCollection | gpd.GeoDataFrame,
        meta: WorkspaceObjectMeta,
    ):
        DatasetObject.__init__(self, data, meta)
        self.set_extent()

    @property
    def table_name(self):
        return self.meta.table_name

    @property
    def empty(self) -> bool:
        if isinstance(self.data, FeatureCollection):
            return (not self.data) or len(self.data.features) == 0
        elif isinstance(self.data, gpd.GeoDataFrame):
            return self.data.empty

    def _ensure_spatial_dimensions(self):
        from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo  # noqa: PLC0415

        if self.meta.dimensions is None:
            self.meta.dimensions = Dimensions(spatial=SpatialInfo())
        elif self.meta.dimensions.spatial is None:
            self.meta.dimensions = self.meta.dimensions.model_copy(
                update={"spatial": SpatialInfo()}
            )

    def set_extent(self):
        self._ensure_spatial_dimensions()
        spatial = self.meta.dimensions.spatial
        if isinstance(self.data, FeatureCollection):
            fc: FeatureCollection = self.data
            if not fc.bbox:
                fc.bbox = []
                if fc.features:
                    try:
                        geoms = [shape(feat.geometry) for feat in fc.features]
                        fc.bbox = list(unary_union(geoms).bounds)
                    except ShapelyError:
                        logger.exception("Failed to create bbox with shapely")
            self.data = fc
            spatial.extent = fc.bbox
        elif isinstance(self.data, gpd.GeoDataFrame):
            if not self.data.empty:
                spatial.extent = list(self.data.total_bounds)
            logger.trace(f"Set extent to: {spatial.extent}")
        return self

    def _get_fc_columns(self, fc: FeatureCollection) -> str:
        return ", ".join(
            self.data.features[0].properties.keys()
            if self.data.features and self.data.features[0].properties
            else []
        )

    def _build_details(self) -> str:
        if isinstance(self.data, FeatureCollection):
            columns = self._get_fc_columns(self.data)
        elif isinstance(self.data, gpd.GeoDataFrame):
            columns = ", ".join(self.data.columns)
        details = f"<table name>{self.meta.table_name}</table name>"

        details += f"\n<columns>{columns}</columns>"
        extent = (
            self.meta.dimensions.spatial.extent
            if self.meta.dimensions and self.meta.dimensions.spatial
            else None
        )
        details += f"\n<extent>{extent}</extent>"
        return details

    def serialize(self) -> dict:
        """Serialize object data as a dictionary."""
        if isinstance(self.data, FeatureCollection):
            return self.data.model_dump()
        elif isinstance(self.data, gpd.GeoDataFrame):
            return SpatialTableObject._gdf_to_geojson(self.data).model_dump()

    @classmethod
    def _gdf_to_geojson(cls, gdf: gpd.GeoDataFrame) -> FeatureCollection:
        if not isinstance(gdf, gpd.GeoDataFrame):
            raise ValueError(
                f"Only able to convert GeoDataFrame to GeoJson, got {type(gdf)}"
            )

        geo_data = json.loads(json.dumps(gdf.__geo_interface__, cls=SafeEncoder))
        return FeatureCollection.model_validate(geo_data)

    @classmethod
    def read(cls, data: bytes) -> FeatureCollection:
        table = cls.read_parquet_bytes(data)
        return cls._gdf_to_geojson(table)

    def _geojson_to_gdf(self, data: FeatureCollection) -> gpd.GeoDataFrame:
        features = data.features

        if not features:
            return gpd.GeoDataFrame()

        geometries = []
        all_properties = []

        for feature in features:
            geometries.append(shape(feature.geometry))
            all_properties.append(feature.properties)

        if all_properties and any(all_properties):
            df = gpd.pd.DataFrame(all_properties)
            return gpd.GeoDataFrame(df, geometry=geometries)
        else:
            return gpd.GeoDataFrame(geometry=geometries)

    def write(self) -> bytes:
        if isinstance(self.data, FeatureCollection):
            logger.trace("creating dataframe from geojson")
            table = self._geojson_to_gdf(self.data)
        elif isinstance(self.data, gpd.GeoDataFrame):
            table = self.data
        else:
            raise ValueError(
                f"Unable to write SpatialTableObject with data type {type(self.data)}"
            )

        logger.trace("writing parquet bytes")
        return self.write_parquet_bytes(table)


# The columns ``coerce_spatial`` can build a GeoDataFrame from.
_CARRIES_GEOMETRY = frozenset({"geometry", "geometry_wkt"})


def _declared_coordinate_columns(
    df: gpd.pd.DataFrame, meta: WorkspaceObjectMeta
) -> tuple[str, str] | None:
    """The coordinate columns this object's caller declared, if the frame has them.

    A caller registering a frame of plain numbers is the only party that knows
    which of its columns are coordinates: ``SELECT length AS x, speed AS y`` is
    scatter-prep, and ``lat`` is a name a projected easting can wear. So the
    declaration is required — this path turns the answer into persisted geometry.

    A declaration naming columns the frame does not have is DROPPED, not honoured
    and not fatal: keeping it would leave the object reading as spatial with no
    geometry and no coordinates, which the read path answers with an empty layer.
    """
    spatial = meta.dimensions.spatial if meta.dimensions else None
    if spatial is None or not (spatial.latitude_column and spatial.longitude_column):
        return None
    present = {str(column) for column in df.columns}
    if spatial.latitude_column in present and spatial.longitude_column in present:
        return spatial.latitude_column, spatial.longitude_column
    logger.warning(
        f"Declared coordinate columns {spatial.latitude_column!r}/"
        f"{spatial.longitude_column!r} are not in the frame; storing it flat"
    )
    meta.dimensions = meta.dimensions.model_copy(
        update={"spatial": _spatial_without_coordinates(spatial)}
    )
    return None


def _spatial_without_coordinates(spatial: SpatialInfo) -> SpatialInfo | None:
    """The same dimension minus its coordinate pair, or None if that was all it had.

    An empty ``SpatialInfo`` still reads as spatial, so a dimension whose only
    content was the dropped pair has to go entirely.
    """
    remaining = spatial.model_dump(
        exclude={"latitude_column", "longitude_column", "crs"}
    )
    if not any(remaining.values()):
        return None
    return SpatialInfo(crs=spatial.crs, **remaining)


def _promote_to_spatial(
    df: gpd.pd.DataFrame, lat_col: str, lon_col: str, crs: str
) -> gpd.GeoDataFrame:
    """Convert a tabular DataFrame to a GeoDataFrame using lat/lon columns.

    Uses [longitude, latitude] order per the project's coordinate convention.
    The frame comes from the declaration: the columns hold plain numbers, so the
    only thing that says what they mean is whatever declared them coordinates.
    """
    geometry = gpd.GeoSeries(gpd.points_from_xy(df[lon_col], df[lat_col]), crs=crs)
    gdf = gpd.GeoDataFrame(df, geometry=geometry, crs=crs)
    logger.info(
        f"Promoted tabular dataset to spatial using declared columns "
        f"lat={lat_col!r}, lon={lon_col!r} ({len(gdf)} rows)"
    )
    return gdf


class DocumentObject(DatasetObject):
    """Dataset object for document blobs (markdown, HTML, code, SVG, etc.)."""

    meta: WorkspaceObjectMeta
    data: str | bytes

    @property
    def empty(self) -> bool:
        return not self.data

    def _build_details(self) -> str:
        details = ""
        if self.meta.mime_type:
            details += f"<mime_type>{self.meta.mime_type}</mime_type>"
        if self.meta.language:
            details += f"\n<language>{self.meta.language}</language>"
        return details

    def serialize(self) -> dict:
        return {
            "content": self.data
            if isinstance(self.data, str)
            else self.data.decode("utf-8")
        }

    @classmethod
    def read(cls, data: bytes) -> str:
        return data.decode("utf-8")

    def write(self) -> bytes:
        if isinstance(self.data, bytes):
            return self.data
        return self.data.encode("utf-8")


class DatasetObjectFactory:
    """Factory for creating dataset objects."""

    @classmethod
    def coerce_spatial(cls, data: Any) -> FeatureCollection | gpd.GeoDataFrame:
        """Attempts to coerce data into a FeatureCollection for SpatialTableObjects."""
        if isinstance(data, FeatureCollection):
            return data
        elif isinstance(data, dict):
            if "type" in data and data["type"] == "FeatureCollection":
                return FeatureCollection.model_validate(data)
        elif isinstance(data, gpd.GeoDataFrame):
            return data
        elif isinstance(data, gpd.pd.DataFrame):
            if "geometry" in data.columns:
                gdf = gpd.GeoDataFrame(
                    data, geometry=gpd.GeoSeries.from_wkt(data["geometry"])
                )
            elif "geometry_wkt" in data.columns:
                gdf = gpd.GeoDataFrame(
                    data, geometry=gpd.GeoSeries.from_wkt(data["geometry_wkt"])
                )
            else:
                raise ValueError(
                    "DataFrame must have geometry or geometry_wkt column "
                    "to coerce into a spatial dataset"
                )
            return gdf
        else:
            raise ValueError(
                f"Cannot create SpatialTableObject from provided data. "
                f"Data ({type(data)}):\n{data}"
            )

    @classmethod
    def create(cls, data: Any, meta: WorkspaceObjectMeta) -> DatasetObject:
        """Create a dataset object from data and metadata.

        Dispatches on ``meta.structure`` + ``meta.is_spatial``:
        - UNSTRUCTURED/BLOB → DocumentObject
        - STRUCTURED + declared coordinate columns → SpatialTableObject, with
          geometry built from those columns
        - STRUCTURED + spatial → SpatialTableObject
        - STRUCTURED (no spatial) → TableObject
        """
        if meta.structure in (DataStructure.UNSTRUCTURED, DataStructure.BLOB):
            if isinstance(data, (str, bytes)):
                meta.size = len(data.encode("utf-8") if isinstance(data, str) else data)
            return DocumentObject(data=data, meta=meta)

        if isinstance(data, list):
            data = gpd.pd.DataFrame(data)
        elif isinstance(data, dict) and not isinstance(data, gpd.pd.DataFrame):
            if not (data.get("type") == "FeatureCollection" and "features" in data):
                data = gpd.pd.DataFrame(
                    [data]
                    if not any(isinstance(v, list) for v in data.values())
                    else data
                )

        # Declared coordinate columns come FIRST: such a frame is spatial but
        # carries no geometry for ``coerce_spatial`` to find, so the generic
        # spatial branch below would reject it outright.
        if isinstance(data, gpd.pd.DataFrame) and not isinstance(
            data, gpd.GeoDataFrame
        ):
            lat_lon = _declared_coordinate_columns(data, meta)
            if lat_lon:
                lat_col, lon_col = lat_lon
                gdf = _promote_to_spatial(
                    data, lat_col, lon_col, meta.dimensions.spatial.crs
                )
                meta.size = len(gdf)
                return SpatialTableObject(data=gdf, meta=meta)
            # No declared coordinates. A frame carrying WKT geometry still has
            # something to build from, so it falls through to ``coerce_spatial``
            # below; only one with neither reaches the flat return, because that
            # call raises without geometry — failing the whole write over a lost
            # map affordance.
            if not _CARRIES_GEOMETRY & set(data.columns):
                meta.size = len(data)
                return TableObject(data=data, meta=meta)

        if meta.is_spatial:
            spatial_data = cls.coerce_spatial(data)
            logger.trace(f"coerced {type(data)} into {type(spatial_data)}")
            if isinstance(spatial_data, FeatureCollection):
                meta.size = len(spatial_data.features)
            elif isinstance(spatial_data, gpd.GeoDataFrame):
                meta.size = len(spatial_data)
            return SpatialTableObject(data=spatial_data, meta=meta)

        if (
            isinstance(data, dict)
            and data.get("type") == "FeatureCollection"
            and "features" in data
        ):
            from fangorn.heartwood.models.dimensions import (  # noqa: PLC0415
                Dimensions,
                SpatialInfo,
            )

            spatial_data = cls.coerce_spatial(data)
            if isinstance(spatial_data, FeatureCollection):
                meta.size = len(spatial_data.features)
            elif isinstance(spatial_data, gpd.GeoDataFrame):
                meta.size = len(spatial_data)
            meta.dimensions = Dimensions(spatial=SpatialInfo())
            return SpatialTableObject(data=spatial_data, meta=meta)

        if isinstance(data, gpd.pd.DataFrame):
            meta.size = len(data)
        return TableObject(data=data, meta=meta)

    @classmethod
    def read(
        cls,
        structure: DataStructure,
        data: bytes,
        *,
        is_spatial: bool = False,
    ) -> ALLOWED_OBJECT_TYPES | str:
        """Read a dataset object from bytes.

        Args:
            structure: The data structure type.
            data: Raw bytes to deserialize.
            is_spatial: Whether the dataset has spatial capability.
        """
        if structure in (DataStructure.UNSTRUCTURED, DataStructure.BLOB):
            return DocumentObject.read(data)
        if is_spatial:
            return SpatialTableObject.read(data)
        return TableObject.read(data)
