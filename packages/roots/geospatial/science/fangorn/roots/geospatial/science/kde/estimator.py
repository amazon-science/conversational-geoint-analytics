"""ProductKDE — composable density estimator.

f(query) = (1/n) Σᵢ Πⱼ Kⱼ(queryⱼ, dataⱼ[i])

The product KDE evaluates density as a product of independent kernels across
dimensions. Any subset of kernels can be composed — spatial only, spatial+temporal,
spatial+bearing+speed, etc. The SpatialKernel (if present) provides BallTree-based
pruning so non-spatial kernels only need to evaluate nearby observations.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from fangorn.roots.geospatial.science.kde.kernels import Kernel, SpatialKernel
from fangorn.roots.geospatial.science.spatial.geo import EARTH_RADIUS_KM


class ProductKDE:
    """Generic density estimator combining kernels via the product rule.

    Args:
        kernels: Named kernels, e.g. {"space": SpatialKernel(...), "time": CyclicKernel(...)}.
        data: Named observation arrays matching kernel keys.
    """

    def __init__(self, kernels: dict[str, Kernel], data: dict[str, np.ndarray]):
        self.kernels = kernels
        self.data = data

        self._spatial_key = None
        for k, kernel in kernels.items():
            if isinstance(kernel, SpatialKernel):
                self._spatial_key = k
                break

        if data:
            first_key = next(iter(data))
            self.n = len(data[first_key]) if hasattr(data[first_key], "__len__") else 0
        elif self._spatial_key is not None:
            sk = kernels[self._spatial_key]
            self.n = len(sk._lats) if hasattr(sk, "_lats") else 0
        else:
            self.n = 0

    def evaluate(self, query: dict[str, Any]) -> float:
        """Density at a single point."""
        if self.n == 0:
            return 0.0

        obs_idx = None
        product = None

        if self._spatial_key is not None:
            sk = self.kernels[self._spatial_key]
            w, obs_idx = sk.weights(query[self._spatial_key], None)
            if len(obs_idx) == 0:
                return 0.0
            product = w

        for name, kernel in self.kernels.items():
            if name == self._spatial_key:
                continue
            w = kernel.weights(query[name], self.data[name], obs_idx=obs_idx)
            product = w if product is None else product * w

        if product is None:
            return 0.0

        return float(np.sum(product) / self.n)

    def evaluate_particles(
        self,
        lats: np.ndarray,
        lons: np.ndarray,
        speeds: np.ndarray | None = None,
        bearings: np.ndarray | None = None,
        timestamp_hours: float | None = None,
    ) -> np.ndarray:
        """Vectorized density evaluation for particle arrays.

        Batches the BallTree query and applies non-spatial kernels vectorized.
        Much faster than calling evaluate() per particle.
        """
        n_query = len(lats)
        if self.n == 0:
            return np.zeros(n_query)

        densities = np.zeros(n_query)

        if self._spatial_key is not None:
            sk = self.kernels[self._spatial_key]
            q_rad = np.deg2rad(np.column_stack([lats, lons]))
            radius_rad = sk._max_bw / EARTH_RADIUS_KM

            all_idx, all_dist = sk._tree.query_radius(
                q_rad, r=radius_rad, return_distance=True
            )

            for i in range(n_query):
                idx = all_idx[i]
                if len(idx) == 0:
                    continue
                dist_km = all_dist[i] * EARTH_RADIUS_KM
                bw = sk._bw[idx]
                u = dist_km / bw
                w = np.where(u <= 1, (1 - u**2) ** 2, 0.0) / (bw * bw)
                nonzero = w > 0
                if not nonzero.any():
                    continue
                obs_idx = idx[nonzero]
                product = w[nonzero]

                for name, kernel in self.kernels.items():
                    if name == self._spatial_key:
                        continue
                    if name == "speed" and speeds is not None:
                        kw = kernel.weights(speeds[i], self.data[name], obs_idx=obs_idx)
                    elif name == "bearing" and bearings is not None:
                        kw = kernel.weights(
                            bearings[i], self.data[name], obs_idx=obs_idx
                        )
                    elif name == "time" and timestamp_hours is not None:
                        kw = kernel.weights(
                            timestamp_hours, self.data[name], obs_idx=obs_idx
                        )
                    else:
                        continue
                    product = product * kw

                densities[i] = np.sum(product) / self.n
        else:
            # No spatial kernel — fall back to per-query evaluation
            for i in range(n_query):
                query = {}
                if speeds is not None and "speed" in self.kernels:
                    query["speed"] = speeds[i]
                if bearings is not None and "bearing" in self.kernels:
                    query["bearing"] = bearings[i]
                if timestamp_hours is not None and "time" in self.kernels:
                    query["time"] = timestamp_hours
                densities[i] = self.evaluate(query)

        return densities

    def spatial_gradient(
        self,
        lats: np.ndarray,
        lons: np.ndarray,
        speeds: np.ndarray | None = None,
        bearings: np.ndarray | None = None,
        timestamp_hours: float | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Compute bearing-conditioned spatial gradient of log-density.

        Computes ∇_x log ρ(x | speed, bearing) — the gradient of spatial density
        conditioned on the vessel's current kinematics. This points toward where
        vessels *heading in this direction* tend to go, not toward the overall
        density mode.

        Returns:
            Tuple of (grad_lat, grad_lon) arrays, each shape (n,).
            Units are approximately "per km" — magnitude indicates gradient strength.
        """
        n_query = len(lats)
        grad_lat = np.zeros(n_query)
        grad_lon = np.zeros(n_query)

        if self._spatial_key is None or self.n == 0:
            return grad_lat, grad_lon

        sk = self.kernels[self._spatial_key]
        q_rad = np.deg2rad(np.column_stack([lats, lons]))
        radius_rad = sk._max_bw / EARTH_RADIUS_KM

        all_idx, all_dist = sk._tree.query_radius(
            q_rad, r=radius_rad, return_distance=True
        )

        for i in range(n_query):
            idx = all_idx[i]
            if len(idx) == 0:
                continue
            dist_km = all_dist[i] * EARTH_RADIUS_KM
            bw = sk._bw[idx]
            u = dist_km / bw

            # Spatial kernel value
            w = np.where(u <= 1, (1 - u**2) ** 2, 0.0) / (bw * bw)
            nonzero = w > 0
            if not nonzero.any():
                continue

            obs_idx = idx[nonzero]

            # Compute conditioning weights (speed, bearing) — these select
            # which observations are "like me" (same heading/speed)
            cond_weights = np.ones(len(obs_idx))
            for name, kernel in self.kernels.items():
                if name == self._spatial_key:
                    continue
                if name == "speed" and speeds is not None:
                    kw = kernel.weights(speeds[i], self.data[name], obs_idx=obs_idx)
                elif name == "bearing" and bearings is not None:
                    kw = kernel.weights(bearings[i], self.data[name], obs_idx=obs_idx)
                elif name == "time" and timestamp_hours is not None:
                    kw = kernel.weights(
                        timestamp_hours, self.data[name], obs_idx=obs_idx
                    )
                else:
                    continue
                cond_weights *= kw

            # Weighted density (conditional)
            spatial_w = w[nonzero]
            weighted_density = np.sum(spatial_w * cond_weights)
            if weighted_density < 1e-300:
                continue

            # Gradient of spatial kernel: dK/d(dist) = -4u(1-u²)/(h³)
            u_nz = u[nonzero]
            bw_nz = bw[nonzero]
            dist_nz = dist_km[nonzero]
            dk_dd = np.where(u_nz < 1, -4.0 * u_nz * (1 - u_nz**2) / (bw_nz**3), 0.0)

            # Direction vectors (observation - query)
            obs_lats = sk._lats[obs_idx]
            obs_lons = sk._lons[obs_idx]
            dlat_km = (obs_lats - lats[i]) * 111.0
            dlon_km = (obs_lons - lons[i]) * 111.0 * np.cos(np.deg2rad(lats[i]))

            # Normalize to unit direction
            safe_dist = np.maximum(dist_nz, 1e-10)
            dir_lat = dlat_km / safe_dist
            dir_lon = dlon_km / safe_dist

            # Conditional gradient: weight gradient by conditioning weights
            # ∇log ρ(x|cond) = Σ(dK/dd × dir × cond_w) / Σ(K × cond_w)
            grad_lat[i] = np.sum(dk_dd * dir_lat * cond_weights) / weighted_density
            grad_lon[i] = np.sum(dk_dd * dir_lon * cond_weights) / weighted_density

        return grad_lat, grad_lon

    def mode_detect(
        self,
        dimension: str,
        query: dict[str, Any] | None = None,
        n_eval: int = 200,
        eval_range: tuple[float, float] | None = None,
        period: float | None = None,
    ) -> list[dict]:
        """Find modes in one dimension, conditioned on others.

        A mode is a local maximum of the density along ``dimension``. Whether the
        two ends of the evaluation range are candidates depends on what kind of
        quantity the dimension is, so the caller has to say:

        - **Circular** — pass ``period`` (360.0 for a bearing in degrees, 24.0 for
          hour-of-day). The grid then omits its duplicate final point and the ends
          are compared *across the seam*, because for a circular quantity they are
          the same place and not a boundary at all. Without this a mode at due
          north was unreachable: the reported mode count depended on compass
          orientation rather than on structure, so the same unimodal distribution
          gave 1 mode at any heading except north, where it gave 0.
        - **Bounded linear** — leave ``period`` as ``None``. Both ends are
          candidates, compared against their single interior neighbour, because a
          hard floor is a real place for a mode to sit. Without this the
          stationary regime of a mostly-anchored fleet was never reported, since
          ``_speed_profile`` evaluates from zero and zero was the excluded first
          grid point. Note a symmetric kernel on a dimension bounded below carries
          boundary bias — there is no data past the floor to balance the smoothing
          — so a regime *near* the floor is estimated slightly inside it
          (measured: half-normal speeds peak at 1.21, 0.80 and 0.60 for bandwidths
          1.0, 0.5 and 0.3). A mode reported just above the floor rather than on it
          is that, not a scanning artefact.

        ``period`` is required rather than inferred from the kernel. A von Mises
        kernel is circular in degrees or radians depending on how it was built, and
        guessing which would be the same class of mistake as guessing a column
        role — so the caller states it.

        This changes reported numbers for existing callers wherever a mode sat on
        an end of the range: ``ProfileRegion``'s bearing profile now reports
        northbound traffic, and its speed profile and ``AnalyzeDwell`` can now
        report a mode at their floor, so ``n_modes`` may rise by one.

        Note this only finds *local maxima*, so a flat-topped density reports no
        mode on the plateau — strict comparison on both sides. That is unchanged.
        A density with more modes than expected is usually an under-smoothed
        bandwidth rather than a scanning artefact: measured, uniform speeds over a
        2-knot band reported 8 modes at bandwidth 0.05 and 2 at the 0.17 that
        ``estimate_bandwidth`` derives, and those 8 were genuine local maxima with
        prominences up to 0.53 of the peak.

        Args:
            dimension: Which named dimension to profile.
            query: Values for the other dimensions, to condition on. When omitted
                the marginal density of ``dimension`` alone is used.
            n_eval: Number of points to evaluate along the dimension.
            eval_range: ``(lo, hi)`` to evaluate over. Defaults to the 0.5th-99.5th
                percentile of the observations.
            period: The dimension's period if it is circular, in the same units as
                the data. Ignored unless the evaluation range spans exactly one
                period, since wrapping a partial range would join two points that
                are not adjacent.

        Returns:
            List of ``{"value", "density", "ratio_to_peak"}`` dicts, one per mode,
            sorted by descending density. Empty when the density is zero
            everywhere or no observation is finite.
        """
        obs = self.data[dimension]
        kernel = self.kernels[dimension]

        if eval_range is not None:
            lo, hi = eval_range
        else:
            obs_arr = np.asarray(obs, dtype=float)
            finite = obs_arr[np.isfinite(obs_arr)]
            if len(finite) == 0:
                return []
            lo, hi = (
                float(np.percentile(finite, 0.5)),
                float(np.percentile(finite, 99.5)),
            )

        # Wrap only when the range covers one whole period: lo and hi are then the
        # same point, so including both would duplicate it and comparing across
        # them is meaningful. A partial range stays linear.
        circular = period is not None and bool(
            np.isclose(hi - lo, period, rtol=1e-9, atol=0.0)
        )
        eval_points = np.linspace(lo, hi, n_eval, endpoint=not circular)
        densities = np.zeros(len(eval_points))

        for i, val in enumerate(eval_points):
            if query is not None:
                q = {**query, dimension: val}
                densities[i] = self.evaluate(q)
            else:
                w = kernel.weights(val, obs)
                densities[i] = float(np.mean(w))

        peak = densities.max()
        if peak <= 0:
            return []

        if circular:
            previous = np.roll(densities, 1)
            following = np.roll(densities, -1)
        else:
            # -inf outside the range makes each end a candidate, judged against
            # its one interior neighbour.
            previous = np.concatenate([[-np.inf], densities[:-1]])
            following = np.concatenate([densities[1:], [-np.inf]])

        is_mode = (densities > previous) & (densities > following)

        modes = [
            {
                "value": float(eval_points[i]),
                "density": float(densities[i]),
                "ratio_to_peak": float(densities[i] / peak),
            }
            for i in np.flatnonzero(is_mode)
        ]

        modes.sort(key=lambda m: m["density"], reverse=True)
        return modes

    def precompute_grid(self, grid_lats: np.ndarray, grid_lons: np.ndarray) -> list:
        """Cache spatial weights for a lat/lon grid."""
        if self._spatial_key is None:
            return [None] * (len(grid_lats) * len(grid_lons))

        sk = self.kernels[self._spatial_key]
        lon_grid, lat_grid = np.meshgrid(grid_lons, grid_lats)
        flat_lats = lat_grid.ravel()
        flat_lons = lon_grid.ravel()

        grid_data = []
        for lat, lon in zip(flat_lats, flat_lons):
            w, idx = sk.weights((lat, lon), None)
            if len(idx) == 0:
                grid_data.append(None)
            else:
                grid_data.append((w, idx))

        return grid_data

    def evaluate_grid(self, grid_data: list, query: dict[str, Any]) -> np.ndarray:
        """Evaluate density at precomputed grid points for a given query."""
        result = np.zeros(len(grid_data))
        for i, entry in enumerate(grid_data):
            if entry is None:
                continue
            spatial_w, obs_idx = entry
            product = spatial_w.copy()
            for name, kernel in self.kernels.items():
                if name == self._spatial_key:
                    continue
                w = kernel.weights(query[name], self.data[name], obs_idx=obs_idx)
                product *= w
            result[i] = np.sum(product) / self.n
        return result
