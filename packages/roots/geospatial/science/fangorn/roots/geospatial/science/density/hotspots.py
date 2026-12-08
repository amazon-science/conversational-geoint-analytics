"""Hotspot detection via watershed segmentation on density grids."""

from __future__ import annotations

import numpy as np
import pandas as pd
from matplotlib.path import Path
from scipy.ndimage import binary_dilation
from skimage.feature import peak_local_max
from skimage.measure import find_contours
from skimage.segmentation import watershed

from fangorn.roots.geospatial.science.schema import resolve_col

# Peak separation as a fraction of the grid width, used when the caller does not
# name a distance. Peak separation is a scale-relative idea — "distinct clusters"
# means something different across a harbour and across a coastline — so the
# default is expressed against the analysis extent rather than in kilometres.
# 0.05 is chosen to reproduce the previous fixed 30 km default at the regional
# scale where it worked: on a 564 km scene it derives 25.9 km, and on an 18 km
# scene 1.1 km, where 30 km exceeded the whole grid.
_DEFAULT_SEPARATION_FRACTION = 0.05


def find_hotspots(
    density_grid: np.ndarray,
    grid_lats: np.ndarray,
    grid_lons: np.ndarray,
    df: pd.DataFrame | None = None,
    min_distance_km: float | None = None,
    min_prominence: float = 0.1,
    min_peak_fraction: float = 0.05,
    lat_col: str = "LAT",
    lon_col: str = "LON",
) -> list[dict]:
    """Identify hotspots from a density grid using watershed segmentation.

    Args:
        density_grid: 2D density array.
        grid_lats: 1D latitude array.
        grid_lons: 1D longitude array.
        df: Optional DataFrame for observation counting within boundaries.
        min_distance_km: Minimum separation between peaks. ``None`` (the default)
            derives it from the grid as ``_DEFAULT_SEPARATION_FRACTION`` of the
            grid width, because a separation that suits one analysis extent
            cannot suit another: the previous fixed 30 km default was 7 cells on
            a regional grid and 170 cells on a harbour-scale one, wider than the
            grid itself, so peak detection had nothing left to search and
            ``FindHotspots`` returned zero hotspots on a scene with three obvious
            clusters. The derived value reproduces the old behaviour where
            it worked — 25.9 km on a 564 km scene — and gives 1.1 km on an 18 km
            one. Pass a number to override.
        min_prominence: Minimum prominence as fraction of peak density.
        min_peak_fraction: Minimum peak density as a fraction of the global
            maximum density. Peaks below this floor are near-zero density noise
            (e.g. a handful of transiting pings lingering at a route waypoint)
            and are rejected. The prominence gate alone cannot catch these: for a
            near-zero peak the ``min_prominence * peak_val`` threshold collapses
            toward zero, so almost any bump survives. Set to 0 to disable.
        lat_col: Latitude column in df.
        lon_col: Longitude column in df.

    Returns:
        List of hotspot dicts sorted by peak_density descending.
    """
    if density_grid.max() == 0:
        return []

    peak_floor = min_peak_fraction * float(density_grid.max())

    if df is not None:
        lat_col = resolve_col(df, lat_col)
        lon_col = resolve_col(df, lon_col)

    grid_res = len(grid_lats)
    dlat_km = (grid_lats[-1] - grid_lats[0]) / (grid_res - 1) * 111.0
    dlon_km = (
        (grid_lons[-1] - grid_lons[0])
        / (grid_res - 1)
        * 111.0
        * np.cos(np.radians(np.mean(grid_lats)))
    )
    avg_cell_km = (dlat_km + dlon_km) / 2
    if min_distance_km is None:
        min_dist_cells = max(1, int(round(_DEFAULT_SEPARATION_FRACTION * grid_res)))
    else:
        min_dist_cells = max(1, int(round(min_distance_km / avg_cell_km)))

    # exclude_border is passed explicitly because skimage defaults it to
    # min_distance, which welded "how far apart must peaks be" to "how wide a
    # border cannot hold a peak" — one number doing two unrelated jobs. Asking
    # for stricter separation then progressively blinded more of the map, and at
    # the old 30 km default the whole grid was ineligible. A peak at the edge of
    # the analysed extent is ordinary, not an artefact: a terminal at a harbour
    # mouth or an anchorage at the edge of the requested AOI.
    peaks = peak_local_max(
        density_grid, min_distance=min_dist_cells, exclude_border=False
    )
    if len(peaks) == 0:
        return []

    # Watershed segmentation
    markers = np.zeros_like(density_grid, dtype=np.int32)
    for i, (r, c) in enumerate(peaks):
        markers[r, c] = i + 1
    labels = watershed(-density_grid, markers=markers, mask=density_grid > 0)

    lon_grid, lat_grid = np.meshgrid(grid_lons, grid_lats)
    hotspots = []

    for i, (r, c) in enumerate(peaks):
        lid = i + 1
        peak_val = float(density_grid[r, c])

        # Reject near-zero-density peaks (route waypoints, not real clusters).
        if peak_val < peak_floor:
            continue

        basin = labels == lid

        # Saddle density (highest density on basin boundary)
        dilated = binary_dilation(basin)
        border = dilated & ~basin & (labels > 0)
        saddle = float(density_grid[border].max()) if border.any() else 0.0
        prominence = peak_val - saddle

        if prominence < min_prominence * peak_val:
            continue

        # Density-weighted centroid
        basin_d = np.where(basin, density_grid, 0)
        total_d = basin_d.sum()
        if total_d > 0:
            clat = float((basin_d * lat_grid).sum() / total_d)
            clon = float((basin_d * lon_grid).sum() / total_d)
        else:
            clat, clon = float(grid_lats[r]), float(grid_lons[c])

        # Boundary contour
        boundary = _extract_boundary(
            density_grid, basin, saddle, r, c, grid_lats, grid_lons, grid_res
        )

        hs = {
            "peak_density": peak_val,
            "saddle_density": saddle,
            "prominence": prominence,
            "peak_latlon": (float(grid_lats[r]), float(grid_lons[c])),
            "centroid": (round(clat, 4), round(clon, 4)),
            "boundary": boundary,
            "area_cells": int(basin.sum()),
        }

        if df is not None and boundary and len(boundary) >= 3:
            mask = Path(boundary).contains_points(
                np.column_stack([df[lat_col].values, df[lon_col].values])
            )
            hs["total_obs"] = int(mask.sum())
        else:
            hs["total_obs"] = 0

        hotspots.append(hs)

    hotspots.sort(key=lambda h: h["peak_density"], reverse=True)
    for i, hs in enumerate(hotspots):
        hs["label"] = f"Hotspot {i + 1}"
    return hotspots


def _extract_boundary(
    density, basin, saddle_level, peak_row, peak_col, grid_lats, grid_lons, grid_res
):
    level = max(saddle_level, density[basin].min()) if basin.any() else 0
    if level <= 0:
        level = density[basin].max() * 0.01 if basin.any() else 0

    masked = np.where(basin, density, 0)
    contours = find_contours(masked, level=level)
    if not contours:
        contours = find_contours(basin.astype(float), level=0.5)

    best = _select_contour(contours, peak_row, peak_col)
    if best is None:
        return []

    return [
        (
            float(np.interp(r, np.arange(grid_res), grid_lats)),
            float(np.interp(c, np.arange(grid_res), grid_lons)),
        )
        for r, c in best
    ]


def _select_contour(contours, peak_row, peak_col):
    for contour in contours:
        if len(contour) < 3:
            continue
        if Path(contour).contains_point((peak_row, peak_col)):
            return contour
    best, best_dist = None, float("inf")
    for contour in contours:
        d = ((contour[:, 0] - peak_row) ** 2 + (contour[:, 1] - peak_col) ** 2).min()
        if d < best_dist:
            best_dist, best = d, contour
    return best
