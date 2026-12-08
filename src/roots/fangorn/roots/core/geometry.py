"""Shared geometry utilities for Roots integrations.

This module provides CRS transformation and geometry operations used across
ESRI, OGC, and STAC integrations. All functions follow the coordinate order
convention documented in .kiro/steering/coordinates.md.

Coordinate Order Convention:
    All internal geometry handling uses [longitude, latitude] (x, y) order,
    which is the GeoJSON and Shapely standard. PyProj transformations always
    use `always_xy=True` to maintain this convention.

    Coordinate flipping for external services that require [lat, lon] order
    should only happen at the request boundary, not in shared utilities.
"""

import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

import anyio
import geopandas as gpd
import pandas as pd
from pyproj import CRS, Transformer
from shapely import wkt
from shapely.geometry import Point, box
from shapely.ops import transform

if TYPE_CHECKING:
    from shapely import Geometry


# Default CRS for internal operations.
WGS84_SRID = 4326
WGS84 = f"EPSG:{WGS84_SRID}"
WEB_MERCATOR_SRID = 3857
WEB_MERCATOR = f"EPSG:{WEB_MERCATOR_SRID}"

# Codes that all mean Web Mercator. 900913 and 3785 are the deprecated
# spellings OGC services still advertise; 102100 and 102113 are the ESRI wkids.
_WEB_MERCATOR_CODES = frozenset({WEB_MERCATOR_SRID, 900913, 3785, 102100, 102113})

_TRAILING_CRS_CODE = re.compile(r"(\d+)\s*$")

# The latitude past which Web Mercator (EPSG:3857) is undefined.
MERCATOR_MAX_LATITUDE = 85.05112877980659

# Decimal places kept when re-emitting a clamped geometry; ~0.1 m at the equator.
_CLAMPED_WKT_PRECISION = 6


def is_web_mercator(crs: str | int) -> bool:
    """Whether a CRS code, name or urn means Web Mercator.

    Several codes do, and callers receive them in several spellings — an ESRI
    wkid as an int, an OGC ``EPSG:3857`` or a ``urn:ogc:def:crs:EPSG::900913``.
    The question is asked by anything that has to know whether a projection
    breaks at the poles, so it is answered once here.
    """
    if isinstance(crs, int):
        return crs in _WEB_MERCATOR_CODES
    match = _TRAILING_CRS_CODE.search(crs)
    return match is not None and int(match.group(1)) in _WEB_MERCATOR_CODES


def resolve_feature_id(feature: dict[str, Any] | None) -> str | None:
    """Resolve a stable feature id from a GeoJSON-like feature dict.

    Python mirror of the UI's ``resolveFeatureId`` (``lib/map/feature-identity``)
    so hover/selection on the map and server-side rendering agree.
    """
    if not feature:
        return None
    top = feature.get("id")
    if top is not None and str(top) != "":
        return str(top)
    props = feature.get("properties") or {}
    props_id = props.get("id")
    if props_id is not None and str(props_id) != "":
        return str(props_id)
    return None


def transform_crs(
    geometry: "Geometry",
    target_crs: str,
    source_crs: str = WGS84,
) -> "Geometry":
    """Transform geometry between coordinate reference systems.

    Uses PyProj with always_xy=True to maintain consistent [lon, lat] order.

    Args:
        geometry: Shapely geometry to transform.
        target_crs: Target CRS (e.g., "EPSG:3857").
        source_crs: Source CRS (default: "EPSG:4326").

    Returns:
        Transformed geometry in target CRS.

    Example:
        >>> from shapely.geometry import Point
        >>> point = Point(-122.4, 37.8)  # [lon, lat]
        >>> projected = transform_crs(point, "EPSG:3857")
    """
    if source_crs == target_crs:
        return geometry

    source = CRS.from_string(source_crs)
    target = CRS.from_string(target_crs)

    # always_xy=True ensures consistent [x, y] / [lon, lat] order
    transformer = Transformer.from_crs(source, target, always_xy=True)

    return transform(transformer.transform, geometry)


def buffer_meters(
    geometry: "Geometry",
    distance_meters: float,
    source_crs: str = WGS84,
) -> "Geometry":
    """Buffer a geometry by a distance in meters.

    Projects to Web Mercator for accurate meter-based buffering,
    then projects back to the original CRS.

    Args:
        geometry: Shapely geometry to buffer.
        distance_meters: Buffer distance in meters.
        source_crs: Source CRS of the geometry (default: "EPSG:4326").

    Returns:
        Buffered geometry in the original CRS.

    Example:
        >>> from shapely.geometry import Point
        >>> point = Point(-122.4, 37.8)  # [lon, lat]
        >>> buffered = buffer_meters(point, 1000)  # 1km buffer
    """
    if distance_meters <= 0:
        return geometry

    # Project to Web Mercator for meter-based operations
    projected = transform_crs(geometry, WEB_MERCATOR, source_crs)

    buffered = projected.buffer(distance_meters)

    # Project back to original CRS
    return transform_crs(buffered, source_crs, WEB_MERCATOR)


def validate_coordinates(lon: float, lat: float) -> bool:
    """Validate that coordinates are within valid WGS84 ranges.

    Args:
        lon: Longitude value (-180 to 180).
        lat: Latitude value (-90 to 90).

    Returns:
        True if coordinates are valid, False otherwise.
    """
    return -180 <= lon <= 180 and -90 <= lat <= 90


def geometry_bounds(geometry: "Geometry") -> tuple[float, float, float, float]:
    """Get the bounding box of a geometry.

    Args:
        geometry: Shapely geometry.

    Returns:
        Tuple of (minx, miny, maxx, maxy) in [lon, lat] order.
    """
    return geometry.bounds


def bounds_to_polygon(minx: float, miny: float, maxx: float, maxy: float) -> "Geometry":
    """Create a polygon from bounding box coordinates.

    Args:
        minx: Minimum x (longitude).
        miny: Minimum y (latitude).
        maxx: Maximum x (longitude).
        maxy: Maximum y (latitude).

    Returns:
        Shapely Polygon representing the bounding box.
    """
    return box(minx, miny, maxx, maxy)


def bbox_to_wkt(bbox: list[float]) -> str:
    """Convert a bounding box to WKT polygon.

    Args:
        bbox: [minLon, minLat, maxLon, maxLat]

    Returns:
        WKT string of the bounding box polygon.
    """
    return box(bbox[0], bbox[1], bbox[2], bbox[3]).wkt


def point_radius_to_wkt(lon: float, lat: float, radius_meters: float) -> str:
    """Convert a point+radius to WKT polygon (convex hull of buffer).

    Args:
        lon: Center longitude.
        lat: Center latitude.
        radius_meters: Radius in meters.

    Returns:
        WKT string of the buffered convex hull.
    """
    buffered = buffer_meters(Point(lon, lat), radius_meters)
    return buffered.convex_hull.wkt


def clamp_to_mercator_latitude(wkt_string: str) -> str:
    """Clamp latitudes to the Web Mercator limit, leaving other geometry alone.

    A geometry reaching ±90° is unprojectable, so an external service whose
    native CRS is 3857 rejects it; clamping keeps the request answerable.

    Returns the input unchanged when nothing needs clamping (the common case) or
    when it cannot be parsed, so a malformed geometry still reaches the service
    and produces the service's own error rather than one invented here.

    Args:
        wkt_string: WKT geometry in [longitude, latitude] order.

    Returns:
        The WKT, with any latitude outside the Mercator limit pulled onto it.
    """
    try:
        geom = wkt.loads(wkt_string)
    except Exception:  # noqa: BLE001 — let the service reject what it cannot read
        return wkt_string

    miny, maxy = geom.bounds[1], geom.bounds[3]
    if miny >= -MERCATOR_MAX_LATITUDE and maxy <= MERCATOR_MAX_LATITUDE:
        return wkt_string

    def clamp(x, y, z=None):
        limited = max(-MERCATOR_MAX_LATITUDE, min(MERCATOR_MAX_LATITUDE, y))
        return (x, limited) if z is None else (x, limited, z)

    return wkt.dumps(transform(clamp, geom), rounding_precision=_CLAMPED_WKT_PRECISION)


def safe_geoseries_from_wkt(
    values: "pd.Series", *, crs: str | None = None
) -> "gpd.GeoSeries":
    """Parse a column of WKT strings into a GeoSeries, tolerating bad cells.

    ``gpd.GeoSeries.from_wkt`` raises ``GEOSException: ParseException:
    Unknown type: ''`` on an empty-string cell, which aborts the whole read
    and fails every downstream spatial tool (Distance, Buffer, Intersect,
    …) over an entire dataset because of one malformed row. Datasets sourced
    from external feeds (ESRI/OGC) routinely carry blank or invalid geometry.

    This coerces empty/whitespace/null cells to ``None`` (they become null
    geometries) and passes ``on_invalid="ignore"`` so any other malformed WKT
    also becomes null rather than raising — a per-row skip instead of a
    whole-dataset failure.

    Args:
        values: Series of WKT strings (may contain None/empty/invalid cells).
        crs: Optional CRS to assign to the resulting GeoSeries.

    Returns:
        GeoSeries with parseable geometries; null where a cell was empty or
        invalid. Index is preserved.
    """
    cleaned = values.where(values.notna(), None).map(
        lambda v: v if isinstance(v, str) and v.strip() else None
    )
    return gpd.GeoSeries.from_wkt(cleaned, crs=crs, on_invalid="ignore")


def get_utm_crs(lon: float, lat: float) -> str:
    """Determine the appropriate UTM CRS for a given longitude/latitude.

    UTM zones are 6 degrees wide, numbered 1-60 from west to east.
    Northern hemisphere uses EPSG:326XX, southern uses EPSG:327XX.

    Args:
        lon: Longitude in degrees (-180 to 180).
        lat: Latitude in degrees (-90 to 90).

    Returns:
        UTM CRS string (e.g., "EPSG:32618" for zone 18N).

    Example:
        >>> get_utm_crs(-77.0, 38.9)  # Washington DC
        'EPSG:32618'
    """
    # Calculate UTM zone number (1-60)
    zone = int((lon + 180) / 6) + 1

    if zone > 60:
        zone = 60
    if zone < 1:
        zone = 1

    # Northern hemisphere: EPSG:326XX, Southern: EPSG:327XX
    if lat >= 0:
        return f"EPSG:326{zone:02d}"
    else:
        return f"EPSG:327{zone:02d}"


async def run_cpu_bound(fn: Callable[[], "Geometry"]) -> "Geometry":
    """Run a CPU-bound geometry operation in a thread to avoid blocking the event loop.

    Args:
        fn: Zero-argument callable that performs the CPU work.

    Returns:
        The result of fn().
    """
    return await anyio.to_thread.run_sync(fn)


async def transform_crs_batch_async(
    geometries: Sequence["Geometry"],
    target_crs: str,
    source_crs: str = WGS84,
) -> list["Geometry"]:
    """Transform a batch of geometries off the asyncio event loop.

    CRS transforms via PyProj/Shapely are CPU-bound. Running a batch in a
    thread prevents the event loop from being starved during pagination.

    Args:
        geometries: Sequence of Shapely geometries to transform.
        target_crs: Target CRS (e.g., "EPSG:4326").
        source_crs: Source CRS (e.g., "EPSG:3857").

    Returns:
        List of transformed geometries.
    """
    if source_crs == target_crs or not geometries:
        return list(geometries)

    def _do_transforms() -> list["Geometry"]:
        source = CRS.from_string(source_crs)
        target = CRS.from_string(target_crs)
        transformer = Transformer.from_crs(source, target, always_xy=True)
        return [transform(transformer.transform, g) for g in geometries]

    return await anyio.to_thread.run_sync(_do_transforms)
