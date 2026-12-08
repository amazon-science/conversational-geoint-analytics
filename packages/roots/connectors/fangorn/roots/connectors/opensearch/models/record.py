"""Schema mapping and GeoDataFrame construction for OpenSearch responses.

Handles configurable field extraction from arbitrary OpenSearch document
structures, converting them into GeoDataFrames with proper geometry.
"""

from typing import Any

import geopandas as gpd
import pandas as pd
from shapely.geometry import MultiPolygon, Point, Polygon, box, shape

from fangorn.heartwood.logging import logger


def extract_nested_field(doc: dict, field_path: str) -> Any:
    """Extract a value from a nested dict using dot-notation path.

    Args:
        doc: The source document.
        field_path: Dot-separated path (e.g., "data.footprint").

    Returns:
        The value at the path, or None if not found.
    """
    parts = field_path.split(".")
    current = doc
    for part in parts:
        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None
        if current is None:
            return None
    return current


def parse_geometry(geo_value: Any) -> Point | Polygon | MultiPolygon | None:
    """Parse various geometry formats into a Shapely geometry.

    Supports:
    - GeoJSON dict ({"type": "Polygon", "coordinates": [...]})
    - Bounding box array [west, south, east, north]
    - Coordinate string "lat1 lon1 lat2 lon2 ..." (space-separated polygon format)
    - Point as [lon, lat] array

    Args:
        geo_value: Raw geometry value from the source document.

    Returns:
        Shapely geometry or None if unparseable.
    """
    if geo_value is None:
        return None

    try:
        # GeoJSON dict
        if isinstance(geo_value, dict) and "type" in geo_value:
            return shape(geo_value)

        # Bounding box array [west, south, east, north]
        if isinstance(geo_value, list) and len(geo_value) == 4:
            # Check if it's numeric (bbox) vs nested coords
            if all(isinstance(v, (int, float)) for v in geo_value):
                return box(geo_value[0], geo_value[1], geo_value[2], geo_value[3])

        # Space-separated polygon format: list of coordinate strings
        # e.g., ["lat1 lon1 lat2 lon2 ... lat1 lon1"]
        if isinstance(geo_value, list) and len(geo_value) > 0:
            if isinstance(geo_value[0], str):
                # Parse "lat lon lat lon ..." string
                coords_str = geo_value[0].split()
                if len(coords_str) >= 6:  # At least 3 points
                    coords = []
                    for i in range(0, len(coords_str), 2):
                        lat = float(coords_str[i])
                        lon = float(coords_str[i + 1])
                        coords.append((lon, lat))  # GeoJSON order: lon, lat
                    if len(coords) >= 3:
                        return Polygon(coords)

        # Point as [lon, lat]
        if isinstance(geo_value, list) and len(geo_value) == 2:
            if all(isinstance(v, (int, float)) for v in geo_value):
                return Point(geo_value[0], geo_value[1])

    except Exception as e:
        logger.debug(f"Failed to parse geometry: {e}")
        return None

    return None


def hits_to_geodataframe(
    hits: list[dict],
    geo_field: str,
    time_field: str,
    type_field: str,
    id_field: str,
) -> gpd.GeoDataFrame:
    """Convert OpenSearch hits to a GeoDataFrame.

    Args:
        hits: List of OpenSearch hit dicts (each with _source, _id).
        geo_field: Dot-path to geometry field in _source.
        time_field: Dot-path to temporal field in _source.
        type_field: Dot-path to type/category field in _source.
        id_field: Dot-path to unique ID field in _source.

    Returns:
        GeoDataFrame with geometry column and flattened attributes.
    """
    rows = []
    geometries = []

    for hit in hits:
        source = hit.get("_source", hit)  # Support both ES hits and raw docs
        record_id = hit.get("_id", "") or extract_nested_field(source, id_field) or ""

        geo_value = extract_nested_field(source, geo_field)
        time_value = extract_nested_field(source, time_field)
        type_value = extract_nested_field(source, type_field)

        geom = parse_geometry(geo_value)
        geometries.append(geom)

        row = {
            "record_id": str(record_id),
            "record_type": str(type_value or ""),
            "timestamp": str(time_value or ""),
        }

        # Flatten top-level source fields (skip nested dicts to avoid bloat)
        for key, value in source.items():
            if key in (geo_field.split(".")[0],):  # Skip the geo field itself
                continue
            if isinstance(value, (str, int, float, bool)):
                row[key] = value
            elif isinstance(value, list) and all(isinstance(v, str) for v in value):
                row[key] = "; ".join(value)

        rows.append(row)

    if not rows:
        return gpd.GeoDataFrame()

    df = pd.DataFrame(rows)
    gdf = gpd.GeoDataFrame(df, geometry=geometries, crs="EPSG:4326")
    return gdf
