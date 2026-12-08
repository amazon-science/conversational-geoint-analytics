"""Signal analysis for kernel density estimation.

Each function returns a dict of continuous diagnostic measures. The
single-dimension analysers (``analyze_periodicity``, ``analyze_spatial``,
``analyze_distribution``, ``analyze_circular``, ``analyze_trend``,
``analyze_temporal_autocorrelation``) also return a ``kernel_params`` sub-dict
that unpacks directly into the matching kernel constructor from
``fangorn.roots.geospatial.science.kde.kernels``. The aggregate/relationship analysers
(``analyze_cell_periodicity``, ``analyze_spatial_autocorrelation``,
``analyze_cross_correlation``, ``analyze_spatiotemporal_interaction``,
``classify_period_relationships``) do **not** return ``kernel_params`` — their
output informs how kernels are composed rather than parameterising one kernel.

Every analyser has a degenerate path for inputs too small to measure, and that
path returns fixed fallback values rather than raising. The per-function
``Returns:`` sections state the fallbacks, because a caller cannot otherwise
distinguish "measured zero" from "not enough data".
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from scipy.signal import detrend as scipy_detrend
from scipy.signal import find_peaks, lombscargle
from scipy.stats import kurtosis, skew
from sklearn.neighbors import BallTree

from fangorn.roots.geospatial.science.spatial.geo import EARTH_RADIUS_KM

# Detrending a series that carries no signal — a constant, or a pure linear ramp
# that the detrend fully removes — leaves floating-point round-off rather than
# exactly zero. Measured over constants and ramps spanning 1e-6 to 1e12 in
# magnitude, lengths 4 to 10_000 and both detrend orders, that residue stays
# below 8 * eps * max|values|.
#
# The threshold is really a cut on relative amplitude: a cycle of amplitude a on
# a series of magnitude b leaves a residual RMS of a/sqrt(2), so 32 ulps
# corresponds to a/b ~= 1e-14 — about 45x above the point where a double cannot
# represent the variation at all. Signals above that are unaffected. Derivation
# and the two known limitations are in docs/cycle_detection.md.
_FLAT_RESIDUAL_ULPS = 32.0

# Lomb-Scargle settings for unevenly sampled series. Each is justified where it is
# used: _LS_OVERSAMPLE in _irregular_frequency_grid, _PHASE_BINS in
# _phase_bins_occupied, _PEAK_SEPARATION in _alias_ambiguity.
_LS_OVERSAMPLE = 5.0
_PHASE_BINS = 6
_MIN_PHASE_BINS = 3
_PEAK_SEPARATION = 0.15

# Bounds on the bandwidth analyze_spatial derives. The lower pair is a degeneracy
# guard, not a preference: 5 * nn_median is zero when every point is a duplicate,
# which makes the kernel degenerate, so fall back to a small fraction of the data
# extent (with an absolute 10 m floor for a zero-extent input). The old 10 km
# floor was a preference, and it always won at harbour scale. The 200 km
# ceiling is retained, and both are unsourced.
_BANDWIDTH_FLOOR_FRACTION = 0.001
_MIN_BANDWIDTH_KM = 0.01
_MAX_BANDWIDTH_KM = 200.0


__all__ = [
    "analyze_cell_periodicity",
    "analyze_circular",
    "analyze_cross_correlation",
    "analyze_distribution",
    "analyze_periodicity",
    "analyze_spatial",
    "analyze_spatial_autocorrelation",
    "analyze_spatiotemporal_interaction",
    "analyze_temporal_autocorrelation",
    "analyze_trend",
    "classify_period_relationships",
    "estimate_bandwidth",
    "regular_grid_coverage",
]


def _is_flat(raw: np.ndarray, detrended: np.ndarray) -> bool:
    """Report whether a detrended series holds nothing but round-off.

    The comparison is relative to the magnitude of the input, because the
    round-off left by detrending scales with it. An exact ``== 0`` test misses
    it entirely and lets pure round-off be rescaled into apparent cycles.

    Args:
        raw: Series as supplied by the caller, before detrending. Must be
            non-empty, which ``analyze_periodicity`` guarantees by returning
            early for fewer than four samples.
        detrended: The same series after the trend has been removed.

    Returns:
        True when the residual is indistinguishable from floating-point noise,
        which covers constant input, all-zero input and a pure linear ramp.
    """
    scale = float(np.max(np.abs(raw)))
    residual_rms = float(np.sqrt(np.mean(detrended**2)))
    return residual_rms <= _FLAT_RESIDUAL_ULPS * np.finfo(float).eps * scale


def _hours_from(times: np.ndarray) -> np.ndarray:
    """Observation times as float hours from the earliest sample.

    ``signal`` may not import ``kde``, where the kernels keep their own converter,
    so the conversion lives here for the two cycle-detection paths.

    Args:
        times: datetime64 values, a pandas Series of them, or numbers already in
            hours.

    Returns:
        Float hours relative to the earliest sample.
    """
    arr = np.asarray(pd.Series(times).values)
    if np.issubdtype(arr.dtype, np.datetime64):
        as_ns = arr.astype("datetime64[ns]").astype("int64")
        return (as_ns - as_ns.min()) / 3.6e12
    arr = arr.astype(float)
    return arr - np.nanmin(arr)


def regular_grid_coverage(
    timestamps: np.ndarray, stride_hours: float
) -> tuple[int, float]:
    """Size the regular time grid a series should occupy, and how much it fills.

    Shared by the count and kinematic cycle-detection paths so they measure gaps
    the same way. What they must *not* share is the fill: an absent count bin is
    an observed zero, while an absent speed bin is simply unobserved, and filling
    it with zero fabricates a stationary entity.

    Args:
        timestamps: Observation times, as datetime64 or float hours. Need not be
            sorted.
        stride_hours: Width of one bin, in hours.

    Returns:
        Tuple of the number of bins the span would hold if fully observed, and
        the fraction of them that are, in (0, 1]. Fewer than two observations, a
        zero span or a non-positive stride give ``(len(timestamps), 1.0)``, since
        there is no gap structure to measure.

    Raises:
        ValueError: If ``stride_hours`` is not positive.
    """
    if stride_hours <= 0:
        raise ValueError(f"stride_hours must be positive, got {stride_hours}.")

    hours = _hours_from(timestamps)
    if hours.size < 2:
        return int(hours.size), 1.0
    span = float(np.nanmax(hours) - np.nanmin(hours))
    if span <= 0:
        return int(hours.size), 1.0
    n_grid = int(round(span / stride_hours)) + 1
    return n_grid, min(1.0, hours.size / n_grid)


def _phase_bins_occupied(
    hours: np.ndarray, period_hours: float, n_bins: int = _PHASE_BINS
) -> int:
    """How many phase bins of one cycle the observations actually fall in.

    The Lomb-Scargle model fits ``a*cos + b*sin + c`` — three free parameters —
    so a period whose samples occupy fewer than three phases is fitted exactly by
    construction, and its power says nothing about the data. Sampling once per
    day makes every candidate that divides a day degenerate this way.

    Args:
        hours: Observation times in hours.
        period_hours: Candidate period.
        n_bins: Phases to divide the cycle into.

    Returns:
        Count of distinct occupied phase bins, at most ``n_bins``.
    """
    phases = (hours % period_hours) / period_hours
    return int(np.unique(np.minimum((phases * n_bins).astype(int), n_bins - 1)).size)


def _lomb_scargle_power(
    hours: np.ndarray, values: np.ndarray, freqs: np.ndarray
) -> np.ndarray:
    """Normalised Lomb-Scargle power, centred so the offset is not fitted twice.

    Args:
        hours: Observation times in hours.
        values: Observed values, aligned with ``hours``.
        freqs: Frequencies in cycles per hour.

    Returns:
        Normalised power per frequency, with non-finite entries left as-is for
        the caller to mask.
    """
    return lombscargle(hours, values - values.mean(), 2 * np.pi * freqs, normalize=True)


def _irregular_frequency_grid(
    hours: np.ndarray, oversample: float = _LS_OVERSAMPLE
) -> np.ndarray:
    """Candidate frequencies for an unevenly sampled series.

    Two choices here decide whether the answer is right, and both were made
    against measurement:

    Resolution is ``1 / (oversample * baseline)`` rather than the FFT's
    ``1 / baseline``. Reusing the FFT's coarse grid looked attractive for
    comparability but is actively harmful: for a 20-day record it contains 12.0h
    exactly and 24.0h not at all, so a true 24h cycle observed by day was
    reported as 12h — the very error this fix exists to remove.

    The ceiling is the Nyquist limit of the *observed* median spacing, not of the
    nominal stride. A series thinned to every other bin has an actual spacing of
    2 strides, and evaluating past its Nyquist let the 8h alias of a 24h cycle
    win.

    Args:
        hours: Observation times in hours, at least two of them.
        oversample: Frequency-grid oversampling factor.

    Returns:
        Increasing frequencies in cycles per hour, empty when the sampling
        supports none.
    """
    ordered = np.sort(hours)
    baseline = float(ordered[-1] - ordered[0])
    spacing = float(np.median(np.diff(ordered)))
    if baseline <= 0 or spacing <= 0:
        return np.empty(0)
    step = 1.0 / (oversample * baseline)
    return np.arange(step, 1.0 / (2.0 * spacing) + step, step)


def _alias_ambiguity(periods: np.ndarray, power: np.ndarray) -> float:
    """How well separated the winning period is from the next distinct candidate.

    Sampling that repeats on a cycle of its own cannot separate a period from its
    aliases: observations confined to a six-hour daily window fit a 24h cycle and
    its 8h alias equally well, and no estimator can choose between them. This
    reports that rather than hiding it.

    Args:
        periods: Candidate periods in hours, aligned with ``power``.
        power: Power per candidate; non-finite entries are ignored.

    Returns:
        Ratio of the runner-up peak's power to the winner's, in [0, 1]. Near 0
        the period is well resolved; near 1 the reported period is one of
        several the sampling cannot distinguish. NaN when there is no runner-up.
    """
    order = np.argsort(power)[::-1]
    finite = [k for k in order if np.isfinite(power[k])]
    if not finite:
        return float("nan")
    best = finite[0]
    for k in finite[1:]:
        if abs(periods[k] - periods[best]) / periods[best] > _PEAK_SEPARATION:
            return float(power[k] / power[best]) if power[best] > 0 else float("nan")
    return float("nan")


def _periodicity_result(
    periods_df: pd.DataFrame,
    estimator: str,
    coverage: float,
    alias_ambiguity: float,
) -> dict[str, Any]:
    """Assemble the ``analyze_periodicity`` return from a scored period frame.

    Args:
        periods_df: Detected periods with ``period_hours``, ``power_fraction`` and
            ``pvalue``, sorted by power descending.
        estimator: Which spectral estimator produced it.
        coverage: Fraction of the regular grid that was observed.
        alias_ambiguity: Separation of the winner from the runner-up.

    Returns:
        The documented ``analyze_periodicity`` shape.
    """
    total_cycle_power = float(periods_df["power_fraction"].sum())
    top = periods_df.iloc[0]
    return {
        "periods": periods_df,
        "n_periods": len(periods_df),
        "total_cycle_power": total_cycle_power,
        "dominant_period": {
            "period_hours": float(top.period_hours),
            "power_fraction": float(top.power_fraction),
        },
        "estimator": estimator,
        "coverage": coverage,
        "alias_ambiguity": alias_ambiguity,
        "kernel_params": {
            "periods": periods_df[["period_hours", "power_fraction"]],
            "dampening": float(np.clip(total_cycle_power * 3, 0.1, 3.0)),
        },
    }


def _periodicity_lomb_scargle(
    values: np.ndarray,
    hours: np.ndarray,
    coverage: float,
    power_threshold: float,
    min_period_hours: float | None,
    max_period_hours: float | None,
    n_permutations: int,
) -> dict[str, Any]:
    """Detect periods in an unevenly sampled series via Lomb-Scargle.

    Used when observation bins are missing, where the FFT path cannot be: it
    treats the surviving samples as consecutive, so the time axis stops
    corresponding to elapsed time and the reported period contracts by the
    coverage factor.

    Args:
        values: Observed values.
        hours: Observation times in hours, aligned with ``values``.
        coverage: Fraction of the regular grid observed, for the result.
        power_threshold: Minimum ``power_fraction`` for a period to be reported.
        min_period_hours: Lower bound on reported periods, in hours.
        max_period_hours: Upper bound on reported periods, in hours.
        n_permutations: Shuffles for the p-value; 0 leaves it NaN.

    Returns:
        The documented ``analyze_periodicity`` shape with ``estimator``
        ``"lomb_scargle"``.
    """
    freqs = _irregular_frequency_grid(hours)
    if freqs.size == 0:
        return _empty_periodicity("lomb_scargle", coverage)

    # Lomb-Scargle normalises by the variance about the mean, so a constant series
    # divides by zero and returns all-NaN power with a scipy warning. The FFT path
    # rejects flat input before transforming; do the same here rather than
    # cleaning up afterwards. Sampling one phase per day is the usual way to
    # arrive here: every observation lands on the same point of the cycle.
    if values.size and np.ptp(values) <= 0:
        return _empty_periodicity("lomb_scargle", coverage)

    periods_hours = 1.0 / freqs
    band = np.ones(periods_hours.size, dtype=bool)
    if min_period_hours is not None:
        band &= periods_hours >= min_period_hours
    if max_period_hours is not None:
        band &= periods_hours <= max_period_hours
    # A period the sampling cannot identify is not a candidate at all: with fewer
    # than three occupied phases the three-parameter fit is exact whatever the
    # data, so its power would outrank every real cycle.
    band &= np.array([
        _phase_bins_occupied(hours, p) >= _MIN_PHASE_BINS for p in periods_hours
    ])
    if not band.any():
        return _empty_periodicity("lomb_scargle", coverage)

    freqs, periods_hours = freqs[band], periods_hours[band]
    power = _lomb_scargle_power(hours, values, freqs)
    power = np.where(np.isfinite(power), power, 0.0)
    total_power = power.sum()
    if total_power <= 0:
        return _empty_periodicity("lomb_scargle", coverage)

    ambiguity = _alias_ambiguity(periods_hours, power)
    power_frac = power / total_power
    sig = power_frac >= power_threshold
    if not sig.any():
        return _empty_periodicity("lomb_scargle", coverage, ambiguity)

    periods_df = pd.DataFrame({
        "period_hours": periods_hours[sig],
        "power_fraction": power_frac[sig],
    })

    if n_permutations > 0:
        rng = np.random.default_rng(42)
        observed = power[sig]
        exceed = np.zeros(observed.size, dtype=int)
        for _ in range(n_permutations):
            # Shuffle values against fixed times, so significance is judged
            # against this sampling pattern rather than an idealised one.
            perm_power = _lomb_scargle_power(hours, rng.permutation(values), freqs)
            perm_power = np.where(np.isfinite(perm_power), perm_power, 0.0)
            exceed += (perm_power[sig] >= observed).astype(int)
        periods_df["pvalue"] = (exceed + 1) / (n_permutations + 1)
    else:
        periods_df["pvalue"] = np.nan

    periods_df = periods_df.sort_values("power_fraction", ascending=False).reset_index(
        drop=True
    )
    return _periodicity_result(periods_df, "lomb_scargle", coverage, ambiguity)


def analyze_periodicity(
    values: np.ndarray,
    stride_hours: float = 3.0,
    power_threshold: float = 0.01,
    detrend_order: int = 1,
    min_period_hours: float | None = None,
    max_period_hours: float | None = None,
    n_permutations: int = 199,
    sample_times: np.ndarray | None = None,
) -> dict[str, Any]:
    """Detect dominant periods in a time series, by FFT or Lomb-Scargle.

    With no ``sample_times`` the series is taken to be regularly sampled: it is
    detrended, transformed with ``rfft``, and the DC bin dropped. Power is then
    normalised over the frequencies that survive the
    ``min_period_hours``/``max_period_hours`` band, so ``power_fraction`` is a
    share of in-band, non-DC power — not of the raw signal variance.

    Given ``sample_times``, gaps are detected and, when present, the periodogram
    is computed by Lomb-Scargle over the real observation times instead. Passing
    a gapped series without its times reports a period contracted by the coverage
    factor: a 24h cycle observed only between 06:00 and 18:00 was reported as 12h
    with p=0.005, because four surviving bins per day were treated as
    consecutive. Supply ``sample_times`` whenever coverage may be
    incomplete; a fully observed series takes the FFT path either way, so the
    result does not change for data that never had gaps.

    When the permutation test is enabled, each detected period carries a p-value
    derived from the fraction of random shuffles that produced equal or greater
    power at that frequency; see ``periods`` below for the exact estimator and
    for the cases where the column is NaN or absent.

    Args:
        values: Series values, one sample per ``stride_hours`` unless
            ``sample_times`` says otherwise.
        stride_hours: Spacing between consecutive samples, in hours. Sets the
            unit of every reported period and the width of one coverage bin.
        power_threshold: Minimum ``power_fraction`` for a frequency to be
            reported.
        detrend_order: 1 for a linear detrend; higher fits and removes a
            polynomial of that order. Applies to the FFT path; the Lomb-Scargle
            model fits its own offset.
        min_period_hours: Lower bound on reported periods, in hours.
        max_period_hours: Upper bound on reported periods, in hours.
        n_permutations: Shuffles used for the p-value. 0 disables the test and
            leaves ``pvalue`` as NaN.
        sample_times: Observation times aligned with ``values``, as datetime64 or
            float hours. Omit for a series known to be regularly sampled.

    Returns:
        Dict with:
            periods: DataFrame of the frequencies clearing ``power_threshold``,
                sorted by ``power_fraction`` descending with a reset index.
                Columns ``period_hours`` (hours), ``power_fraction`` (fraction of
                in-band non-DC power, 0-1) and ``pvalue``. The p-value is the
                add-one estimator ``(exceedances + 1) / (n_permutations + 1)``,
                so it is bounded away from 0, and it is NaN when
                ``n_permutations <= 0``. The column set is the same on every
                path, so ``periods["pvalue"]`` is safe to read even when no
                period was detected — it used to be absent on exactly one of the
                no-periods paths.
            n_periods: Row count of ``periods``.
            total_cycle_power: Sum of ``power_fraction`` over the detected
                periods — the share of in-band power explained by them, 0-1.
            dominant_period: ``{"period_hours": float, "power_fraction": float}``
                for the highest-power row, or None when none was detected.
            estimator: ``"fft"`` or ``"lomb_scargle"``, naming what produced the
                figures. Read it before comparing runs: the two are not
                interchangeable, and which one ran depends on the coverage of the
                input rather than on any argument.
            coverage: Fraction of the regular grid that was observed, in (0, 1].
                1.0 whenever ``sample_times`` was not supplied, since without
                times no gap can be seen — not a claim that none exist.
            alias_ambiguity: On the Lomb-Scargle path, the runner-up peak's power
                over the winner's. Near 0 the period is well resolved; near 1 the
                sampling cannot separate the reported period from an alias and
                the figure should be read as one of several candidates. NaN on
                the FFT path and whenever there is no runner-up. Observations
                confined to a six-hour daily window, for instance, fit a 24h
                cycle and its 8h alias equally well, and no estimator can choose
                between them — so this reports the ambiguity rather than hiding
                it.
            kernel_params: Unpacks into ``CyclicKernel(**kernel_params)``.
                ``periods`` is the ``periods`` frame reduced to
                ``period_hours``/``power_fraction``; ``dampening`` is the beta
                modulation strength, ``clip(3 * total_cycle_power, 0.1, 3.0)``,
                so weak cyclicity yields weak modulation.

        Fewer than four samples, a series whose detrended residual is only
        floating-point noise, a period band that excludes every frequency, and —
        on the Lomb-Scargle path — sampling too restricted to identify any period
        all return the same empty result: ``n_periods`` 0,
        ``total_cycle_power`` 0.0, ``dominant_period`` None and ``dampening``
        0.1.

    Raises:
        ValueError: If ``sample_times`` is given and its length does not match
            ``values``, or if ``stride_hours`` is not positive.
    """
    vals = np.asarray(values, dtype=float)
    n = len(vals)

    coverage = 1.0
    hours = None
    if sample_times is not None:
        if len(sample_times) != n:
            raise ValueError(
                f"sample_times must align with values, got {len(sample_times)} "
                f"times for {n} values."
            )
        hours = _hours_from(sample_times)
        _, coverage = regular_grid_coverage(sample_times, stride_hours)
    elif stride_hours <= 0:
        raise ValueError(f"stride_hours must be positive, got {stride_hours}.")

    if n < 4:
        return _empty_periodicity(
            "lomb_scargle" if hours is not None and coverage < 1.0 else "fft", coverage
        )

    if hours is not None and coverage < 1.0:
        return _periodicity_lomb_scargle(
            vals,
            hours,
            coverage,
            power_threshold,
            min_period_hours,
            max_period_hours,
            n_permutations,
        )

    raw = vals
    if detrend_order == 1:
        vals = scipy_detrend(vals, type="linear")
    else:
        x = np.arange(n, dtype=float)
        vals = vals - np.polyval(np.polyfit(x, vals, detrend_order), x)

    if _is_flat(raw, vals):
        return _empty_periodicity("fft", coverage)

    fft_vals = np.fft.rfft(vals)
    power = np.abs(fft_vals) ** 2
    freqs = np.fft.rfftfreq(n, d=stride_hours)

    freqs, power = freqs[1:], power[1:]
    periods_hours = 1.0 / freqs

    mask = np.ones(len(periods_hours), dtype=bool)
    if min_period_hours is not None:
        mask &= periods_hours >= min_period_hours
    if max_period_hours is not None:
        mask &= periods_hours <= max_period_hours
    freqs, power, periods_hours = freqs[mask], power[mask], periods_hours[mask]

    total_power = power.sum()
    # Flat input is already handled above; this now only guards a period band
    # that excludes every frequency, which leaves nothing to normalise against.
    if total_power <= 0:
        return _empty_periodicity("fft", coverage)

    power_frac = power / total_power
    sig = power_frac >= power_threshold

    # Built in frequency-bin order and sorted only after the p-values are
    # attached. Sorting first and assigning positionally gave every period
    # another period's p-value, because low bins are long periods so frequency
    # order is longest-first while the frame is strongest-first: a dominant
    # 12h cycle scored 0.045 while a weak 48h artefact took its 0.005.
    periods_df = pd.DataFrame({
        "period_hours": periods_hours[sig],
        "power_fraction": power_frac[sig],
    })

    # Nothing cleared the threshold: the same outcome as the degenerate paths
    # above, so return the same shape from the same place. Building the frame
    # here and adding ``pvalue`` only when non-empty is what left this path one
    # column short of every other. Every field _empty_periodicity returns
    # is what this path computes for an empty frame anyway — 0.0 power, 0.1
    # dampening, no dominant period.
    if periods_df.empty:
        return _empty_periodicity("fft", coverage)

    if n_permutations > 0:
        rng = np.random.default_rng(42)
        observed_power = power[sig]
        exceed_count = np.zeros(observed_power.size, dtype=int)
        for _ in range(n_permutations):
            perm = rng.permutation(vals)
            perm_power = (np.abs(np.fft.rfft(perm)) ** 2)[1:][mask]
            exceed_count += (perm_power[sig] >= observed_power).astype(int)
        periods_df["pvalue"] = (exceed_count + 1) / (n_permutations + 1)
    else:
        periods_df["pvalue"] = np.nan

    periods_df = periods_df.sort_values("power_fraction", ascending=False).reset_index(
        drop=True
    )
    return _periodicity_result(periods_df, "fft", coverage, float("nan"))


def _empty_periodicity(
    estimator: str = "fft",
    coverage: float = 1.0,
    alias_ambiguity: float = float("nan"),
) -> dict[str, Any]:
    """Fallback result for input that carries no measurable cycle.

    The single no-periods outcome, used by every path that finds none: too few
    samples, flat input, a period band that excludes every frequency, sampling too
    restricted to identify any period, and nothing clearing ``power_threshold``.
    Constructing it in one place is what keeps the ``periods`` column set
    uniform.

    Args:
        estimator: Which estimator was selected before the input was found
            unusable, so a caller can still tell which path it took.
        coverage: Measured coverage of the regular grid.
        alias_ambiguity: Peak separation, when one was computed.

    Returns:
        The ``analyze_periodicity`` shape with an empty ``periods`` frame
        declaring ``period_hours``, ``power_fraction`` and ``pvalue``.
    """
    empty = pd.DataFrame(columns=["period_hours", "power_fraction", "pvalue"])
    return {
        "periods": empty,
        "n_periods": 0,
        "total_cycle_power": 0.0,
        "dominant_period": None,
        "estimator": estimator,
        "coverage": coverage,
        "alias_ambiguity": alias_ambiguity,
        "kernel_params": {
            "periods": empty[["period_hours", "power_fraction"]],
            "dampening": 0.1,
        },
    }


def _extent_km(lats: np.ndarray, lons: np.ndarray) -> float:
    """Diagonal of the lat/lon bounding box, in km.

    The scale a bandwidth or a peak separation has to be read against: 10 km means
    something different across a harbour and across a coastline.
    """
    dlat_km = float(lats.max() - lats.min()) * 111.0
    dlon_km = (
        float(lons.max() - lons.min())
        * 111.0
        * float(np.cos(np.radians(np.mean(lats))))
    )
    return float(np.hypot(dlat_km, dlon_km))


def analyze_spatial(
    lats: np.ndarray,
    lons: np.ndarray,
    max_sample: int = 10_000,
) -> dict[str, Any]:
    """Characterize spatial structure for bandwidth and adaptive flag.

    Args:
        lats: Latitudes in degrees.
        lons: Longitudes in degrees.
        max_sample: Above this many points a deterministic random subsample of
            this size (seed 42) is measured instead of the full input, so every
            returned statistic describes the subsample.

    Returns:
        Dict with:
            nn_median_km: Median great-circle distance from each point to its
                nearest other point, in km (haversine, Earth radius 6371 km).
            bandwidth_km: Suggested spatial kernel bandwidth in km. ``5 *
                nn_median_km``, bounded below by a degeneracy guard — the larger
                of 0.1% of the data extent and 10 metres — and above by 200 km.
            bandwidth_km_derived: ``5 * nn_median_km`` before any bound was
                applied, so a caller can see what the data implied.
            bandwidth_clamped: True when a bound changed the derived value, i.e.
                ``bandwidth_km`` is advice from a constant rather than a
                measurement of this data. Previously a 10 km floor always won at
                harbour scale and said nothing about it.
            extent_km: Diagonal of the data's bounding box, in km. The scale the
                bandwidth and any peak separation should be read against.
            density_cv: Coefficient of variation (std / mean) of the point
                counts in the occupied cells of a 50x50 lat/lon histogram
                spanning the data extent. Dimensionless; empty cells are
                excluded, so this measures contrast between populated areas
                rather than overall sparsity. 0 when no cell is occupied.
            adaptive: True when ``density_cv > 1.5``, i.e. density varies
                enough that a single global bandwidth would over-smooth the
                dense regions. Note ``adaptive`` scales *around* the bandwidth it
                is given — its pilot radius is that bandwidth — so it amplifies a
                suitable choice and cannot recover one that is far too large.
            kernel_params: Unpacks into ``SpatialKernel(**kernel_params)`` —
                ``bandwidth_km`` and ``adaptive`` as above.

        Fewer than two points returns the fallback: ``nn_median_km`` 0,
        ``density_cv`` 0, ``adaptive`` False, ``extent_km`` 0,
        ``bandwidth_km`` and ``bandwidth_km_derived`` 80.0 and
        ``bandwidth_clamped`` False.
    """
    lats, lons = np.asarray(lats, dtype=float), np.asarray(lons, dtype=float)
    n = len(lats)
    if n < 2:
        return {
            "nn_median_km": 0,
            "bandwidth_km": 80.0,
            "bandwidth_km_derived": 80.0,
            "bandwidth_clamped": False,
            "extent_km": 0.0,
            "density_cv": 0,
            "adaptive": False,
            "kernel_params": {"bandwidth_km": 80.0, "adaptive": False},
        }

    if n > max_sample:
        idx = np.random.default_rng(42).choice(n, max_sample, replace=False)
        lats, lons = lats[idx], lons[idx]

    coords_rad = np.deg2rad(np.column_stack([lats, lons]))
    tree = BallTree(coords_rad, metric="haversine")
    dists, _ = tree.query(coords_rad, k=2)
    nn_km = dists[:, 1] * EARTH_RADIUS_KM

    nn_median = float(np.median(nn_km))
    extent_km = _extent_km(lats, lons)
    bandwidth_derived = 5 * nn_median
    # A clamp must not silently replace what the function measured. The previous
    # floor of 10 km always won at harbour scale, where nearest-neighbour spacing
    # is tens of metres: 0.053 km spacing implies 0.26 km and 10.0 was returned,
    # 38x over-smoothing, and a 10 km kernel covers about a third of a 33 km scene
    # so the harbour collapsed into one blob. Nothing in the result said so, while
    # BuildKDE's description tells agents to use this value — so a caller doing
    # exactly the right thing got silently wrong advice.
    #
    # What remains is a guard, not a preference: a bandwidth of zero makes the
    # kernel degenerate, so an all-duplicate input falls back to a small fraction
    # of the data extent. The 200 km ceiling is kept but now reported. Both
    # constants are unsourced.
    floor_km = max(extent_km * _BANDWIDTH_FLOOR_FRACTION, _MIN_BANDWIDTH_KM)
    bandwidth_km = float(np.clip(bandwidth_derived, floor_km, _MAX_BANDWIDTH_KM))
    bandwidth_clamped = not np.isclose(bandwidth_km, bandwidth_derived, rtol=1e-9)

    lat_bins = np.linspace(lats.min(), lats.max(), 51)
    lon_bins = np.linspace(lons.min(), lons.max(), 51)
    hist, _, _ = np.histogram2d(lats, lons, bins=[lat_bins, lon_bins])
    occupied = hist[hist > 0]
    density_cv = float(occupied.std() / occupied.mean()) if occupied.mean() > 0 else 0

    adaptive = density_cv > 1.5

    return {
        "nn_median_km": nn_median,
        "bandwidth_km": bandwidth_km,
        "bandwidth_km_derived": float(bandwidth_derived),
        "bandwidth_clamped": bool(bandwidth_clamped),
        "extent_km": extent_km,
        "density_cv": density_cv,
        "adaptive": adaptive,
        "kernel_params": {"bandwidth_km": bandwidth_km, "adaptive": adaptive},
    }


def analyze_distribution(values: np.ndarray) -> dict[str, Any]:
    """Characterize scalar distribution shape for bandwidth and log-transform.

    Non-finite values are dropped before anything is measured.

    Args:
        values: Scalar samples.

    Returns:
        Dict with:
            skewness: Fisher-Pearson sample skewness of the finite values
                (``scipy.stats.skew``, biased). 0 for a symmetric distribution,
                positive for a right tail.
            kurtosis: Excess kurtosis (``scipy.stats.kurtosis``, Fisher), so 0
                for a normal distribution and positive for heavier tails.
            range_ratio: Maximum over the median, a dimensionless dynamic-range
                measure. The maximum is taken over all finite values but the
                median only over strictly positive ones; when no value is
                positive the divisor falls back to 1.0, which makes this the raw
                maximum, and it is 0 when that median is not positive.
            log_transform: True when ``skewness > 1.5`` or ``range_ratio > 20``,
                i.e. the spread is wide enough that a log scale is preferable.
            bandwidth: Scott's-rule bandwidth from ``estimate_bandwidth``, in
                the units of ``values`` — or in log units when
                ``log_transform`` is True, since it is then fitted to
                ``log(values)``.
            kernel_params: Unpacks into ``GaussianKernel(**kernel_params)``.
                ``bandwidth`` as above and ``log`` mirroring ``log_transform``,
                so the kernel applies the same transform the bandwidth assumes.

        Fewer than five finite values returns the fallback: ``skewness`` 0,
        ``kurtosis`` 0, ``range_ratio`` 0, ``log_transform`` False and
        ``bandwidth`` 1.0.
    """
    vals = np.asarray(values, dtype=float)
    vals = vals[np.isfinite(vals)]
    if len(vals) < 5:
        return {
            "skewness": 0,
            "kurtosis": 0,
            "range_ratio": 0,
            "log_transform": False,
            "bandwidth": 1.0,
            "kernel_params": {"bandwidth": 1.0, "log": False},
        }

    sk = float(skew(vals))
    kurt = float(kurtosis(vals))
    median_val = float(np.median(vals[vals > 0])) if np.any(vals > 0) else 1.0
    range_ratio = float(np.max(vals) / median_val) if median_val > 0 else 0

    use_log = sk > 1.5 or range_ratio > 20
    bw = estimate_bandwidth(vals, log=use_log)["bandwidth"]

    return {
        "skewness": sk,
        "kurtosis": kurt,
        "range_ratio": range_ratio,
        "log_transform": use_log,
        "bandwidth": bw,
        "kernel_params": {"bandwidth": bw, "log": use_log},
    }


def analyze_circular(angles_deg: np.ndarray) -> dict[str, Any]:
    """Characterize directional concentration of circular data.

    Non-finite values are not filtered, so a single NaN makes every returned
    measure NaN, including ``kernel_params["kappa"]``.

    Args:
        angles_deg: Angles in degrees (bearing, course, heading).

    Returns:
        Dict with:
            R1: Mean resultant length of the first trigonometric moment, 0-1.
                0 means no preferred direction (uniform, or two opposing modes
                that cancel); 1 means every angle is identical. This is the
                measure of whether a mean direction exists at all.
            R2: The same length computed on doubled angles, 0-1. It detects
                axial structure: ``R2`` high while ``R1`` is near 0 indicates
                two modes about 180 degrees apart rather than no structure.
            circular_mean: Mean direction in degrees, in [0, 360). For
                antipodal or near-uniform input the mean direction is
                undefined and this value is an arctan2 artefact of the residual
                cancellation — ``R1`` near 0 is the signal that it is
                meaningless, so gate on ``R1`` (or ``rayleigh_pvalue``) before
                using it.
            circular_variance: ``1 - R1``, 0-1. 0 is perfectly concentrated,
                1 is no concentration.
            kappa: Von Mises concentration from the standard approximation
                ``R1 * (2 - R1**2) / (1 - R1**2)``, clipped to [0.5, 50]. It is
                the inverse-width parameter fed to the circular kernel: 0.5 is
                nearly flat, 50 is a narrow spike.
            rayleigh_pvalue: P-value of the Rayleigh test of uniformity (series
                approximation), clipped to [0, 1]. Small means the concentration
                is unlikely to be chance. Note this key is absent from the
                degenerate path below.
            kernel_params: Unpacks into ``VonMisesKernel(**kernel_params)``,
                carrying ``kappa`` only.

        Fewer than two angles returns the fallback: ``R1`` 0, ``R2`` 0,
        ``circular_mean`` 0, ``circular_variance`` 1, ``kappa`` 0.5 and no
        ``rayleigh_pvalue`` key at all.
    """
    rad = np.deg2rad(np.asarray(angles_deg, dtype=float))
    n = len(rad)
    if n < 2:
        return {
            "R1": 0,
            "R2": 0,
            "circular_mean": 0,
            "circular_variance": 1,
            "kappa": 0.5,
            "kernel_params": {"kappa": 0.5},
        }

    c1 = np.mean(np.cos(rad))
    s1 = np.mean(np.sin(rad))
    R1 = float(np.sqrt(c1**2 + s1**2))

    c2 = np.mean(np.cos(2 * rad))
    s2 = np.mean(np.sin(2 * rad))
    R2 = float(np.sqrt(c2**2 + s2**2))

    circ_mean = float(np.rad2deg(np.arctan2(s1, c1)) % 360)
    circ_var = float(1 - R1)

    if R1 < 1e-10:
        kappa = 0.5
    elif R1 > 1 - 1e-10:
        kappa = 50.0
    else:
        kappa = R1 * (2 - R1**2) / (1 - R1**2)
    kappa = float(np.clip(kappa, 0.5, 50.0))

    rayleigh_z = n * R1**2
    rayleigh_p = float(
        np.exp(-rayleigh_z)
        * (
            1
            + (2 * rayleigh_z - rayleigh_z**2) / (4 * n)
            - (
                24 * rayleigh_z
                - 132 * rayleigh_z**2
                + 76 * rayleigh_z**3
                - 9 * rayleigh_z**4
            )
            / (288 * n**2)
        )
    )
    rayleigh_p = float(np.clip(rayleigh_p, 0, 1))

    return {
        "R1": R1,
        "R2": R2,
        "circular_mean": circ_mean,
        "circular_variance": circ_var,
        "kappa": kappa,
        "rayleigh_pvalue": rayleigh_p,
        "kernel_params": {"kappa": kappa},
    }


def estimate_bandwidth(
    values: np.ndarray,
    method: str = "scott",
    log: bool = False,
) -> dict[str, Any]:
    """Compute bandwidth via Scott's or Silverman's rule.

    Non-finite values are dropped; with ``log=True`` non-positive values are
    dropped as well and the rule is applied to ``log(values)``.

    Args:
        values: Scalar samples.
        method: ``"silverman"`` for ``0.9 * min(sigma, IQR / 1.34) * n**(-1/5)``,
            anything else for Scott's ``sigma * n**(-1/5)``.
        log: Fit the rule in log space.

    Returns:
        Dict with:
            bandwidth: Kernel bandwidth in the units of ``values`` — or in log
                units when ``log`` is True — floored at 1e-10 so it is never
                zero. Fewer than two usable values returns 1.0.
    """
    vals = np.asarray(values, dtype=float)
    vals = vals[np.isfinite(vals)]
    if log:
        vals = vals[vals > 0]
        vals = np.log(vals)
    n = len(vals)
    if n < 2:
        return {"bandwidth": 1.0}

    sigma = float(np.std(vals, ddof=1))
    if method == "silverman":
        iqr = float(np.percentile(vals, 75) - np.percentile(vals, 25))
        bw = 0.9 * min(sigma, iqr / 1.34) * n ** (-1 / 5)
    else:
        bw = sigma * n ** (-1 / 5)

    return {"bandwidth": max(float(bw), 1e-10)}


def analyze_trend(
    values: np.ndarray,
    stride_hours: float = 3.0,
) -> dict[str, Any]:
    """Detect monotonic trends and derive decay halflife.

    Non-finite values are not filtered. A single NaN makes ``slope_pct_month``
    and ``halflife_hours`` NaN — the clip does not rescue it, so
    ``kernel_params`` carries the NaN through — while ``cv`` still reports 0.

    Args:
        values: Regularly-sampled series, one sample per ``stride_hours``.
        stride_hours: Spacing between consecutive samples, in hours.

    Returns:
        Dict with:
            slope_pct_month: Least-squares slope expressed as percent of the
                series mean per 730-hour month; signed, so negative means
                decline. 0 when the mean is exactly 0.
            cv: Coefficient of variation (std / mean) across month-long bin
                means, where the series is split into ``n // steps_per_month``
                bins. Dimensionless, and 0 whenever the series is shorter than
                one month, since a single bin has no spread. 0 also when those
                means average to 0 or less.
            halflife_hours: Suggested recency halflife in hours,
                ``168 / max(abs(slope_pct_month) / 5, 0.1)`` clipped to
                [24, 672]. A steeper trend shortens the halflife so older
                observations count for less; a flat series saturates at the
                672-hour ceiling.
            kernel_params: Unpacks into ``DecayKernel(**kernel_params)``,
                carrying ``halflife_hours`` only.

        Fewer than two samples returns the fallback: ``slope_pct_month`` 0,
        ``cv`` 0 and ``halflife_hours`` 168.
    """
    vals = np.asarray(values, dtype=float)
    n = len(vals)
    if n < 2:
        return {
            "slope_pct_month": 0,
            "cv": 0,
            "halflife_hours": 168,
            "kernel_params": {"halflife_hours": 168.0},
        }

    x = np.arange(n, dtype=float)
    slope = float(np.polyfit(x, vals, 1)[0])
    mean_val = float(vals.mean())
    hours_per_month = 730.0
    steps_per_month = hours_per_month / stride_hours
    slope_pct = (slope * steps_per_month / mean_val * 100) if mean_val != 0 else 0

    n_bins = max(1, n // max(1, int(steps_per_month)))
    bins = np.array_split(vals, n_bins)
    bin_means = [b.mean() for b in bins if len(b) > 0]
    cv = float(np.std(bin_means) / np.mean(bin_means)) if np.mean(bin_means) > 0 else 0

    halflife = 168.0 / max(abs(slope_pct) / 5, 0.1)
    halflife = float(np.clip(halflife, 24, 672))

    return {
        "slope_pct_month": slope_pct,
        "cv": cv,
        "halflife_hours": halflife,
        "kernel_params": {"halflife_hours": halflife},
    }


def analyze_temporal_autocorrelation(
    values: np.ndarray,
    stride_hours: float = 3.0,
) -> dict[str, Any]:
    """Measure decorrelation time via ACF and derive decay halflife.

    Args:
        values: Regularly-sampled series, one sample per ``stride_hours``.
        stride_hours: Spacing between consecutive samples, in hours. Lags are
            measured in samples and converted with it.

    Returns:
        Dict with:
            decorrelation_hours: Lag at which the normalised autocorrelation
                first falls below ``1/e``, in hours. When it never falls below
                that threshold within the computed lags, the ceiling
                ``(n // 2) * stride_hours`` is reported instead, which reads as
                "still correlated at every lag measured". That ceiling is not
                expected for real input: the ACF is computed zero-padded, so it
                is the *linear* autocorrelation, whose overlap shrinks with lag
                and decays toward zero — a crossing is effectively guaranteed. A
                search over 3000 varied finite series reached it zero times. Its
                only reliable trigger was non-finite input.
            decorrelation_measured: True when the threshold was actually crossed
                and ``decorrelation_hours`` is that crossing; False when it is
                the ceiling or the too-few-samples fallback. Both can report the
                same number as a real measurement, so a caller that treats the
                value as measured needs this to tell them apart.
            halflife_hours: Suggested recency halflife in hours,
                ``1.5 * decorrelation_hours`` clipped to
                [24, (n // 2) * stride_hours].
            kernel_params: Unpacks into ``DecayKernel(**kernel_params)``,
                carrying ``halflife_hours`` only.

        Non-finite values are dropped before anything is measured, as in the
        sibling analysers. Fewer than ten finite samples returns the fallback:
        ``decorrelation_hours`` 24, ``halflife_hours`` 36 and
        ``decorrelation_measured`` False.
    """
    vals = np.asarray(values, dtype=float)
    # Filter before centring. A single NaN survives the mean subtraction, spreads
    # through the FFT-based ACF until every element is NaN, and then no lag
    # compares below the threshold — so the function reported the n // 2 ceiling,
    # i.e. maximal autocorrelation, for input that was actually unusable.
    vals = vals[np.isfinite(vals)]
    n = len(vals)
    if n < 10:
        return {
            "decorrelation_hours": 24,
            "decorrelation_measured": False,
            "halflife_hours": 36,
            "kernel_params": {"halflife_hours": 36.0},
        }

    vals = vals - vals.mean()

    fft_vals = np.fft.rfft(vals, n=2 * n)
    acf = np.fft.irfft(np.abs(fft_vals) ** 2)[:n]
    acf = acf / acf[0] if acf[0] > 0 else acf

    threshold = 1 / np.e
    below = np.where(acf < threshold)[0]
    measured = len(below) > 0
    decorr_steps = int(below[0]) if measured else n // 2

    decorr_hours = decorr_steps * stride_hours
    max_lag_hours = (n // 2) * stride_hours
    halflife = float(np.clip(1.5 * decorr_hours, 24, max_lag_hours))

    return {
        "decorrelation_hours": decorr_hours,
        "decorrelation_measured": measured,
        "halflife_hours": halflife,
        "kernel_params": {"halflife_hours": halflife},
    }


def analyze_cell_periodicity(
    cell_counts_df: pd.DataFrame,
    stride_hours: float = 3.0,
    power_threshold: float = 0.01,
    min_points: int = 50,
    detrend_order: int = 1,
    min_period_hours: float | None = None,
    max_period_hours: float | None = None,
) -> dict[str, Any]:
    """Run analyze_periodicity per H3 cell and aggregate.

    Each cell's counts are sorted by time and reindexed onto a regular grid
    running from that cell's first to its last timestamp at ``stride_hours``,
    with missing slots filled with 0.0. Samples whose timestamps do not land on
    that grid are dropped by the reindex. Cells left with fewer than
    ``min_points`` slots are skipped.

    Args:
        cell_counts_df: DataFrame with columns ``h3_cell``, ``timestamp`` and
            ``entity_count``.
        stride_hours: Spacing of the regular grid, in hours.
        power_threshold: Passed through to ``analyze_periodicity``.
        min_points: Minimum filled samples for a cell to be analysed.
        detrend_order: Passed through to ``analyze_periodicity``.
        min_period_hours: Passed through to ``analyze_periodicity``, in hours.
        max_period_hours: Passed through to ``analyze_periodicity``, in hours.

    Returns:
        Dict with:
            cycle_coverage: ``n_cells_with_cycles / max(n_cells_total, 1)``, a
                fraction in 0-1. It answers whether cyclicity is a property of
                the whole area or of a few cells, and so whether per-cell
                periods are worth using over one global set. Cells skipped for
                being too short count against it.
            n_cells_total: Distinct ``h3_cell`` values in the input, counted
                before the ``min_points`` filter.
            n_cells_with_cycles: Number of cells that yielded at least one
                period.
            cell_periods: Mapping of ``h3_cell`` to that cell's periods as a
                DataFrame of ``period_hours`` (hours) and ``power_fraction``
                (0-1), sorted by power descending. Only cells with at least one
                detected period appear, so it is keyed on a subset of the
                input cells. Any ``pvalue`` computed internally is dropped
                here. Pass straight to ``CyclicKernel(cell_periods=...)``,
                or on to ``analyze_spatiotemporal_interaction``.

        Note there is no ``kernel_params`` key: this is a per-cell mapping, not
        one kernel's parameters.
    """
    stride_td = pd.Timedelta(hours=stride_hours)
    cell_periods: dict[str, pd.DataFrame] = {}
    total_cells = cell_counts_df["h3_cell"].nunique()

    for cell_id, grp in cell_counts_df.groupby("h3_cell"):
        grp = grp.sort_values("timestamp")
        ts = grp["timestamp"]
        vals = grp["entity_count"].values.astype(float)

        # Same grid sizing as detect_cell_cycles and the kinematic path,
        # with the zero fill that counts require: an absent count bin is an
        # observed zero, unlike an absent kinematic bin.
        n_grid, _ = regular_grid_coverage(ts.values, stride_hours)
        full_idx = pd.date_range(ts.min(), periods=n_grid, freq=stride_td)
        filled = (
            pd.Series(vals, index=ts.values).reindex(full_idx, fill_value=0.0).values
        )

        if len(filled) < min_points:
            continue

        result = analyze_periodicity(
            filled,
            stride_hours=stride_hours,
            power_threshold=power_threshold,
            detrend_order=detrend_order,
            min_period_hours=min_period_hours,
            max_period_hours=max_period_hours,
        )
        if result["n_periods"] > 0:
            cell_periods[cell_id] = result["periods"][
                ["period_hours", "power_fraction"]
            ]

    n_with = len(cell_periods)
    coverage = n_with / max(total_cells, 1)

    return {
        "cycle_coverage": coverage,
        "n_cells_total": total_cells,
        "n_cells_with_cycles": n_with,
        "cell_periods": cell_periods,
    }


def analyze_spatial_autocorrelation(
    values: np.ndarray,
    lats: np.ndarray,
    lons: np.ndarray,
    distance_bands_km: list[float] | None = None,
) -> dict[str, Any]:
    """Moran's I at multiple distance bands.

    Weights are binary within-radius contiguity, self excluded, evaluated with a
    haversine BallTree (Earth radius 6371 km).

    Args:
        values: Attribute measured at each point.
        lats: Latitudes in degrees.
        lons: Longitudes in degrees.
        distance_bands_km: Band radii in km, evaluated in the order given.
            Defaults to ``[25, 50, 100, 200, 400]``.

    Returns:
        Dict with:
            bands: One dict per band, in input order, each
                ``{"distance_km": float, "morans_i": float}``. ``morans_i`` is
                roughly -1 to 1: positive means neighbouring points hold similar
                values, near 0 means no spatial pattern. It is 0 for a band in
                which no point has a neighbour.
            correlation_length_km: Radius in km of the first band whose
                ``morans_i`` drops below 0.1 — the scale at which spatial
                similarity dies out, and hence a ceiling on a sensible
                bandwidth. Falls back to the largest band radius when
                similarity never drops that far, so a value equal to the last
                band means "not resolved within the bands tested".

        Fewer than five points returns ``bands`` empty and
        ``correlation_length_km`` 0. A variance below 1e-15 (effectively
        constant input) returns one band per radius with ``morans_i`` 0 and
        ``correlation_length_km`` 0.

        Note there is no ``kernel_params`` key; this measures scale rather than
        parameterising a kernel.
    """
    vals = np.asarray(values, dtype=float)
    lats, lons = np.asarray(lats, dtype=float), np.asarray(lons, dtype=float)
    n = len(vals)
    if n < 5:
        return {"bands": [], "correlation_length_km": 0}

    if distance_bands_km is None:
        distance_bands_km = [25, 50, 100, 200, 400]

    coords_rad = np.deg2rad(np.column_stack([lats, lons]))
    tree = BallTree(coords_rad, metric="haversine")

    z = vals - vals.mean()
    var = float(np.var(vals))
    if var < 1e-15:
        return {
            "bands": [{"distance_km": d, "morans_i": 0} for d in distance_bands_km],
            "correlation_length_km": 0,
        }

    results = []
    for d_km in distance_bands_km:
        r_rad = d_km / EARTH_RADIUS_KM
        neighbors = tree.query_radius(coords_rad, r=r_rad)
        numerator = 0.0
        w_total = 0.0
        for i in range(n):
            for j in neighbors[i]:
                if j != i:
                    numerator += z[i] * z[j]
                    w_total += 1
        I = (numerator / w_total) / var if w_total > 0 else 0
        results.append({"distance_km": d_km, "morans_i": float(I)})

    corr_len = distance_bands_km[-1]
    for r in results:
        if r["morans_i"] < 0.1:
            corr_len = r["distance_km"]
            break

    return {"bands": results, "correlation_length_km": corr_len}


def analyze_cross_correlation(
    x: np.ndarray,
    y: np.ndarray,
    circular_x: bool = False,
    circular_y: bool = False,
) -> dict[str, Any]:
    """Assess dependence between two data dimensions.

    Pairs where either value is non-finite are dropped first.

    Args:
        x: First dimension. Degrees when ``circular_x``.
        y: Second dimension. Degrees when ``circular_y``.
        circular_x: Treat ``x`` as an angle in degrees.
        circular_y: Treat ``y`` as an angle in degrees.

    Returns:
        Dict with:
            correlation: Absolute Pearson correlation, 0-1, so it reports
                strength without direction. For circular input the angle is
                decomposed into cosine and sine components and the larger
                absolute correlation is taken. Note the sine component is only
                formed for ``x``: with ``circular_y`` alone this reduces to
                ``abs(corr(x, cos(y)))`` and can miss a dependence carried by
                ``sin(y)``.
            mutual_information: Mutual information in nats from a 2-D histogram
                using ``max(10, floor(sqrt(n)))`` bins per axis. 0 means
                independent under that binning, higher means more shared
                information; it is unnormalised and biased upward by finite
                binning, so compare values only at equal sample size. Unlike
                ``correlation`` it also picks up non-monotonic dependence.

        Fewer than five finite pairs returns ``correlation`` 0 and
        ``mutual_information`` 0.
    """
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]
    n = len(x)
    if n < 5:
        return {"correlation": 0, "mutual_information": 0}

    if circular_x or circular_y:
        cx = np.cos(np.deg2rad(x)) if circular_x else x
        sx = np.sin(np.deg2rad(x)) if circular_x else np.zeros_like(x)
        cy = np.cos(np.deg2rad(y)) if circular_y else y
        corr_c = float(np.abs(np.corrcoef(cx, cy)[0, 1]))
        corr_s = float(np.abs(np.corrcoef(sx, cy)[0, 1])) if circular_x else 0
        corr = max(corr_c, corr_s)
    else:
        corr = float(np.abs(np.corrcoef(x, y)[0, 1]))

    bins = max(10, int(np.sqrt(n)))
    hist_xy, _, _ = np.histogram2d(x, y, bins=bins)
    pxy = hist_xy / hist_xy.sum()
    px = pxy.sum(axis=1)
    py = pxy.sum(axis=0)
    mi = 0.0
    for i in range(len(px)):
        for j in range(len(py)):
            if pxy[i, j] > 0 and px[i] > 0 and py[j] > 0:
                mi += pxy[i, j] * np.log(pxy[i, j] / (px[i] * py[j]))

    return {"correlation": corr, "mutual_information": float(mi)}


def analyze_spatiotemporal_interaction(
    cell_periods: dict[str, pd.DataFrame],
) -> dict[str, Any]:
    """Assess whether temporal structure varies across space.

    Reduces each cell to its single highest-power period and describes how those
    values scatter.

    Args:
        cell_periods: Mapping of cell key to a periods DataFrame, as returned in
            ``analyze_cell_periodicity()["cell_periods"]``. Only the first row
            of each frame is used, so the frames must stay sorted by power
            descending.

    Returns:
        Dict with:
            period_similarity: ``1 - std/mean`` of the per-cell dominant
                periods. 1.0 means every cell peaks at the same period, so one
                global cycle describes the whole area; lower means the timing
                itself shifts across space and per-cell periods are warranted.
                It is not bounded below — scatter exceeding the mean makes it
                negative — and it is 0 when those periods average to 0 or less.
            n_temporal_clusters: Number of distinct timing regimes, counted as
                peaks in the histogram of dominant periods that reach at least
                20% of the tallest bin, floored at 1.
            dominant_global_periods: Up to five period values in hours, in
                ascending bin order, one per detected peak. These are histogram
                bin centres rather than observed periods, so they approximate
                each regime to the bin width. On the degenerate path below the
                key instead holds the raw per-cell dominant periods.

        Fewer than two cells returns ``period_similarity`` 1.0,
        ``n_temporal_clusters`` 1 and ``dominant_global_periods`` empty. Fewer
        than two non-empty frames returns the same scalars but passes the raw
        dominant periods through as ``dominant_global_periods``.
    """
    if len(cell_periods) < 2:
        return {
            "period_similarity": 1.0,
            "n_temporal_clusters": 1,
            "dominant_global_periods": [],
        }

    top_periods = []
    for pdf in cell_periods.values():
        if len(pdf) > 0:
            top_periods.append(float(pdf.iloc[0].period_hours))

    if len(top_periods) < 2:
        return {
            "period_similarity": 1.0,
            "n_temporal_clusters": 1,
            "dominant_global_periods": top_periods,
        }

    arr = np.array(top_periods)
    similarity = float(1 - np.std(arr) / np.mean(arr)) if np.mean(arr) > 0 else 0

    hist, edges = np.histogram(arr, bins=max(5, len(arr) // 5))
    peaks, _ = find_peaks(hist, height=max(1, hist.max() * 0.2))
    n_clusters = max(1, len(peaks))

    centers = (edges[:-1] + edges[1:]) / 2
    dominant = [float(centers[p]) for p in peaks[:5]]

    return {
        "period_similarity": similarity,
        "n_temporal_clusters": n_clusters,
        "dominant_global_periods": dominant,
    }


def classify_period_relationships(
    periods_hours: list[float] | np.ndarray,
    tolerance: float = 0.10,
) -> dict[str, Any]:
    """Classify detected periods as harmonics or independent and recommend composition.

    Periods whose ratio is near-integer (within tolerance) are grouped as harmonics
    of a common fundamental. Harmonics should use additive composition (Fourier
    reconstruction). Independent groups should be combined multiplicatively.

    Args:
        periods_hours: Detected period values in hours.
        tolerance: Relative tolerance for integer-ratio detection.
            ratio r is "near-integer" if |r - round(r)| / round(r) < tolerance.
            Only ratios rounding to 2 through 6 are grouped; higher-order ratios
            are treated as coincidental.

    Returns:
        Dict with:
            groups: One dict per group, formed by scanning the periods in
                descending order and attaching each unclaimed shorter period to
                the first longer one it is a low-order harmonic of. Keys:
                ``periods`` (that group's period values in hours, descending),
                ``fundamental`` (its longest period, in hours) and
                ``composition``, which is currently always ``"additive"``.
            composition: Recommended top-level composition between groups —
                ``"multiplicative"`` for more than one group, else
                ``"additive"``.
            all_harmonics: True when the periods collapse to a single group.
                False for empty input, which also returns no groups and
                ``"multiplicative"``.
    """
    periods = np.sort(np.asarray(periods_hours, dtype=float))[::-1]  # descending

    if len(periods) == 0:
        return {"groups": [], "composition": "multiplicative", "all_harmonics": False}
    if len(periods) == 1:
        return {
            "groups": [
                {
                    "periods": [float(periods[0])],
                    "fundamental": float(periods[0]),
                    "composition": "additive",
                }
            ],
            "composition": "multiplicative",
            "all_harmonics": True,
        }

    # Build adjacency: period_i and period_j are harmonically related if
    # their ratio is near-integer
    n = len(periods)
    assigned = [False] * n
    groups = []

    for i in range(n):
        if assigned[i]:
            continue
        # Start a new group with periods[i] as the fundamental
        group = [i]
        assigned[i] = True
        fundamental = periods[i]

        for j in range(i + 1, n):
            if assigned[j]:
                continue
            ratio = fundamental / periods[j]
            nearest_int = round(ratio)
            # Only consider low-order harmonics (2nd through 6th)
            # High-order ratios (7+) are likely coincidental
            if (
                2 <= nearest_int <= 6
                and abs(ratio - nearest_int) / nearest_int < tolerance
            ):
                group.append(j)
                assigned[j] = True

        groups.append({
            "periods": [float(periods[k]) for k in group],
            "fundamental": float(fundamental),
            "composition": "additive" if len(group) > 1 else "additive",
        })

    all_harmonics = len(groups) == 1
    return {
        "groups": groups,
        "composition": "multiplicative" if len(groups) > 1 else "additive",
        "all_harmonics": all_harmonics,
    }
