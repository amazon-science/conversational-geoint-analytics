"""Spatial analytics services — delegates to fangorn.roots.geospatial.science.

Only I/O-bound services (artifacts, correlation) remain here.
Pure computation is provided by fangorn.roots.geospatial.science.
"""

from fangorn.roots.geospatial.science.schema import resolve_col
from fangorn.roots.geospatial.science.signal import (
    analyze_circular,
    analyze_distribution,
    analyze_periodicity,
    analyze_spatial,
    analyze_temporal_autocorrelation,
    analyze_trend,
    estimate_bandwidth,
)

__all__ = [
    "analyze_circular",
    "analyze_distribution",
    "analyze_periodicity",
    "analyze_spatial",
    "analyze_temporal_autocorrelation",
    "analyze_trend",
    "estimate_bandwidth",
    "resolve_col",
]
