"""Transition table: spatial index + state-conditioned weighted lookup.

The TransitionTable stores historical state→next-position pairs and provides
efficient neighbor retrieval with product-kernel weighting over spatial proximity,
bearing (von Mises), speed (Gaussian), and temporal context (cyclic Gaussian).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np

from fangorn.roots.geospatial.science.kde.kernels import (
    CyclicGaussianKernel,
    GaussianKernel,
    SpatialKernel,
    VonMisesKernel,
)


@dataclass(frozen=True)
class KernelConfig:
    """Which conditioning kernels a lookup applies, and how wide each is.

    State on the table rather than an argument to every lookup, so the spatial-only ablation is
    a configuration of one implementation rather than a second code path. ``None`` disables a
    term; :meth:`spatial_only` disables all four.

    Defaults are the values the paper reports, chosen from data characteristics rather than
    tuned: bearing concentration 16 (effective within about +/-20 degrees), 1 knot on speed,
    6 hours on time of day, 2 days on day of week.
    """

    bearing_kappa: float | None = 16.0
    speed_sigma: float | None = 1.0
    hour_sigma: float | None = 6.0
    dow_sigma: float | None = 2.0

    @classmethod
    def spatial_only(cls) -> KernelConfig:
        """Every conditioning term off — spatial proximity alone.

        The ablation: it isolates what bearing, speed and temporal conditioning
        contribute by removing them.
        """
        return cls(
            bearing_kappa=None, speed_sigma=None, hour_sigma=None, dow_sigma=None
        )

    @property
    def active_terms(self) -> tuple[str, ...]:
        """Names of the enabled conditioning terms, for recording in results."""
        return tuple(
            name
            for name, value in (
                ("bearing", self.bearing_kappa),
                ("speed", self.speed_sigma),
                ("hour", self.hour_sigma),
                ("dow", self.dow_sigma),
            )
            if value is not None
        )


@dataclass
class TransitionTable:
    """Indexed table of state→next-position transitions.

    Attributes:
        spatial_index: Fitted SpatialKernel for BallTree neighbor lookup.
        curr_lat, curr_lon: Current positions of each transition.
        curr_sog: Current speed over ground (knots).
        curr_cog: Current course over ground (degrees).
        curr_cog_rad: Pre-computed radians of curr_cog (avoids repeated deg2rad).
        curr_hour: Hour of day (0-24, fractional).
        curr_dow: Day of week (0=Monday, 6=Sunday).
        next_lat, next_lon: Next positions (1 step_offset later).
        sampling_interval_min: Resample interval used to build this table.
        step_offset: Number of resampled observations between transition pairs.
        kernels: Which conditioning kernels the lookup applies. Part of the fitted model,
            so inference does not have to thread bandwidths through every call.
    """

    spatial_index: SpatialKernel
    curr_lat: np.ndarray
    curr_lon: np.ndarray
    curr_sog: np.ndarray
    curr_cog: np.ndarray
    curr_cog_rad: np.ndarray
    curr_hour: np.ndarray
    curr_dow: np.ndarray
    next_lat: np.ndarray
    next_lon: np.ndarray
    sampling_interval_min: float = 10.0
    step_offset: int = 6
    kernels: KernelConfig = field(default_factory=KernelConfig)

    @classmethod
    def build(
        cls,
        transitions: dict[str, np.ndarray],
        bandwidth_km: float = 5.0,
        step_offset: int = 6,
        kernels: KernelConfig | None = None,
    ) -> TransitionTable:
        """Build a TransitionTable from extracted transitions.

        Args:
            transitions: Dict from data.extract_transitions().
            bandwidth_km: Spatial kernel bandwidth.
            step_offset: Observation stride used when extracting transitions.
            kernels: Conditioning kernels to apply at lookup. Defaults to the reported
                configuration; pass ``KernelConfig.spatial_only()`` for that ablation.
        """
        sk = SpatialKernel(bandwidth_km=bandwidth_km, adaptive=True)
        sk.fit(transitions["curr_lat"], transitions["curr_lon"])
        sampling_interval_min = float(transitions.get("_sampling_interval_min", 10.0))
        return cls(
            spatial_index=sk,
            curr_lat=transitions["curr_lat"],
            curr_lon=transitions["curr_lon"],
            curr_sog=transitions["curr_sog"],
            curr_cog=transitions["curr_cog"],
            curr_cog_rad=np.deg2rad(transitions["curr_cog"]),
            curr_hour=transitions["curr_hour"],
            curr_dow=transitions["curr_dow"],
            next_lat=transitions["next_lat"],
            next_lon=transitions["next_lon"],
            sampling_interval_min=sampling_interval_min,
            step_offset=step_offset,
            kernels=kernels or KernelConfig(),
        )

    def with_kernels(self, kernels: KernelConfig) -> TransitionTable:
        """A view of this table with different conditioning kernels.

        Shares the fitted BallTree and the transition arrays, so an ablation costs nothing
        to set up. That also makes the comparison exact: the ablation and the model differ
        in the kernel configuration and in nothing else.
        """
        return replace(self, kernels=kernels)

    def lookup(
        self,
        lat: float,
        lon: float,
        speed: float,
        bearing: float,
        hour: float | None = None,
        dow: float | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Weighted neighbor lookup: find transitions from similar states.

        Computes product-kernel weights:
            w_i = K_spatial * K_bearing * K_speed [* K_hour * K_dow]

        Returns:
            (weights, obs_idx) — normalized weights and indices into the table arrays.
        """
        w_spatial, obs_idx = self.spatial_index.weights((lat, lon), None)
        if len(obs_idx) == 0:
            return np.array([]), np.array([], dtype=int)

        k = self.kernels
        w = w_spatial.copy()
        if k.bearing_kappa is not None:
            w *= VonMisesKernel(kappa=k.bearing_kappa, radians=True).weights(
                np.deg2rad(bearing), self.curr_cog_rad[obs_idx]
            )
        if k.speed_sigma is not None:
            w *= GaussianKernel(bandwidth=k.speed_sigma).weights(
                speed, self.curr_sog[obs_idx]
            )

        if hour is not None and k.hour_sigma is not None:
            w *= CyclicGaussianKernel(bandwidth=k.hour_sigma, period=24.0).weights(
                hour, self.curr_hour[obs_idx]
            )
        if dow is not None and k.dow_sigma is not None:
            w *= CyclicGaussianKernel(bandwidth=k.dow_sigma, period=7.0).weights(
                dow, self.curr_dow[obs_idx]
            )

        total = w.sum()
        if total < 1e-30:
            return np.array([]), np.array([], dtype=int)

        w /= total
        return w, obs_idx

    def batch_lookup(
        self,
        lats: np.ndarray,
        lons: np.ndarray,
        speeds: np.ndarray,
        bearings: np.ndarray,
        hours: np.ndarray | None = None,
        dows: np.ndarray | None = None,
    ) -> list[tuple[np.ndarray, np.ndarray]]:
        """Batched weighted neighbor lookup for multiple query states.

        Issues a single BallTree query_radius call for all points, then
        applies bearing/speed/time kernels in one vectorized pass over
        the concatenated flat neighbor array. Eliminates per-query
        Python loops for kernel computation.

        Args:
            lats: Array of query latitudes (N,).
            lons: Array of query longitudes (N,).
            speeds: Array of query speeds (N,).
            bearings: Array of query bearings (N,).
            hours: Array of hour-of-day values (N,), or None.
            dows: Array of day-of-week values (N,), or None.

        Returns:
            List of (weights, obs_idx) tuples, one per query point.
            Empty arrays for queries with no neighbors or zero total
            weight.
        """
        n = len(lats)
        if n == 0:
            return []

        queries = np.column_stack([
            np.asarray(lats, dtype=np.float64),
            np.asarray(lons, dtype=np.float64),
        ])
        spatial_results = self.spatial_index.batch_weights(queries)

        lengths = np.array([len(r[1]) for r in spatial_results], dtype=np.intp)
        total = lengths.sum()

        if total == 0:
            empty = (np.array([]), np.array([], dtype=int))
            return [empty] * n

        flat_w = np.concatenate([r[0] for r in spatial_results])
        flat_idx = np.concatenate([r[1] for r in spatial_results])

        bearings_arr = np.asarray(bearings, dtype=np.float64)
        speeds_arr = np.asarray(speeds, dtype=np.float64)

        flat_query_bearings = np.repeat(bearings_arr, lengths)
        flat_query_speeds = np.repeat(speeds_arr, lengths)

        # Vectorized von Mises bearing kernel
        k = self.kernels
        if k.bearing_kappa is not None:
            flat_w *= VonMisesKernel(kappa=k.bearing_kappa, radians=True).weights(
                np.deg2rad(flat_query_bearings),
                self.curr_cog_rad[flat_idx],
            )

        # Vectorized Gaussian speed kernel
        if k.speed_sigma is not None:
            flat_w *= GaussianKernel(bandwidth=k.speed_sigma).weights(
                flat_query_speeds, self.curr_sog[flat_idx]
            )

        # Vectorized cyclic Gaussian hour kernel
        if hours is not None and k.hour_sigma is not None:
            hours_arr = np.asarray(hours, dtype=np.float64)
            flat_query_hours = np.repeat(hours_arr, lengths)
            flat_w *= CyclicGaussianKernel(bandwidth=k.hour_sigma, period=24.0).weights(
                flat_query_hours, self.curr_hour[flat_idx]
            )

        # Vectorized cyclic Gaussian dow kernel
        if dows is not None and k.dow_sigma is not None:
            dows_arr = np.asarray(dows, dtype=np.float64)
            flat_query_dows = np.repeat(dows_arr, lengths)
            flat_w *= CyclicGaussianKernel(bandwidth=k.dow_sigma, period=7.0).weights(
                flat_query_dows, self.curr_dow[flat_idx]
            )

        nonempty_mask = lengths > 0
        nonempty_indices = np.where(nonempty_mask)[0]

        offsets = np.zeros(n, dtype=np.intp)
        offsets[1:] = np.cumsum(lengths[:-1])
        nonempty_offsets = offsets[nonempty_mask]

        if len(nonempty_offsets) > 0:
            totals = np.add.reduceat(flat_w, nonempty_offsets)
        else:
            totals = np.array([])

        splits = np.cumsum(lengths[:-1])
        w_per_query = np.split(flat_w, splits)
        idx_per_query = np.split(flat_idx, splits)

        results: list[tuple[np.ndarray, np.ndarray]] = []
        for qi in range(n):
            if lengths[qi] == 0:
                results.append((np.array([]), np.array([], dtype=int)))
                continue
            t = totals[np.searchsorted(nonempty_indices, qi)]
            if t < 1e-30:
                results.append((np.array([]), np.array([], dtype=int)))
                continue
            results.append((w_per_query[qi] / t, idx_per_query[qi]))

        return results

    @property
    def n_transitions(self) -> int:
        return len(self.curr_lat)

    @property
    def step_duration_hours(self) -> float:
        """Real-time duration of one prediction step."""
        return self.sampling_interval_min * self.step_offset / 60.0

    def n_steps_for_horizon(self, prediction_horizon_hours: float) -> int:
        """Derive n_steps from a prediction horizon in hours."""
        return max(1, round(prediction_horizon_hours / self.step_duration_hours))

    def resolve_n_steps(
        self, prediction_horizon_hours: float, n_steps: int | None = None
    ) -> int:
        """Resolve effective step count: explicit n_steps wins, else derive from horizon."""
        return (
            n_steps
            if n_steps is not None
            else self.n_steps_for_horizon(prediction_horizon_hours)
        )
