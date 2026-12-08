"""Geospatial utility functions — haversine, bearing, route distance."""

from __future__ import annotations

import numpy as np

EARTH_RADIUS_KM = 6371.0
"""Mean Earth radius in km — the one definition.

The IUGG arithmetic mean is 6371.0088 km; 6371.0 is the conventional rounding
and is what every haversine distance and kernel bandwidth in this package
assumes. It lived here *and* in kde/kernels.py, with four more bare literals
elsewhere. Deliberately not exported: it is shared internals, not a primitive an
agent should discover. tests/test_kde_kernels.py pins it against that external
reference rather than against the package's own usage.
"""


def haversine(
    lat1: float | np.ndarray,
    lon1: float | np.ndarray,
    lat2: float | np.ndarray,
    lon2: float | np.ndarray,
) -> float | np.ndarray:
    """Great-circle distance in km between two points (or arrays of points)."""
    lat1, lon1, lat2, lon2 = map(np.radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = np.sin(dlat / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.minimum(a, 1.0)))


def bearing(
    lat1: float | np.ndarray,
    lon1: float | np.ndarray,
    lat2: float | np.ndarray,
    lon2: float | np.ndarray,
) -> float | np.ndarray:
    """Initial bearing (degrees, 0-360) from point 1 to point 2."""
    lat1, lon1, lat2, lon2 = map(np.radians, [lat1, lon1, lat2, lon2])
    dlon = lon2 - lon1
    x = np.sin(dlon) * np.cos(lat2)
    y = np.cos(lat1) * np.sin(lat2) - np.sin(lat1) * np.cos(lat2) * np.cos(dlon)
    return np.degrees(np.arctan2(x, y)) % 360


def min_haversine_to_route(pts_rad: np.ndarray, route_rad: np.ndarray) -> np.ndarray:
    """Min haversine distance (km) from each point to nearest route waypoint.

    Args:
        pts_rad: (N, 2) array of [lat, lon] in radians.
        route_rad: (M, 2) array of route waypoints [lat, lon] in radians.

    Returns:
        1-D array of length N with minimum distance in km.
    """
    dists = np.empty(len(pts_rad))
    for i, p in enumerate(pts_rad):
        dlat = route_rad[:, 0] - p[0]
        dlon = route_rad[:, 1] - p[1]
        a = (
            np.sin(dlat / 2) ** 2
            + np.cos(p[0]) * np.cos(route_rad[:, 0]) * np.sin(dlon / 2) ** 2
        )
        d = 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.minimum(a, 1.0)))
        dists[i] = d.min()
    return dists


def interpolate_great_circle(
    lat1: float, lon1: float, lat2: float, lon2: float, fraction: float
) -> tuple[float, float]:
    """Point a given fraction along the great circle between two positions.

    Spherical rather than linear interpolation of latitude and longitude: the two diverge with
    distance and latitude. At 56 degrees north the midpoint of a one-hour vessel step differs by
    about 10 m and a three-hour step by about 90 m -- small beside the errors being measured, but
    a systematic bias towards the equator, and free to avoid. The gap grows quickly with
    distance: 53 km at the midpoint of a 1000 km path at 70 degrees north.

    Args:
        lat1: Start latitude in degrees.
        lon1: Start longitude in degrees.
        lat2: End latitude in degrees.
        lon2: End longitude in degrees.
        fraction: Position along the arc, 0.0 at the start and 1.0 at the end. Values outside
            [0, 1] extrapolate along the same great circle.

    Returns:
        ``(lat, lon)`` in degrees.
    """
    if fraction == 0.0:
        return (float(lat1), float(lon1))
    if fraction == 1.0:
        return (float(lat2), float(lon2))

    p1, l1, p2, l2 = map(np.deg2rad, (lat1, lon1, lat2, lon2))
    # Haversine rather than acos: acos loses precision at small separations.
    d = 2 * np.arcsin(
        np.sqrt(
            np.sin((p2 - p1) / 2) ** 2
            + np.cos(p1) * np.cos(p2) * np.sin((l2 - l1) / 2) ** 2
        )
    )
    if d == 0.0:
        return (float(lat1), float(lon1))

    a = np.sin((1 - fraction) * d) / np.sin(d)
    b = np.sin(fraction * d) / np.sin(d)
    x = a * np.cos(p1) * np.cos(l1) + b * np.cos(p2) * np.cos(l2)
    y = a * np.cos(p1) * np.sin(l1) + b * np.cos(p2) * np.sin(l2)
    z = a * np.sin(p1) + b * np.sin(p2)
    return (
        float(np.rad2deg(np.arctan2(z, np.hypot(x, y)))),
        float(np.rad2deg(np.arctan2(y, x))),
    )
