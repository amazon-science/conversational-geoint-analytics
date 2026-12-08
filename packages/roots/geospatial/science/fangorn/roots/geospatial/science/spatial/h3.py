"""H3 hexagonal spatial indexing utilities."""

from __future__ import annotations

import h3
import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import resolve_col


def h3_resolution_for_distance(meters: float) -> int:
    """Select H3 resolution whose edge length approximates the given distance."""

    for res in range(16):
        edge_m = h3.average_hexagon_edge_length(res, unit="m")
        if edge_m <= meters:
            return res
    return 15


def assign_h3_cells(
    df: pd.DataFrame,
    lat_col: str = "LAT",
    lon_col: str = "LON",
    resolution: int = 4,
) -> pd.DataFrame:
    """Add an h3_cell column to a DataFrame.

    Args:
        df: Input DataFrame with lat/lon columns.
        lat_col: Latitude column name.
        lon_col: Longitude column name.
        resolution: H3 resolution (0-15).

    Returns:
        DataFrame with added h3_cell column.
    """
    result = df.copy()
    lat_col = resolve_col(result, lat_col)
    lon_col = resolve_col(result, lon_col)
    lats = result[lat_col].values
    lons = result[lon_col].values
    cells = np.array([
        h3.latlng_to_cell(lat, lon, resolution) for lat, lon in zip(lats, lons)
    ])
    result["h3_cell"] = cells
    return result
