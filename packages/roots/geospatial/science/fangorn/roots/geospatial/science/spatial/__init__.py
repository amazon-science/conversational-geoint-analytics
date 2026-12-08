"""Spatial primitives — geodesy, H3 indexing, space-time correlation.

Only genuinely spatial code lives here. Per-cell time series and cycle
detection are in :mod:`fangorn.roots.geospatial.science.cells`, distribution comparison in
:mod:`fangorn.roots.geospatial.science.stats`, and region kinematic profiling — which builds a
KDE — in :mod:`fangorn.roots.geospatial.science.density.region`.
"""

from fangorn.roots.geospatial.science.spatial.correlation import (
    CorrelationBackend,
    DataFrameBackend,
    correlation_matrix,
    pairwise_cooccurrence,
    spacetime_correlate,
)
from fangorn.roots.geospatial.science.spatial.geo import (
    bearing,
    haversine,
    interpolate_great_circle,
    min_haversine_to_route,
)
from fangorn.roots.geospatial.science.spatial.h3 import (
    assign_h3_cells,
    h3_resolution_for_distance,
)

__all__ = [
    "CorrelationBackend",
    "DataFrameBackend",
    "assign_h3_cells",
    "bearing",
    "correlation_matrix",
    "h3_resolution_for_distance",
    "haversine",
    "interpolate_great_circle",
    "min_haversine_to_route",
    "pairwise_cooccurrence",
    "spacetime_correlate",
]
