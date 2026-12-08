"""Density — grid evaluation, hotspot detection, region profiling, KDE metrics.

Everything that turns a fitted KDE into something a caller can act on: a grid to
evaluate it over, hotspot polygons cut from that grid, a kinematic profile of a
region, and the metrics used to judge how good the density is.
"""

from fangorn.roots.geospatial.science.density.grid import (
    KdeGridBounds,
    build_grid,
    evaluate_density_grid,
    grid_resolvable_bandwidth_km,
    kde_grid_bounds,
)
from fangorn.roots.geospatial.science.density.hotspots import find_hotspots
from fangorn.roots.geospatial.science.density.metrics import (
    hit_rate,
    log_density_lift,
    pai,
    pei,
    temporal_discrimination_auc,
)
from fangorn.roots.geospatial.science.density.region import profile_region

__all__ = [
    "KdeGridBounds",
    "build_grid",
    "evaluate_density_grid",
    "find_hotspots",
    "grid_resolvable_bandwidth_km",
    "hit_rate",
    "kde_grid_bounds",
    "log_density_lift",
    "pai",
    "pei",
    "profile_region",
    "temporal_discrimination_auc",
]
