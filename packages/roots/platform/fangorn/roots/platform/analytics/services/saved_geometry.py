"""Geometry for a frame saved from the notebook, when the caller declares one.

``workspace.save`` writes a plain DataFrame as a tabular dataset. A frame the
agent built in pandas often holds positions, though, and a tabular dataset
cannot go on the map. Only the caller knows which columns are coordinates (a
``lat`` column can hold an easting, ``x``/``y`` can be scatter-plot axes), so
nothing here reads meaning from a column name: geometry comes either from an
explicit ``latitude_column``/``longitude_column`` declaration, or from a
GeoDataFrame, whose geometry the GeoParquet metadata already declares.

Either way the result is a GeoDataFrame in EPSG:4326 whose geometry column is
named ``geometry`` — the column storage serializes and the map reads.
"""

from __future__ import annotations

import io

import geopandas as gpd
import pandas as pd
import pyarrow.parquet as pq
from pyproj import CRS
from pyproj.exceptions import CRSError

from fangorn.roots.core.geometry import WGS84, validate_coordinates

__all__ = [
    "SpatialDeclarationError",
    "geometry_from_coordinates",
    "is_geoparquet",
    "keep_geodataframe_geometry",
    "read_saved_frame",
    "spatial_frame_for_save",
]

_GEOMETRY = "geometry"
_MAX_LISTED_COLUMNS = 20


class SpatialDeclarationError(ValueError):
    """A declared coordinate pair or GeoDataFrame that cannot become a map layer."""


def is_geoparquet(raw: bytes) -> bool:
    """Whether a parquet payload was written from a GeoDataFrame.

    GeoPandas records its geometry columns and CRS under the ``geo`` schema
    metadata key; a plain ``DataFrame.to_parquet`` never writes it.
    """
    metadata = pq.read_schema(io.BytesIO(raw)).metadata or {}
    return b"geo" in metadata


def geometry_from_coordinates(
    frame: pd.DataFrame,
    *,
    latitude_column: str,
    longitude_column: str,
    crs: str | None,
) -> gpd.GeoDataFrame:
    """Build point geometry from two declared coordinate columns.

    The declared columns stay in the frame as ordinary columns. A row with
    either coordinate null gets no geometry; it is kept, and the map skips it.

    Args:
        frame: The decoded frame. Must not already have a ``geometry`` column.
        latitude_column: Column holding latitude (Y).
        longitude_column: Column holding longitude (X).
        crs: CRS the two columns are expressed in; None means EPSG:4326.

    Returns:
        The frame with point geometry, reprojected to EPSG:4326.

    Raises:
        SpatialDeclarationError: A declared column is missing, not numeric,
            holds no coordinates, or holds values out of range.
    """
    # Stricter than LoadVectorAsset's tabular reader (which coerces bad values
    # to null and infers columns by name): here the caller declared the pair,
    # so a column that cannot hold coordinates is a mistake to report.
    roles = {longitude_column: "longitude_column", latitude_column: "latitude_column"}
    if longitude_column == latitude_column:
        raise SpatialDeclarationError(
            f"latitude_column and longitude_column are both '{latitude_column}'; "
            "they must name two different columns."
        )
    for column, role in roles.items():
        if column not in frame.columns:
            raise SpatialDeclarationError(
                f"{role} '{column}' is not a column of the DataFrame. "
                f"Columns: {_listed(frame)}."
            )
        series = frame[column]
        if not pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(
            series
        ):
            raise SpatialDeclarationError(
                f"{role} '{column}' has dtype {series.dtype}, not a number, so it "
                "cannot hold coordinates. Convert it first, e.g. "
                f"df['{column}'] = pd.to_numeric(df['{column}'])."
            )

    source_crs = _parse_crs(crs)
    lon = frame[longitude_column].astype("float64")
    lat = frame[latitude_column].astype("float64")
    present = lon.notna() & lat.notna()
    if len(frame) and not present.any():
        raise SpatialDeclarationError(
            f"Columns '{latitude_column}'/'{longitude_column}' hold no coordinates: "
            "every row has at least one of them null."
        )

    points = gpd.GeoSeries(
        gpd.points_from_xy(lon, lat), index=frame.index, crs=source_crs
    )
    points[~present] = None
    gdf = gpd.GeoDataFrame(frame, geometry=points, crs=source_crs)
    gdf = _to_wgs84(gdf)
    _check_axis_range(gdf.geometry.x, lon, longitude_column, source_crs, axis="x")
    _check_axis_range(gdf.geometry.y, lat, latitude_column, source_crs, axis="y")
    return gdf


def keep_geodataframe_geometry(
    gdf: gpd.GeoDataFrame, *, crs: str | None
) -> gpd.GeoDataFrame:
    """Prepare a GeoDataFrame's own geometry for storage.

    Args:
        gdf: The frame read back from GeoParquet, active geometry set.
        crs: CRS to assume when the frame carries none. Refused when it
            contradicts a CRS the frame already has.

    Returns:
        The frame in EPSG:4326 with its geometry column named ``geometry``.

    Raises:
        SpatialDeclarationError: More than one geometry column, a
            non-geometry column already named ``geometry``, a contradictory
            ``crs``, or coordinates that are not lon/lat when no CRS is known.
    """
    active = gdf.geometry.name
    extra = [
        str(c)
        for c in gdf.columns
        if c != active and isinstance(gdf[c].dtype, gpd.array.GeometryDtype)
    ]
    if extra:
        raise SpatialDeclarationError(
            f"The GeoDataFrame has more than one geometry column ('{active}' and "
            f"{', '.join(repr(c) for c in extra)}). A dataset has one geometry: "
            "drop the others, or convert them to text with .to_wkt(), then save."
        )
    if active != _GEOMETRY:
        if _GEOMETRY in gdf.columns:
            raise SpatialDeclarationError(
                f"The GeoDataFrame's geometry is '{active}', but it also has a "
                "non-geometry column named 'geometry', which the workspace "
                "reserves for the geometry. Rename that column and save again."
            )
        gdf = gdf.rename_geometry(_GEOMETRY)

    assumed = gdf.crs is None
    if assumed:
        gdf = gdf.set_crs(_parse_crs(crs))
    elif crs is not None and not gdf.crs.equals(_parse_crs(crs)):
        raise SpatialDeclarationError(
            f"crs='{crs}' contradicts the GeoDataFrame's own CRS "
            f"({gdf.crs.to_string()}). Leave crs= out to keep the frame's CRS, "
            "or reproject it first with gdf.to_crs(...)."
        )
    source_crs = gdf.crs.to_string()
    gdf = _to_wgs84(gdf)

    has_geometry = gdf.geometry.notna() & ~gdf.geometry.is_empty
    if not has_geometry.any():
        return gdf
    minx, miny, maxx, maxy = gdf.geometry[has_geometry].total_bounds
    if validate_coordinates(minx, miny) and validate_coordinates(maxx, maxy):
        return gdf
    if assumed and crs is None:
        raise SpatialDeclarationError(
            "The GeoDataFrame has no CRS and its coordinates exceed ±180/±90, "
            "so they are not longitude/latitude. Set the real CRS with "
            "gdf.set_crs(...) or pass crs=, then save again."
        )
    raise SpatialDeclarationError(
        f"The GeoDataFrame's coordinates fall outside ±180/±90 once read as "
        f"{source_crs} (bounds {[minx, miny, maxx, maxy]}), so they cannot be "
        "placed on the map. Check that the frame's CRS is the one its "
        "coordinates are in."
    )


def read_saved_frame(raw: bytes) -> pd.DataFrame:
    """Decode the payload, keeping a GeoDataFrame's geometry when it has one."""
    if is_geoparquet(raw):
        return gpd.read_parquet(io.BytesIO(raw))
    return pd.read_parquet(io.BytesIO(raw))


def spatial_frame_for_save(
    frame: pd.DataFrame,
    *,
    latitude_column: str | None,
    longitude_column: str | None,
    crs: str | None,
) -> gpd.GeoDataFrame:
    """The frame to persist: with geometry when declared, tabular otherwise.

    Raises:
        SpatialDeclarationError: The declaration is incomplete, contradictory,
            or names columns that cannot hold coordinates.
    """
    is_declared = latitude_column is not None or longitude_column is not None
    if (latitude_column is None) != (longitude_column is None):
        raise SpatialDeclarationError(
            "pass both latitude_column and longitude_column, or neither."
        )
    if isinstance(frame, gpd.GeoDataFrame):
        if is_declared:
            raise SpatialDeclarationError(
                "this is a GeoDataFrame, which already has geometry; do not also "
                "pass latitude_column/longitude_column. Pass a plain DataFrame "
                "to build point geometry from two columns instead."
            )
        return keep_geodataframe_geometry(frame, crs=crs)
    if is_declared:
        return geometry_from_coordinates(
            frame,
            latitude_column=latitude_column,
            longitude_column=longitude_column,
            crs=crs,
        )
    if crs is not None:
        raise SpatialDeclarationError(
            "crs= describes coordinate columns, but none were declared. Pass "
            "latitude_column and longitude_column too, or leave crs= out."
        )
    return gpd.GeoDataFrame(frame)


def _parse_crs(crs: str | None) -> str:
    """Normalize a caller's CRS to an ``EPSG:<code>``-style string."""
    if crs is None:
        return WGS84
    try:
        return CRS.from_user_input(crs).to_string()
    except CRSError as e:
        raise SpatialDeclarationError(
            f"crs='{crs}' is not a recognised coordinate reference system. "
            "Pass an EPSG code such as 'EPSG:4326' or 'EPSG:32631'."
        ) from e


def _to_wgs84(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if gdf.crs.equals(CRS.from_user_input(WGS84)):
        return gdf
    return gdf.to_crs(WGS84)


def _check_axis_range(
    projected: pd.Series,
    raw: pd.Series,
    column: str,
    source_crs: str,
    *,
    axis: str,
) -> None:
    """Refuse a coordinate column whose values do not land on the globe.

    Checked after reprojection, so one rule covers every input CRS: a value
    that is not a valid lon/lat in EPSG:4326 is out of range for its own CRS
    too (pyproj yields ``inf`` outside a projection's domain).
    """
    values = projected.dropna()
    if values.empty:
        return
    low, high = float(values.min()), float(values.max())
    if axis == "x":
        is_valid = validate_coordinates(low, 0.0) and validate_coordinates(high, 0.0)
        role, bounds = "longitude_column", "-180..180"
    else:
        is_valid = validate_coordinates(0.0, low) and validate_coordinates(0.0, high)
        role, bounds = "latitude_column", "-90..90"
    if is_valid:
        return
    hint = (
        "If these are projected coordinates, pass the frame's crs= (e.g. "
        "crs='EPSG:32631'). If the two columns are swapped, swap "
        "latitude_column and longitude_column."
        if source_crs == WGS84
        else f"Check that crs='{source_crs}' is the CRS these values are in."
    )
    raise SpatialDeclarationError(
        f"{role} '{column}' holds values outside {bounds} once read as "
        f"{source_crs} (min {raw.min()}, max {raw.max()}). {hint}"
    )


def _listed(frame: pd.DataFrame) -> str:
    names = [str(c) for c in frame.columns]
    more = " …" if len(names) > _MAX_LISTED_COLUMNS else ""
    return ", ".join(names[:_MAX_LISTED_COLUMNS]) + more
