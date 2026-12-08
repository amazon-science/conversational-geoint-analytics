"""Kinematic profiling — speed and bearing distributions for a region."""

from __future__ import annotations

from typing import Any

import numpy as np
from matplotlib.path import Path

from fangorn.roots.geospatial.science.kde.estimator import ProductKDE
from fangorn.roots.geospatial.science.kde.kernels import GaussianKernel, VonMisesKernel
from fangorn.roots.geospatial.science.schema import resolve_col
from fangorn.roots.geospatial.science.signal import analyze_circular, estimate_bandwidth


def profile_region(
    df,
    boundary: list[tuple[float, float]] | None = None,
    speed_col: str = "SPEED",
    bearing_col: str = "COURSE",
    lat_col: str = "LAT",
    lon_col: str = "LON",
    n_eval: int = 200,
) -> dict[str, Any]:
    """Build kinematic profile from speed and bearing data in a region.

    Args:
        df: DataFrame with speed, bearing, lat, lon columns.
        boundary: Optional polygon boundary [(lat, lon), ...] to filter observations.
        speed_col, bearing_col, lat_col, lon_col: Column names.
        n_eval: Evaluation points for KDE curves.

    Returns:
        A dict with exactly three keys:

        - ``n_obs`` (int): Number of observations inside ``boundary`` (all rows
          when no boundary is given) — the row count the profiles were built
          from, always present.
        - ``speed_profile`` (dict | None)
        - ``bearing_profile`` (dict | None)

        Both profiles are ``None`` when ``n_obs < 20``; ``n_obs`` is still
        reported, so a caller can distinguish "too little data" from "no data".

        ``speed_profile`` (speed in the units of ``speed_col`` — knots for AIS
        speed over ground; negative values are clamped to 0 first):

        - ``kde_x`` (list[float]): ``n_eval`` evenly spaced speeds from 0 to the
          99.5th percentile of the observed speeds.
        - ``kde_y`` (list[float]): Relative density at each ``kde_x`` — a mean
          of unnormalised Gaussian kernel weights, so it is a curve shape, not a
          PDF, and does not integrate to 1.
        - ``modes`` (list[dict]): Interior local maxima of that curve, sorted by
          descending density, each with ``value`` (speed), ``density`` and
          ``ratio_to_peak`` (in [0, 1], 1.0 for the tallest mode). May be empty.
        - ``n_modes`` (int): ``len(modes)``.
        - ``median`` / ``mean`` (float): Median and mean speed.
        - ``std`` (float): Population standard deviation of speed (ddof=0).

        ``bearing_profile`` (all angles in degrees):

        - ``kde_x`` (list[float]): ``n_eval`` evenly spaced bearings over
          0 to 360.
        - ``kde_y`` (list[float]): Relative circular density at each ``kde_x``,
          from unnormalised von Mises weights — again a shape, not a PDF.
        - ``modes`` (list[dict]): As above, with ``value`` in degrees. The grid
          endpoints are excluded, so a mode sitting exactly on due north can be
          missed.
        - ``n_modes`` (int): ``len(modes)``.
        - ``circular_mean`` (float in [0, 360)): Mean heading from the resultant
          vector.
        - ``R1`` (float in [0, 1]): First-order mean resultant length — 0 for
          headings spread uniformly around the circle, 1 for a single shared
          heading. Being first-order it reads near 0 for a two-way lane whose
          traffic runs in opposite directions; the second-order R2 that would
          detect that is not returned here.
        - ``kappa`` (float in [0.5, 50]): von Mises concentration derived from
          ``R1`` and clipped to that range, so 0.5 and 50 are saturation
          values rather than measurements.
    """
    speed_col = resolve_col(df, speed_col)
    bearing_col = resolve_col(df, bearing_col)
    lat_col = resolve_col(df, lat_col)
    lon_col = resolve_col(df, lon_col)

    if boundary and len(boundary) >= 3:
        pts = np.column_stack([df[lat_col].values, df[lon_col].values])
        mask = Path(boundary).contains_points(pts)
        df = df[mask]

    if len(df) < 20:
        return {"speed_profile": None, "bearing_profile": None, "n_obs": len(df)}

    speed = df[speed_col].values.astype(np.float64)
    bearing = df[bearing_col].values.astype(np.float64)

    return {
        "speed_profile": _speed_profile(speed, n_eval),
        "bearing_profile": _bearing_profile(bearing, n_eval),
        "n_obs": len(df),
    }


def _speed_profile(speed: np.ndarray, n_eval: int) -> dict[str, Any]:
    speed = np.maximum(speed, 0)
    bw = estimate_bandwidth(speed)["bandwidth"]
    kernel = GaussianKernel(bandwidth=bw)
    kde = ProductKDE(kernels={"speed": kernel}, data={"speed": speed})
    modes = kde.mode_detect(
        "speed", n_eval=n_eval, eval_range=(0, float(np.percentile(speed, 99.5)))
    )
    x = np.linspace(0, float(np.percentile(speed, 99.5)), n_eval)
    y = np.array([kde.evaluate({"speed": v}) for v in x])

    return {
        "kde_x": x.tolist(),
        "kde_y": y.tolist(),
        "modes": modes,
        "n_modes": len(modes),
        "median": float(np.median(speed)),
        "mean": float(np.mean(speed)),
        "std": float(np.std(speed)),
    }


def _bearing_profile(bearing_deg: np.ndarray, n_eval: int) -> dict[str, Any]:
    circ = analyze_circular(bearing_deg)
    kernel = VonMisesKernel(kappa=circ["kappa"])
    kde = ProductKDE(kernels={"bearing": kernel}, data={"bearing": bearing_deg})
    modes = kde.mode_detect("bearing", n_eval=n_eval, eval_range=(0, 360), period=360.0)
    x = np.linspace(0, 360, n_eval)
    y = np.array([kde.evaluate({"bearing": v}) for v in x])

    return {
        "kde_x": x.tolist(),
        "kde_y": y.tolist(),
        "modes": modes,
        "n_modes": len(modes),
        "circular_mean": circ["circular_mean"],
        "R1": circ["R1"],
        "kappa": circ["kappa"],
    }
