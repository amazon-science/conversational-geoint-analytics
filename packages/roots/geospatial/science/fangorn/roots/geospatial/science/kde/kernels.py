"""Kernel classes for ProductKDE.

Every kernel implements: weights(query, observations, obs_idx=None) -> np.ndarray
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

import numpy as np
import pandas as pd
from scipy.special import i0
from sklearn.neighbors import BallTree

from fangorn.roots.geospatial.science.schema import parse_timestamps
from fangorn.roots.geospatial.science.spatial.geo import EARTH_RADIUS_KM


def _vonmises_weight(
    delta: np.ndarray, kappa: float | np.ndarray, normalized: bool = False
) -> np.ndarray:
    """Von Mises kernel: exp(κ·cos(Δ)).

    Core primitive shared by VonMisesKernel (angular) and CyclicKernel
    (temporal periodic). Callers compute the angle delta themselves.

    Args:
        delta: Angle differences in radians.
        kappa: Concentration parameter (scalar or per-observation array).
        normalized: If True, divide by 2π·I₀(κ) for proper PDF values.

    Returns:
        Kernel weights proportional to the von Mises distribution.
    """
    w = np.exp(kappa * np.cos(delta))
    if normalized:
        w /= 2 * np.pi * i0(kappa)
    return w


class Kernel(ABC):
    """Base class for all kernels."""

    @abstractmethod
    def weights(
        self, query: Any, observations: np.ndarray, obs_idx: np.ndarray | None = None
    ) -> np.ndarray: ...


class SpatialKernel(Kernel):
    """Spatial kernel on haversine distance with BallTree and adaptive bandwidth.

    Args:
        bandwidth_km: Reference bandwidth.
        adaptive: Use Abramson's square-root law for per-observation bandwidths.
        clamp_factor: Adaptive bandwidths clamped to [h0/factor, h0*factor].
        kernel: "quartic" (default), "epanechnikov", or "triweight".
    """

    def __init__(
        self,
        bandwidth_km: float = 80.0,
        adaptive: bool = True,
        clamp_factor: float = 4.0,
        kernel: str = "quartic",
    ):
        self.bandwidth_km = bandwidth_km
        self.adaptive = adaptive
        self.clamp_factor = clamp_factor
        self.kernel = kernel
        self._tree: BallTree | None = None
        self._bw: np.ndarray | None = None
        self._max_bw: float = bandwidth_km

    def fit(self, lats: np.ndarray, lons: np.ndarray) -> SpatialKernel:
        """Build BallTree and compute adaptive bandwidths."""
        self._lats = np.asarray(lats, dtype=np.float64)
        self._lons = np.asarray(lons, dtype=np.float64)
        coords_rad = np.deg2rad(np.column_stack([self._lats, self._lons]))
        self._tree = BallTree(coords_rad, metric="haversine")
        n = len(self._lats)

        if self.adaptive and n > 1:
            pilot_r = self.bandwidth_km / EARTH_RADIUS_KM
            counts = self._tree.query_radius(
                coords_rad, r=pilot_r, count_only=True
            ).astype(float)
            counts = np.maximum(counts, 1.0)
            log_geo = np.mean(np.log(counts))
            self._bw = self.bandwidth_km * np.exp(0.5 * (log_geo - np.log(counts)))
            self._bw = np.clip(
                self._bw,
                self.bandwidth_km / self.clamp_factor,
                self.bandwidth_km * self.clamp_factor,
            )
            self._max_bw = float(self._bw.max())
        else:
            self._bw = np.full(n, self.bandwidth_km)
            self._max_bw = self.bandwidth_km

        return self

    def weights(
        self,
        query: tuple[float, float],
        observations: np.ndarray | None = None,
        obs_idx: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Compute spatial weights. Returns (weights, obs_idx) for pruning."""
        lat, lon = query
        q_rad = np.deg2rad([[lat, lon]])
        radius_rad = self._max_bw / EARTH_RADIUS_KM

        idx, dist_rad = self._tree.query_radius(
            q_rad, r=radius_rad, return_distance=True
        )
        idx, dist_rad = idx[0], dist_rad[0]

        if len(idx) == 0:
            return np.array([]), np.array([], dtype=int)

        dist_km = dist_rad * EARTH_RADIUS_KM
        bw = self._bw[idx]
        u = dist_km / bw
        if self.kernel == "epanechnikov":
            w = np.where(u <= 1, (1 - u**2), 0.0) / (bw * bw)
        elif self.kernel == "triweight":
            w = np.where(u <= 1, (1 - u**2) ** 3, 0.0) / (bw * bw)
        else:  # quartic (biweight)
            w = np.where(u <= 1, (1 - u**2) ** 2, 0.0) / (bw * bw)

        nonzero = w > 0
        return w[nonzero], idx[nonzero]

    def batch_weights(
        self,
        queries: np.ndarray,
    ) -> list[tuple[np.ndarray, np.ndarray]]:
        """Batch spatial weight computation for multiple query points.

        Calls BallTree.query_radius once with all points, then applies
        the kernel function in a single vectorized pass over all
        neighbors (concatenated flat). Avoids per-query Python loops.

        Args:
            queries: Array of shape (N, 2) with (lat, lon) rows in
                degrees.

        Returns:
            List of (weights, obs_idx) tuples, one per query point.
            Identical results to calling weights() N times.
        """
        n = len(queries)
        if n == 0:
            return []

        q_rad = np.deg2rad(queries)
        radius_rad = self._max_bw / EARTH_RADIUS_KM

        all_idx, all_dist = self._tree.query_radius(
            q_rad, r=radius_rad, return_distance=True
        )

        # Compute lengths and concatenate ragged arrays into flat vectors
        lengths = np.array([len(a) for a in all_idx], dtype=np.intp)
        total = lengths.sum()

        if total == 0:
            empty_w = np.array([])
            empty_idx = np.array([], dtype=int)
            return [(empty_w, empty_idx)] * n

        flat_idx = np.concatenate(all_idx)
        flat_dist_rad = np.concatenate(all_dist)

        # Vectorized kernel computation over ALL neighbors at once
        flat_dist_km = flat_dist_rad * EARTH_RADIUS_KM
        flat_bw = self._bw[flat_idx]
        u = flat_dist_km / flat_bw

        if self.kernel == "epanechnikov":
            flat_w = np.where(u <= 1, (1 - u**2), 0.0) / (flat_bw * flat_bw)
        elif self.kernel == "triweight":
            flat_w = np.where(u <= 1, (1 - u**2) ** 3, 0.0) / (flat_bw * flat_bw)
        else:  # quartic (biweight)
            flat_w = np.where(u <= 1, (1 - u**2) ** 2, 0.0) / (flat_bw * flat_bw)

        # Split back by query and filter nonzero
        splits = np.cumsum(lengths[:-1])
        w_per_query = np.split(flat_w, splits)
        idx_per_query = np.split(flat_idx, splits)

        results: list[tuple[np.ndarray, np.ndarray]] = []
        for i in range(n):
            w_i = w_per_query[i]
            if len(w_i) == 0:
                results.append((np.array([]), np.array([], dtype=int)))
                continue
            nonzero = w_i > 0
            results.append((w_i[nonzero], idx_per_query[i][nonzero]))

        return results


class CyclicKernel(Kernel):
    """Multi-period dampened cosine kernel with per-observation periods.

    Supports three composition modes:
    - "additive": K_t = max(Σ wⱼ·cos(2π·Δt/Tⱼ) / β + 1, 0)
    - "multiplicative": K_t = Π max(1 + wⱼ·cos(2π·Δt/Tⱼ) / β, 0)
    - "vonmises": K_t = Π exp(κⱼ·cos(2π·Δt/Tⱼ)) / I₀(κⱼ)
      where κⱼ = wⱼ / dampening. Unnormalized Von Mises — always positive,
      dimensionless, no clipping. Division by I₀(κⱼ) keeps mean ≈ 1.

    Multiplicative is preferred when periods are independent (e.g., daily × weekly × tidal).
    Additive is appropriate when periods are harmonics of a single fundamental.
    VonMises is a smooth alternative to multiplicative — no hard zeros, always positive.

    Args:
        periods: DataFrame(period_hours, power_fraction) — global periods.
        dampening: β parameter controlling modulation strength (or κ scaling for vonmises).
        composition: "multiplicative" (default), "additive", or "vonmises".
        cell_periods: Dict of group_key -> DataFrame for per-observation periods.
        obs_groups: Array mapping each observation to a group_key.
        adaptive_dampening: If provided, per-observation dampening values (array of length n_obs).
            Overrides the scalar dampening for each observation. Analogous to adaptive bandwidth.
    """

    def __init__(
        self,
        periods: pd.DataFrame | None = None,
        dampening: float = 0.5,
        composition: str = "multiplicative",
        cell_periods: dict[str, pd.DataFrame] | None = None,
        obs_groups: np.ndarray | None = None,
        adaptive_dampening: np.ndarray | None = None,
    ):
        self.dampening = dampening
        self.composition = composition
        self._adaptive_dampening = (
            np.asarray(adaptive_dampening, dtype=float)
            if adaptive_dampening is not None
            else None
        )
        self._period_groups: list[tuple[np.ndarray, np.ndarray]] = []
        self._group_map: dict = {}

        if cell_periods is not None and obs_groups is not None:
            for key, pdf in cell_periods.items():
                if len(pdf) > 0:
                    ph = pdf["period_hours"].values
                    w = pdf["power_fraction"].values
                    self._group_map[key] = len(self._period_groups)
                    self._period_groups.append((ph, w / w.sum()))
            self._no_period = len(self._period_groups)
            self._period_groups.append((np.array([]), np.array([])))
            self._obs_group = np.array(
                [self._group_map.get(g, self._no_period) for g in obs_groups],
                dtype=np.int32,
            )
        elif periods is not None and len(periods) > 0:
            ph = periods["period_hours"].values
            w = periods["power_fraction"].values
            self._period_groups = [(ph, w / w.sum())]
            self._obs_group = None
        else:
            self._period_groups = [(np.array([]), np.array([]))]
            self._obs_group = None

    def weights(
        self, query: float, observations: np.ndarray, obs_idx: np.ndarray | None = None
    ) -> np.ndarray:
        """Compute cyclic temporal weights."""
        q_hours = _to_hours(query)
        obs_hours = _to_hours_vec(observations)

        if obs_idx is not None:
            obs_hours = obs_hours[obs_idx]

        dt = np.abs(q_hours - obs_hours)

        # Resolve per-observation dampening
        if self._adaptive_dampening is not None:
            damp = (
                self._adaptive_dampening[obs_idx]
                if obs_idx is not None
                else self._adaptive_dampening
            )
        else:
            damp = self.dampening

        if self._obs_group is None:
            ph, w = self._period_groups[0]
            if len(ph) == 0:
                return np.ones(len(dt))
            return self._compute_modulation(dt, ph, w, damp)

        groups = self._obs_group[obs_idx] if obs_idx is not None else self._obs_group
        result = np.ones(len(dt))
        for g in np.unique(groups):
            ph, w = self._period_groups[g]
            if len(ph) == 0:
                continue
            mask = groups == g
            damp_g = damp[mask] if isinstance(damp, np.ndarray) else damp
            result[mask] = self._compute_modulation(dt[mask], ph, w, damp_g)
        return result

    def _compute_modulation(
        self,
        dt: np.ndarray,
        periods: np.ndarray,
        weights: np.ndarray,
        dampening: float | np.ndarray | None = None,
    ) -> np.ndarray:
        """Compute modulation using configured composition mode.

        Args:
            dampening: scalar or per-observation array. If None, uses self.dampening.
        """
        if dampening is None:
            dampening = self.dampening

        if self.composition == "multiplicative":
            result = np.ones(len(dt))
            for j in range(len(periods)):
                cosine = np.cos(2 * np.pi * dt / periods[j])
                result *= np.maximum(1.0 + weights[j] * cosine / dampening, 0.0)
            return result
        elif self.composition == "vonmises":
            result = np.ones(len(dt))
            for j in range(len(periods)):
                kappa_j = weights[j] / dampening
                cosine = 2 * np.pi * dt / periods[j]
                result *= _vonmises_weight(cosine, kappa_j) / i0(kappa_j)
            return result
        else:  # additive
            cosines = np.cos(2 * np.pi * dt[:, None] / periods[None, :])
            # One expression for scalar and per-observation dampening alike:
            # NumPy broadcasts both. An isinstance(dampening, np.ndarray) branch
            # here returned this same expression byte-for-byte.
            return np.maximum((cosines @ weights) / dampening + 1, 0)


class DecayKernel(Kernel):
    """Exponential recency kernel.

    K_t(Δt) = exp(-Δt / τ) where τ = halflife / ln(2).
    """

    def __init__(self, halflife_hours: float = 168.0):
        self.halflife_hours = halflife_hours
        self._tau = halflife_hours / np.log(2)

    def weights(
        self, query: float, observations: np.ndarray, obs_idx: np.ndarray | None = None
    ) -> np.ndarray:
        q_hours = _to_hours(query)
        obs_hours = _to_hours_vec(observations)
        if obs_idx is not None:
            obs_hours = obs_hours[obs_idx]
        dt = np.abs(q_hours - obs_hours)
        return np.exp(-dt / self._tau)


class GaussianKernel(Kernel):
    """Standard Gaussian kernel for scalar dimensions.

    Args:
        bandwidth: Kernel bandwidth (sigma).
        log: If True, apply log transform to query and observations before
            computing distances.
        normalized: If True, divide by bandwidth·√(2π) for proper PDF values.
            Default False — the constant factor cancels in product kernels.
    """

    def __init__(
        self, bandwidth: float = 1.0, log: bool = False, normalized: bool = False
    ):
        self.bandwidth = bandwidth
        self.log = log
        self.normalized = normalized

    def weights(
        self,
        query: float | np.ndarray,
        observations: np.ndarray,
        obs_idx: np.ndarray | None = None,
    ) -> np.ndarray:
        obs = np.asarray(observations, dtype=float)
        if obs_idx is not None:
            obs = obs[obs_idx]

        q = float(query) if np.ndim(query) == 0 else np.asarray(query, dtype=float)
        if self.log:
            obs = np.log(np.maximum(obs, 1e-10))
            q = np.log(np.maximum(q, 1e-10))

        u = (q - obs) / self.bandwidth
        w = np.exp(-0.5 * u**2)
        if self.normalized:
            w /= self.bandwidth * np.sqrt(2 * np.pi)
        return w


class VonMisesKernel(Kernel):
    """Circular kernel for angular data (bearing/course).

    Computes exp(κ·cos(Δθ)) which is proportional to the von Mises PDF.
    By default unnormalized — sufficient when kernel weights are combined
    in a product and normalized downstream.

    Args:
        kappa: Concentration parameter (higher = more concentrated).
        radians: If True, query and observations are already in radians.
            Default False (degrees, converted internally).
        normalized: If True, divide by 2π·I₀(κ) for proper PDF values.
            Default False — the constant factor cancels in product kernels.
    """

    def __init__(
        self, kappa: float = 2.0, radians: bool = False, normalized: bool = False
    ):
        self.kappa = kappa
        self.radians = radians
        self.normalized = normalized

    def weights(
        self,
        query: float | np.ndarray,
        observations: np.ndarray,
        obs_idx: np.ndarray | None = None,
    ) -> np.ndarray:
        obs = np.asarray(observations, dtype=float)
        if obs_idx is not None:
            obs = obs[obs_idx]

        q = float(query) if np.ndim(query) == 0 else np.asarray(query, dtype=float)

        if not self.radians:
            obs = np.deg2rad(obs)
            q = np.deg2rad(q)

        return _vonmises_weight(q - obs, self.kappa, normalized=self.normalized)


class CyclicGaussianKernel(Kernel):
    """Gaussian kernel on circular (wrapped) distance.

    For dimensions that wrap around a period (hour-of-day, day-of-week),
    computes the shortest distance respecting wraparound before applying
    a Gaussian kernel.

    Args:
        bandwidth: Gaussian bandwidth (sigma).
        period: The wraparound period (e.g., 24.0 for hours, 7.0 for days).
    """

    def __init__(self, bandwidth: float, period: float):
        self.bandwidth = bandwidth
        self.period = period

    def weights(
        self,
        query: float | np.ndarray,
        observations: np.ndarray,
        obs_idx: np.ndarray | None = None,
    ) -> np.ndarray:
        obs = np.asarray(observations, dtype=float)
        if obs_idx is not None:
            obs = obs[obs_idx]

        q = float(query) if np.ndim(query) == 0 else np.asarray(query, dtype=float)

        diff = np.abs(q - obs)
        diff = np.minimum(diff, self.period - diff)
        return np.exp(-0.5 * (diff / self.bandwidth) ** 2)


class CompositeCyclicDecayKernel(Kernel):
    """Multiplies cyclic and decay weights for combined phase + recency."""

    def __init__(self, cyclic: CyclicKernel, decay: DecayKernel):
        self.cyclic = cyclic
        self.decay = decay

    def weights(
        self, query: float, observations: np.ndarray, obs_idx: np.ndarray | None = None
    ) -> np.ndarray:
        return self.cyclic.weights(query, observations, obs_idx) * self.decay.weights(
            query, observations, obs_idx
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_EPOCH = pd.Timestamp("2000-01-01")


def _to_hours(t) -> float:
    if isinstance(t, (int, float, np.integer, np.floating)):
        return float(t)
    return (pd.Timestamp(t) - _EPOCH).total_seconds() / 3600


def _to_hours_vec(arr) -> np.ndarray:
    if isinstance(arr, np.ndarray) and arr.dtype.kind == "f":
        return arr
    # DatetimeIndex, not Series: the subtraction below yields a TimedeltaIndex,
    # which carries total_seconds(). parse_timestamps rather than a bare
    # pd.to_datetime so mixed fractional-second precision parses.
    ts = pd.DatetimeIndex(parse_timestamps(pd.Series(arr)))
    return (ts - _EPOCH).total_seconds().values / 3600
