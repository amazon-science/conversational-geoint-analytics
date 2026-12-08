"""Grid construction and density surface evaluation."""

from __future__ import annotations

from typing import NamedTuple

import numpy as np

from fangorn.roots.geospatial.science.kde.estimator import ProductKDE

# Cells that must span one kernel bandwidth for a grid to represent it. Two
# samples across the kernel's scale is the Nyquist reading — see
# grid_resolvable_bandwidth_km for why 1 is not enough.
_MIN_CELLS_PER_BANDWIDTH = 2.0


class KdeGridBounds(NamedTuple):
    """Padded lat/lon extent for KDE grid construction."""

    min_lat: float
    min_lon: float
    max_lat: float
    max_lon: float


def kde_grid_bounds(
    lats: np.ndarray,
    lons: np.ndarray,
    pad_fraction: float = 0.10,
    min_pad_deg: float = 0.05,
) -> KdeGridBounds:
    """Compute padded lat/lon bounds for KDE grid construction.

    Without padding, KDE cells at the exact data extent have artificially low
    density because there are no observations beyond the edge to contribute
    weight — edge clusters get clipped or missed entirely by watershed
    segmentation.  A 10% expansion (floored at 0.05°) matches standard
    practice in raster analysis.

    Args:
        lats: Observation latitudes.
        lons: Observation longitudes.
        pad_fraction: Fractional expansion applied to each axis range.
        min_pad_deg: Minimum padding in degrees (guards against point/line data).

    Returns:
        KdeGridBounds(min_lat, min_lon, max_lat, max_lon) suitable for
        passing to build_grid.
    """
    lats = np.asarray(lats, dtype=np.float64)
    lons = np.asarray(lons, dtype=np.float64)
    lat_range = float(lats.max() - lats.min())
    lon_range = float(lons.max() - lons.min())
    pad_lat = max(lat_range * pad_fraction, min_pad_deg)
    pad_lon = max(lon_range * pad_fraction, min_pad_deg)
    return KdeGridBounds(
        min_lat=float(lats.min()) - pad_lat,
        min_lon=float(lons.min()) - pad_lon,
        max_lat=float(lats.max()) + pad_lat,
        max_lon=float(lons.max()) + pad_lon,
    )


def build_grid(
    bounds: tuple[float, float, float, float],
    grid_res: int = 100,
) -> dict:
    """Build a regular lat/lon grid covering a bounding box.

    Args:
        bounds: (min_lat, min_lon, max_lat, max_lon).
        grid_res: Points per axis.

    Returns:
        Dict with grid_lats, grid_lons, grid_res, avg_cell_km.
    """
    min_lat, min_lon, max_lat, max_lon = bounds
    grid_lats = np.linspace(min_lat, max_lat, grid_res)
    grid_lons = np.linspace(min_lon, max_lon, grid_res)
    dlat_km = (max_lat - min_lat) / (grid_res - 1) * 111.0
    dlon_km = (
        (max_lon - min_lon)
        / (grid_res - 1)
        * 111.0
        * np.cos(np.radians((min_lat + max_lat) / 2))
    )
    return {
        "grid_lats": grid_lats,
        "grid_lons": grid_lons,
        "grid_res": grid_res,
        "avg_cell_km": (dlat_km + dlon_km) / 2,
    }


def grid_resolvable_bandwidth_km(
    bandwidth_km: float,
    avg_cell_km: float,
    min_cells_per_bandwidth: float = _MIN_CELLS_PER_BANDWIDTH,
) -> float:
    """Raise a bandwidth to the smallest value the grid can represent.

    A grid samples a density surface at discrete nodes, so it cannot represent
    structure finer than its own cell. When the kernel is narrower than a cell,
    each observation's contribution lands in essentially one node and the value
    sampled there depends on where the node happens to fall relative to the
    kernel's centre — the surface is aliased. Peak *heights* then become an
    artefact of grid alignment rather than a measurement of the data, which is
    ruinous for anything that compares peaks to each other: a cluster whose peak
    node fell off-centre is scored as near-empty and discarded.

    This is not a hypothetical. Three equally obvious port clusters spread over a
    453 km extent, each only a few hundred metres across, yielded 10, 1, 4 and 3
    hotspots at grid resolutions of 50, 100, 150 and 200 — the count tracked the
    grid rather than the data, and at the default resolution of 100 two of the
    three ports were culled as noise. Enforcing this floor returns 3 at every one
    of those resolutions.

    Resolving the kernel by refining the grid instead is not generally
    affordable: at a 1000:1 extent-to-bandwidth ratio it needs ~1800 nodes per
    axis, and cost grows with their product. Smoothing to the grid costs nothing
    and is the honest reading — a coarse grid genuinely cannot distinguish
    structure below its cell, so it should report the surface it can support.

    Args:
        bandwidth_km: Kernel bandwidth the caller asked for, in km.
        avg_cell_km: Grid cell size, from ``build_grid``'s ``avg_cell_km``.
        min_cells_per_bandwidth: Cells that must span one bandwidth. The default
            of 2 is the Nyquist reading — two samples across the kernel's scale
            is the least that represents it. 1 is not enough in practice (it
            recovered 2 of the 3 ports above); 3 behaves the same as 2.

    Returns:
        ``bandwidth_km`` when the grid already resolves it, otherwise the
        smallest bandwidth this grid can carry. Never lowers the bandwidth.
    """
    if avg_cell_km <= 0:
        return bandwidth_km
    return max(float(bandwidth_km), min_cells_per_bandwidth * float(avg_cell_km))


def evaluate_density_grid(kde: ProductKDE, grid: dict, query: dict) -> np.ndarray:
    """Evaluate a ProductKDE on a grid, returning 2D density array.

    Args:
        kde: ProductKDE instance (must have spatial kernel fitted).
        grid: Output of build_grid.
        query: Non-spatial query dimensions (e.g. {"time": ...}).

    Returns:
        2D array of shape (grid_res, grid_res).
    """
    grid_data = kde.precompute_grid(grid["grid_lats"], grid["grid_lons"])
    density_flat = kde.evaluate_grid(grid_data, query)
    return density_flat.reshape(grid["grid_res"], grid["grid_res"])
