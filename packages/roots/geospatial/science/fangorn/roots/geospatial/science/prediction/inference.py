"""Inference modes: diverse sampling and beam search.

Both modes are autoregressive: at each step, the predicted position and bearing
become the query state for the next step. They share the same TransitionTable
and weighted lookup, but differ in how they generate and select branches.

- predict_diverse(): Sequential sampling with spatial repulsion penalty.
- predict_beam(): Beam search pruning by cumulative log-density.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from fangorn.roots.geospatial.science.prediction.transition_table import TransitionTable


@dataclass
class Branch:
    """A single predicted trajectory branch."""

    positions: list[tuple[float, float]]
    log_density: float


def _step_forward_fallback(
    lat: float, lon: float, bearing: float, speed: float, step_hours: float = 1.0
) -> tuple[float, float]:
    """Constant-velocity fallback when no neighbors are found."""
    dist_km = speed * 1.852 * step_hours  # knots → km over step duration
    new_lat = lat + (dist_km / 111.32) * np.cos(np.radians(bearing))
    new_lon = lon + (dist_km / (111.32 * np.cos(np.radians(lat)))) * np.sin(
        np.radians(bearing)
    )
    return new_lat, new_lon


def _smooth_step(
    table: TransitionTable,
    obs_idx: np.ndarray,
    weights: np.ndarray,
    chosen_idx: int,
    branch_lat: float,
    branch_lon: float,
    smoothing_deg: float = 15.0,
) -> tuple[float, float, float, float]:
    """Smooth the chosen sample by averaging nearby-bearing observations."""
    obs_nl = table.next_lat[obs_idx]
    obs_nlon = table.next_lon[obs_idx]

    dl = obs_nl - branch_lat
    dlo = (obs_nlon - branch_lon) * np.cos(np.radians(branch_lat))
    obs_bearings = np.degrees(np.arctan2(dlo, dl)) % 360

    chosen_bearing = (
        np.degrees(
            np.arctan2(
                (table.next_lon[obs_idx[chosen_idx]] - branch_lon)
                * np.cos(np.radians(branch_lat)),
                table.next_lat[obs_idx[chosen_idx]] - branch_lat,
            )
        )
        % 360
    )

    angle_diff = np.abs((obs_bearings - chosen_bearing + 180) % 360 - 180)
    smooth_w = weights * np.exp(-0.5 * (angle_diff / smoothing_deg) ** 2)
    sws = smooth_w.sum()

    if sws > 1e-30:
        new_lat = float(np.average(obs_nl, weights=smooth_w))
        new_lon = float(np.average(obs_nlon, weights=smooth_w))
    else:
        new_lat = float(table.next_lat[obs_idx[chosen_idx]])
        new_lon = float(table.next_lon[obs_idx[chosen_idx]])

    new_bearing = float(
        np.degrees(
            np.arctan2(
                (new_lon - branch_lon) * np.cos(np.radians(branch_lat)),
                new_lat - branch_lat,
            )
        )
        % 360
    )

    return new_lat, new_lon, new_bearing, sws


def predict_diverse(
    table: TransitionTable,
    lat: float,
    lon: float,
    speed: float,
    bearing: float,
    n_steps: int = 3,
    n_branches: int = 16,
    diversity_km: float = 5.0,
    hour: float | None = None,
    dow: float | None = None,
    seed: int = 42,
    step_duration_hours: float = 1.0,
) -> list[Branch]:
    """Diverse sampling: produce N trajectories covering distinct plausible routes.

    At each step, for branches 2+, a spatial repulsion penalty suppresses observations
    whose next-position is near where a previous branch already went.

    Returns:
        List of Branch objects sorted by log_density (highest first).
    """
    rng = np.random.default_rng(seed)
    all_branches: list[Branch] = []

    for branch_i in range(n_branches):
        b_lat, b_lon, b_bearing = lat, lon, bearing
        positions = [(lat, lon)]
        log_d = 0.0

        for step in range(n_steps):
            step_hour = (
                (hour + step * step_duration_hours) % 24 if hour is not None else None
            )
            step_dow = (
                (dow + int(hour + step * step_duration_hours) // 24) % 7
                if dow is not None and hour is not None
                else dow
            )

            weights, obs_idx = table.lookup(
                b_lat, b_lon, speed, b_bearing, hour=step_hour, dow=step_dow
            )

            if len(obs_idx) == 0:
                b_lat, b_lon = _step_forward_fallback(
                    b_lat, b_lon, b_bearing, speed, step_duration_hours
                )
                positions.append((b_lat, b_lon))
                log_d -= 10
                continue

            if diversity_km > 0 and all_branches:
                obs_nl = table.next_lat[obs_idx]
                obs_nlon = table.next_lon[obs_idx]
                for prev in all_branches:
                    if step + 1 < len(prev.positions):
                        pl, po = prev.positions[step + 1]
                        dist = np.sqrt(
                            ((obs_nl - pl) * 111.32) ** 2
                            + ((obs_nlon - po) * 111.32 * np.cos(np.radians(pl))) ** 2
                        )
                        weights *= 1.0 - np.exp(-0.5 * (dist / diversity_km) ** 2)
                ws = weights.sum()
                if ws < 1e-30:
                    weights = np.ones_like(weights) / len(weights)
                else:
                    weights /= ws

            chosen = rng.choice(len(obs_idx), p=weights)
            b_lat, b_lon, b_bearing, sws = _smooth_step(
                table, obs_idx, weights, chosen, b_lat, b_lon
            )
            positions.append((b_lat, b_lon))
            log_d += np.log(sws + 1e-30)

        all_branches.append(Branch(positions=positions, log_density=log_d))

    all_branches.sort(key=lambda b: b.log_density, reverse=True)
    return all_branches


def predict_beam(
    table: TransitionTable,
    lat: float,
    lon: float,
    speed: float,
    bearing: float,
    n_steps: int = 3,
    beam_width: int = 16,
    candidates_per_branch: int = 3,
    hour: float | None = None,
    dow: float | None = None,
    seed: int = 42,
    step_duration_hours: float = 1.0,
) -> list[Branch]:
    """Beam search: find the highest-likelihood complete path.

    At each step, for each active branch, generate multiple candidate next-positions
    and retain the top beam_width by cumulative log-density.

    Returns:
        List of Branch objects sorted by log_density (highest first).
    """
    rng = np.random.default_rng(seed)

    active = [
        {
            "lat": lat,
            "lon": lon,
            "bearing": bearing,
            "speed": speed,
            "positions": [(lat, lon)],
            "log_density": 0.0,
        }
    ]

    for step in range(n_steps):
        step_hour = (
            (hour + step * step_duration_hours) % 24 if hour is not None else None
        )
        step_dow = (
            (dow + int(hour + step * step_duration_hours) // 24) % 7
            if dow is not None and hour is not None
            else dow
        )

        candidates = []
        for branch in active:
            weights, obs_idx = table.lookup(
                branch["lat"],
                branch["lon"],
                branch["speed"],
                branch["bearing"],
                hour=step_hour,
                dow=step_dow,
            )

            if len(obs_idx) == 0:
                nl, no = _step_forward_fallback(
                    branch["lat"],
                    branch["lon"],
                    branch["bearing"],
                    branch["speed"],
                    step_duration_hours,
                )
                candidates.append({
                    **branch,
                    "lat": nl,
                    "lon": no,
                    "positions": branch["positions"] + [(nl, no)],
                    "log_density": branch["log_density"] - 10,
                })
                continue

            for _ in range(candidates_per_branch):
                chosen = rng.choice(len(obs_idx), p=weights)
                nl, no, nb, sws = _smooth_step(
                    table, obs_idx, weights, chosen, branch["lat"], branch["lon"]
                )
                candidates.append({
                    "lat": nl,
                    "lon": no,
                    "bearing": nb,
                    "speed": branch["speed"],
                    "positions": branch["positions"] + [(nl, no)],
                    "log_density": branch["log_density"] + np.log(sws + 1e-30),
                })

        candidates.sort(key=lambda b: b["log_density"], reverse=True)
        active = candidates[:beam_width]

    return [
        Branch(positions=b["positions"], log_density=b["log_density"])
        for b in sorted(active, key=lambda b: b["log_density"], reverse=True)
    ]


def _smooth_step_batch(
    table: TransitionTable,
    obs_idx: np.ndarray,
    weights: np.ndarray,
    chosen_indices: np.ndarray,
    branch_lat: float,
    branch_lon: float,
    smoothing_deg: float = 15.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Batch smooth step for multiple candidates from the same branch.

    Computes observation bearings once, then applies bearing-smoothed
    weighted averaging for each chosen index in a single vectorized pass.

    Args:
        table: Transition table.
        obs_idx: Neighbor observation indices (shared across candidates).
        weights: Normalized lookup weights (shared across candidates).
        chosen_indices: Array of chosen neighbor indices (K,).
        branch_lat: Current branch latitude.
        branch_lon: Current branch longitude.
        smoothing_deg: Bearing smoothing bandwidth in degrees.

    Returns:
        Tuple of (new_lats, new_lons, new_bearings, sws_values), each
        shape (K,). Identical to calling _smooth_step K times.
    """
    obs_nl = table.next_lat[obs_idx]
    obs_nlon = table.next_lon[obs_idx]

    cos_branch = np.cos(np.radians(branch_lat))
    dl = obs_nl - branch_lat
    dlo = (obs_nlon - branch_lon) * cos_branch
    obs_bearings = np.degrees(np.arctan2(dlo, dl)) % 360

    chosen_nl = obs_nl[chosen_indices]
    chosen_nlon = obs_nlon[chosen_indices]
    chosen_bearings = (
        np.degrees(
            np.arctan2(
                (chosen_nlon - branch_lon) * cos_branch,
                chosen_nl - branch_lat,
            )
        )
        % 360
    )

    # Broadcast (N_obs,) obs bearings against (K,) chosen bearings → (K, N_obs).
    angle_diff = np.abs(
        (obs_bearings[np.newaxis, :] - chosen_bearings[:, np.newaxis] + 180) % 360 - 180
    )
    smooth_w = weights[np.newaxis, :] * np.exp(
        -0.5 * (angle_diff / smoothing_deg) ** 2
    )  # (K, N_obs)

    sws_values = smooth_w.sum(axis=1)  # (K,)

    valid = sws_values > 1e-30
    new_lats = np.where(
        valid,
        (smooth_w @ obs_nl) / np.where(valid, sws_values, 1.0),
        table.next_lat[obs_idx[chosen_indices]],
    )
    new_lons = np.where(
        valid,
        (smooth_w @ obs_nlon) / np.where(valid, sws_values, 1.0),
        table.next_lon[obs_idx[chosen_indices]],
    )

    new_bearings = (
        np.degrees(
            np.arctan2(
                (new_lons - branch_lon) * cos_branch,
                new_lats - branch_lat,
            )
        )
        % 360
    )

    return new_lats, new_lons, new_bearings, sws_values


DEFAULT_BEAM_BATCH_CHUNK = 32
"""States per batched lookup.

Batching amortises the BallTree call, but each query can return over a thousand
transitions, so batching every branch of every state at once is slower than looping.
Chunking keeps the amortisation with a small working set. Results are independent of the
chunk size, since each state carries its own generator.
"""


def predict_beam_batch(
    table: TransitionTable,
    lats: np.ndarray,
    lons: np.ndarray,
    speeds: np.ndarray,
    bearings: np.ndarray,
    n_steps: int = 3,
    beam_width: int = 16,
    candidates_per_branch: int = 3,
    hours: np.ndarray | None = None,
    dows: np.ndarray | None = None,
    seed: int = 42,
    step_duration_hours: float = 1.0,
    chunk_size: int = DEFAULT_BEAM_BATCH_CHUNK,
) -> list[list[Branch]]:
    """Batched beam search across multiple initial states.

    Processes the states in chunks, batching the BallTree lookups within each chunk into
    one query_radius call. See ``DEFAULT_BEAM_BATCH_CHUNK`` for why the chunk is not the
    whole set.
    """
    n_states = len(lats)
    if n_states == 0:
        return []
    if chunk_size <= 0 or chunk_size >= n_states:
        return _predict_beam_batch_chunk(
            table,
            lats,
            lons,
            speeds,
            bearings,
            n_steps,
            beam_width,
            candidates_per_branch,
            hours,
            dows,
            seed,
            step_duration_hours,
        )
    out: list[list[Branch]] = []
    for start in range(0, n_states, chunk_size):
        stop = start + chunk_size
        out.extend(
            _predict_beam_batch_chunk(
                table,
                lats[start:stop],
                lons[start:stop],
                speeds[start:stop],
                bearings[start:stop],
                n_steps,
                beam_width,
                candidates_per_branch,
                None if hours is None else np.asarray(hours)[start:stop],
                None if dows is None else np.asarray(dows)[start:stop],
                seed,
                step_duration_hours,
            )
        )
    return out


def _predict_beam_batch_chunk(
    table: TransitionTable,
    lats: np.ndarray,
    lons: np.ndarray,
    speeds: np.ndarray,
    bearings: np.ndarray,
    n_steps: int = 3,
    beam_width: int = 16,
    candidates_per_branch: int = 3,
    hours: np.ndarray | None = None,
    dows: np.ndarray | None = None,
    seed: int = 42,
    step_duration_hours: float = 1.0,
) -> list[list[Branch]]:
    """One chunk of :func:`predict_beam_batch`; one BallTree call per step.

    Each initial state gets its own RNG seeded identically, so the result matches calling
    :func:`predict_beam` once per state. See the wrapper for argument meanings.

    Returns:
        One list of Branch objects per state, sorted by log_density.
    """
    n_states = len(lats)
    if n_states == 0:
        return []

    lats = np.asarray(lats, dtype=np.float64)
    lons = np.asarray(lons, dtype=np.float64)
    speeds = np.asarray(speeds, dtype=np.float64)
    bearings = np.asarray(bearings, dtype=np.float64)

    # Each initial state gets its own RNG to match serial predict_beam
    rngs = [np.random.default_rng(seed) for _ in range(n_states)]

    all_active: list[list[dict]] = []
    for i in range(n_states):
        all_active.append([
            {
                "lat": float(lats[i]),
                "lon": float(lons[i]),
                "bearing": float(bearings[i]),
                "speed": float(speeds[i]),
                "positions": [(float(lats[i]), float(lons[i]))],
                "log_density": 0.0,
            }
        ])

    for step in range(n_steps):
        step_hours_arr: np.ndarray | None = None
        step_dows_arr: np.ndarray | None = None

        if hours is not None:
            step_hours_arr = (
                np.asarray(hours, dtype=np.float64) + step * step_duration_hours
            ) % 24

        if dows is not None and hours is not None:
            step_dows_arr = (
                np.asarray(dows, dtype=np.float64)
                + np.floor(
                    (np.asarray(hours, dtype=np.float64) + step * step_duration_hours)
                    / 24
                ).astype(int)
            ) % 7

        query_lats: list[float] = []
        query_lons: list[float] = []
        query_speeds: list[float] = []
        query_bearings: list[float] = []
        query_hours_list: list[float | None] = []
        query_dows_list: list[float | None] = []
        query_map: list[tuple[int, int]] = []  # (state_idx, branch_idx)

        for state_idx in range(n_states):
            s_hour = (
                float(step_hours_arr[state_idx]) if step_hours_arr is not None else None
            )
            s_dow = (
                float(step_dows_arr[state_idx]) if step_dows_arr is not None else None
            )
            for branch_idx, branch in enumerate(all_active[state_idx]):
                query_lats.append(branch["lat"])
                query_lons.append(branch["lon"])
                query_speeds.append(branch["speed"])
                query_bearings.append(branch["bearing"])
                query_hours_list.append(s_hour)
                query_dows_list.append(s_dow)
                query_map.append((state_idx, branch_idx))

        batch_lats_arr = np.array(query_lats)
        batch_lons_arr = np.array(query_lons)
        batch_speeds_arr = np.array(query_speeds)
        batch_bearings_arr = np.array(query_bearings)

        batch_hours: np.ndarray | None = None
        batch_dows: np.ndarray | None = None
        if step_hours_arr is not None:
            batch_hours = np.array(query_hours_list, dtype=np.float64)
        if step_dows_arr is not None:
            batch_dows = np.array(query_dows_list, dtype=np.float64)

        lookup_results = table.batch_lookup(
            batch_lats_arr,
            batch_lons_arr,
            batch_speeds_arr,
            batch_bearings_arr,
            hours=batch_hours,
            dows=batch_dows,
        )

        all_candidates: list[list[dict]] = [[] for _ in range(n_states)]

        for q_idx, (state_idx, branch_idx) in enumerate(query_map):
            branch = all_active[state_idx][branch_idx]
            weights, obs_idx = lookup_results[q_idx]
            rng = rngs[state_idx]

            if len(obs_idx) == 0:
                nl, no = _step_forward_fallback(
                    branch["lat"],
                    branch["lon"],
                    branch["bearing"],
                    branch["speed"],
                    step_duration_hours,
                )
                all_candidates[state_idx].append({
                    **branch,
                    "lat": nl,
                    "lon": no,
                    "positions": branch["positions"] + [(nl, no)],
                    "log_density": branch["log_density"] - 10,
                })
                continue

            chosen_indices = rng.choice(
                len(obs_idx), size=candidates_per_branch, p=weights
            )
            new_lats, new_lons, new_bearings, sws_arr = _smooth_step_batch(
                table,
                obs_idx,
                weights,
                chosen_indices,
                branch["lat"],
                branch["lon"],
            )
            for c in range(candidates_per_branch):
                all_candidates[state_idx].append({
                    "lat": float(new_lats[c]),
                    "lon": float(new_lons[c]),
                    "bearing": float(new_bearings[c]),
                    "speed": branch["speed"],
                    "positions": branch["positions"]
                    + [(float(new_lats[c]), float(new_lons[c]))],
                    "log_density": branch["log_density"] + np.log(sws_arr[c] + 1e-30),
                })

        for state_idx in range(n_states):
            cands = all_candidates[state_idx]
            cands.sort(key=lambda b: b["log_density"], reverse=True)
            all_active[state_idx] = cands[:beam_width]

    results: list[list[Branch]] = []
    for state_idx in range(n_states):
        branches = [
            Branch(
                positions=b["positions"],
                log_density=b["log_density"],
            )
            for b in sorted(
                all_active[state_idx],
                key=lambda b: b["log_density"],
                reverse=True,
            )
        ]
        results.append(branches)

    return results
