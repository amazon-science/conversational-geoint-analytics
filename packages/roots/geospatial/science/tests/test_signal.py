"""Unit tests for the signal-analysis primitives in fangorn.roots.geospatial.science.signal.

Focuses on degenerate inputs (empty, single-element, constant, zero-variance),
the optional filtering/method switches, and the closed-form values each
diagnostic must reproduce.
"""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.signal import (
    analyze_cell_periodicity,
    analyze_circular,
    analyze_cross_correlation,
    analyze_distribution,
    analyze_periodicity,
    analyze_spatial,
    analyze_spatial_autocorrelation,
    analyze_spatiotemporal_interaction,
    analyze_temporal_autocorrelation,
    analyze_trend,
    classify_period_relationships,
    estimate_bandwidth,
    regular_grid_coverage,
)

STRIDE_HOURS = 3.0


def make_sinusoid(
    period_hours: float,
    n: int = 240,
    stride_hours: float = STRIDE_HOURS,
    amplitude: float = 1.0,
    offset: float = 0.0,
) -> np.ndarray:
    """Build a noiseless sinusoid sampled on a regular grid.

    Args:
        period_hours: Period of the sinusoid in hours.
        n: Number of samples.
        stride_hours: Spacing between samples in hours.
        amplitude: Sinusoid amplitude.
        offset: Constant added to every sample.

    Returns:
        Array of length ``n``.
    """
    hours = np.arange(n, dtype=float) * stride_hours
    return offset + amplitude * np.sin(2 * np.pi * hours / period_hours)


def make_two_clusters(
    n_per_cluster: int = 10,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build two tight, far-apart clusters each holding one constant value.

    Cluster diameter is ~2 km and the separation is ~167 km, so a 25 km or
    50 km neighbour band contains only same-cluster pairs.

    Returns:
        Tuple of (lats, lons, values).
    """
    offsets = np.arange(n_per_cluster, dtype=float) * 0.002
    lats = np.concatenate([55.0 + offsets, 56.0 + offsets])
    lons = np.concatenate([11.0 + offsets, 13.0 + offsets])
    values = np.concatenate([
        np.full(n_per_cluster, 10.0),
        np.full(n_per_cluster, 20.0),
    ])
    return lats, lons, values


def make_cell_counts(
    cells: dict[str, np.ndarray],
    stride_hours: float = STRIDE_HOURS,
) -> pd.DataFrame:
    """Build a long-form per-cell count frame on a regular timestamp grid.

    Args:
        cells: Mapping of H3 cell id to its per-timestep entity counts.
        stride_hours: Spacing between timestamps in hours.

    Returns:
        DataFrame with columns ``h3_cell``, ``timestamp``, ``entity_count``.
    """
    frames = []
    for cell_id, counts in cells.items():
        stamps = pd.date_range(
            "2024-01-01", periods=len(counts), freq=pd.Timedelta(hours=stride_hours)
        )
        frames.append(
            pd.DataFrame({
                "h3_cell": cell_id,
                "timestamp": stamps,
                "entity_count": np.asarray(counts, dtype=float),
            })
        )
    return pd.concat(frames, ignore_index=True)


class TestAnalyzePeriodicityDegenerateInput:
    def test_series_shorter_than_four_samples_reports_zero_periods(self):
        result = analyze_periodicity(np.array([1.0, 2.0, 3.0]))

        assert result["n_periods"] == 0
        assert result["dominant_period"] is None
        assert result["total_cycle_power"] == 0.0
        assert result["periods"].empty
        assert result["kernel_params"]["dampening"] == 0.1

    def test_empty_series_reports_zero_periods(self):
        result = analyze_periodicity(np.array([]))

        assert result["n_periods"] == 0
        assert list(result["periods"].columns) == [
            "period_hours",
            "power_fraction",
            "pvalue",
        ]

    def test_all_zero_series_reports_zero_periods(self):
        """Detrending an all-zero series leaves exactly zero spectral power."""
        result = analyze_periodicity(np.zeros(64), stride_hours=STRIDE_HOURS)

        assert result["n_periods"] == 0
        assert result["dominant_period"] is None
        assert result["total_cycle_power"] == 0.0
        assert result["kernel_params"]["dampening"] == 0.1

    def test_constant_series_reports_zero_periods_at_every_length(self):
        """A series with no variation has no cycles, whatever its length.

        Detrending a constant leaves round-off of order 1e-16 rather than
        exactly zero. Rescaling that round-off by its own sum used to
        manufacture O(1) power fractions, and the outcome varied with length:
        n=50 reported 6 periods and n=60 reported 8, while n=64 reported none.
        """
        for n in (50, 60, 64):
            result = analyze_periodicity(
                np.full(n, 4.0), stride_hours=STRIDE_HOURS, n_permutations=0
            )

            assert result["n_periods"] == 0, f"n={n} manufactured periods"
            assert result["dominant_period"] is None, f"n={n}"
            assert result["total_cycle_power"] == 0.0, f"n={n}"
            assert result["periods"].empty, f"n={n}"
            assert result["kernel_params"]["dampening"] == 0.1, f"n={n}"

    def test_flat_guard_holds_across_orders_of_magnitude(self):
        """The guard is scale-relative, so the constant's value cannot defeat it.

        Round-off after detrending grows with the magnitude of the input, so a
        fixed absolute threshold would pass small constants and fail large ones.
        """
        for value in (1e-6, 1.0, 1e6, 1e12, -4.0):
            result = analyze_periodicity(
                np.full(60, value), stride_hours=STRIDE_HOURS, n_permutations=0
            )

            assert result["n_periods"] == 0, f"value={value} manufactured periods"

    def test_constant_series_reports_zero_periods_under_polynomial_detrend(self):
        """The quadratic path leaves its own round-off and needs the same guard."""
        result = analyze_periodicity(
            np.full(60, 4.0),
            stride_hours=STRIDE_HOURS,
            detrend_order=2,
            n_permutations=0,
        )

        assert result["n_periods"] == 0
        assert result["dominant_period"] is None

    def test_pure_linear_ramp_reports_zero_periods(self):
        """A ramp is all trend, so detrending it also leaves only round-off."""
        result = analyze_periodicity(
            np.arange(60, dtype=float), stride_hours=STRIDE_HOURS, n_permutations=0
        )

        assert result["n_periods"] == 0
        assert result["dominant_period"] is None
        assert result["total_cycle_power"] == 0.0

    def test_faint_cycle_on_a_large_offset_survives_the_flat_guard(self):
        """The guard must reject round-off without swallowing a real signal.

        An amplitude of 1e-4 on an offset of 1e9 is the weakest cycle the
        tolerance is designed to keep: its residual sits far enough above the
        round-off floor to stay distinguishable from a constant.
        """
        signal = make_sinusoid(24.0, n=240, amplitude=1e-4, offset=1e9)

        result = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, n_permutations=0
        )

        assert result["n_periods"] == 1
        np.testing.assert_allclose(
            result["dominant_period"]["period_hours"], 24.0, rtol=1e-9
        )

    def test_dampening_falls_to_one_tenth_when_no_frequency_passes_threshold(self):
        """A threshold above 1.0 can never be met, so nothing is significant."""
        signal = make_sinusoid(24.0, n=240)

        result = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, power_threshold=1.1
        )

        assert result["n_periods"] == 0
        assert result["dominant_period"] is None
        assert result["total_cycle_power"] == 0.0
        assert result["kernel_params"]["dampening"] == 0.1


class TestAnalyzePeriodicityResultSchema:
    """Every path returns the same ``periods`` column set.

    It did not. The frame was built where the periods are selected and gained
    its ``pvalue`` column only when at least one cleared the threshold, so
    ``periods["pvalue"]`` raised ``KeyError`` on exactly one of the several
    "no periods found" outcomes and worked on the rest (#724).

    Nothing crashed in production because the one consumer that reads the column
    per row — ``cells.detect_cell_cycles`` — carried an ``if "pvalue" in r.index``
    guard written around the inconsistency. That guard is gone with this fix,
    which is the point: a uniform schema is what lets a caller read the column
    without asking whether it is there.
    """

    # Each of these produces zero periods, by a different route through the code.
    _NO_PERIODS = {
        "too few samples": lambda: analyze_periodicity(np.array([1.0, 2.0, 3.0])),
        "empty series": lambda: analyze_periodicity(np.array([])),
        "flat series": lambda: analyze_periodicity(np.full(64, 5.0)),
        "nothing clears the threshold": lambda: analyze_periodicity(
            make_sinusoid(24.0), stride_hours=STRIDE_HOURS, power_threshold=1.1
        ),
        "band excludes every frequency": lambda: analyze_periodicity(
            make_sinusoid(24.0), stride_hours=STRIDE_HOURS, min_period_hours=1e9
        ),
    }
    _EXPECTED_COLUMNS = ["period_hours", "power_fraction", "pvalue"]

    @pytest.mark.parametrize("route", sorted(_NO_PERIODS))
    def test_no_periods_paths_share_one_column_set(self, route: str):
        result = self._NO_PERIODS[route]()

        assert result["n_periods"] == 0
        assert list(result["periods"].columns) == self._EXPECTED_COLUMNS

    @pytest.mark.parametrize("route", sorted(_NO_PERIODS))
    def test_pvalue_is_readable_on_every_no_periods_path(self, route: str):
        """The KeyError this ticket was about: reading the column must be safe."""
        assert self._NO_PERIODS[route]()["periods"]["pvalue"].empty

    @pytest.mark.parametrize("n_permutations", [0, 50])
    def test_detected_periods_carry_the_same_columns(self, n_permutations: int):
        """Including with the permutation test disabled, which NaNs the p-value."""
        result = analyze_periodicity(
            make_sinusoid(24.0),
            stride_hours=STRIDE_HOURS,
            n_permutations=n_permutations,
        )

        assert result["n_periods"] > 0
        assert list(result["periods"].columns) == self._EXPECTED_COLUMNS

    @pytest.mark.parametrize("route", sorted(_NO_PERIODS))
    def test_no_periods_paths_agree_on_every_other_field(self, route: str):
        """One outcome, one shape — not just one column set."""
        result = self._NO_PERIODS[route]()

        assert result["dominant_period"] is None
        assert result["total_cycle_power"] == 0.0
        assert result["kernel_params"]["dampening"] == 0.1
        assert result["kernel_params"]["periods"].empty


class TestAnalyzePeriodicityOptions:
    def test_permutation_pvalue_hits_lower_bound_for_noiseless_cycle(self):
        """With k shuffles the smallest attainable p-value is 1/(k+1)."""
        signal = make_sinusoid(24.0, n=240)

        result = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, n_permutations=99
        )

        pvalues = result["periods"]["pvalue"].to_numpy()
        assert result["n_periods"] >= 1
        np.testing.assert_allclose(pvalues.min(), 1.0 / 100.0, rtol=0, atol=0)
        assert np.all(pvalues >= 1.0 / 100.0)
        assert np.all(pvalues <= 1.0)

    def test_pvalue_column_is_nan_when_permutations_are_disabled(self):
        signal = make_sinusoid(24.0, n=240)

        result = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, n_permutations=0
        )

        assert result["n_periods"] >= 1
        assert result["periods"]["pvalue"].isna().all()

    def test_quadratic_detrend_recovers_cycle_masked_by_curved_baseline(self):
        """Order-1 detrending leaves the curvature, which dominates the FFT."""
        n = 240
        steps = np.arange(n, dtype=float)
        signal = 0.002 * steps**2 + 0.1 * steps + make_sinusoid(24.0, n=n)

        quadratic = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, detrend_order=2, n_permutations=0
        )
        linear = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, detrend_order=1, n_permutations=0
        )

        np.testing.assert_allclose(
            quadratic["dominant_period"]["period_hours"], 24.0, rtol=1e-9
        )
        assert quadratic["dominant_period"]["power_fraction"] > 0.99
        assert linear["dominant_period"]["period_hours"] > 100.0

    def test_max_period_filter_selects_the_shorter_of_two_cycles(self):
        signal = make_sinusoid(24.0, n=240) + 2.0 * make_sinusoid(168.0, n=240)

        filtered = analyze_periodicity(
            signal,
            stride_hours=STRIDE_HOURS,
            max_period_hours=48.0,
            n_permutations=0,
        )

        np.testing.assert_allclose(
            filtered["dominant_period"]["period_hours"], 24.0, rtol=1e-9
        )
        assert filtered["periods"]["period_hours"].max() <= 48.0

    def test_min_period_filter_excludes_periods_below_the_bound(self):
        signal = make_sinusoid(24.0, n=240) + 2.0 * make_sinusoid(168.0, n=240)

        filtered = analyze_periodicity(
            signal,
            stride_hours=STRIDE_HOURS,
            min_period_hours=48.0,
            n_permutations=0,
        )

        assert filtered["n_periods"] >= 1
        assert filtered["periods"]["period_hours"].min() >= 48.0
        assert filtered["dominant_period"]["period_hours"] > 100.0

    def test_both_period_bounds_restrict_results_to_the_window(self):
        signal = make_sinusoid(24.0, n=240) + 2.0 * make_sinusoid(168.0, n=240)

        filtered = analyze_periodicity(
            signal,
            stride_hours=STRIDE_HOURS,
            min_period_hours=20.0,
            max_period_hours=30.0,
            n_permutations=0,
        )

        periods = filtered["periods"]["period_hours"].to_numpy()
        assert len(periods) == 1
        np.testing.assert_allclose(periods[0], 24.0, rtol=1e-9)

    def test_period_band_excluding_every_frequency_reports_zero_periods(self):
        """A band outside the resolvable range leaves no power to normalise by."""
        signal = make_sinusoid(24.0, n=240)

        filtered = analyze_periodicity(
            signal,
            stride_hours=STRIDE_HOURS,
            min_period_hours=1e6,
            n_permutations=0,
        )

        assert filtered["n_periods"] == 0
        assert filtered["dominant_period"] is None
        assert filtered["total_cycle_power"] == 0.0
        assert filtered["kernel_params"]["dampening"] == 0.1

    def test_power_fractions_are_ordered_descending_and_bounded_by_one(self):
        rng = np.random.default_rng(11)
        signal = make_sinusoid(24.0, n=240) + rng.normal(0, 0.3, 240)

        result = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, n_permutations=0
        )

        fractions = result["periods"]["power_fraction"].to_numpy()
        assert np.all(np.diff(fractions) <= 0)
        assert np.all((fractions > 0) & (fractions <= 1.0))
        np.testing.assert_allclose(
            result["total_cycle_power"], fractions.sum(), rtol=1e-12
        )

    def test_dampening_is_three_times_cycle_power_clipped_to_unit_range(self):
        signal = make_sinusoid(24.0, n=240)

        result = analyze_periodicity(
            signal, stride_hours=STRIDE_HOURS, n_permutations=0
        )

        expected = float(np.clip(result["total_cycle_power"] * 3, 0.1, 3.0))
        np.testing.assert_allclose(
            result["kernel_params"]["dampening"], expected, rtol=1e-12
        )
        assert 0.1 <= result["kernel_params"]["dampening"] <= 3.0


class TestAnalyzeSpatial:
    def test_single_point_falls_back_to_default_bandwidth(self):
        result = analyze_spatial(np.array([55.0]), np.array([11.0]))

        assert result["nn_median_km"] == 0
        assert result["bandwidth_km"] == 80.0
        assert result["adaptive"] is False
        assert result["kernel_params"] == {"bandwidth_km": 80.0, "adaptive": False}

    def test_empty_input_falls_back_to_default_bandwidth(self):
        result = analyze_spatial(np.array([]), np.array([]))

        assert result["bandwidth_km"] == 80.0
        assert result["adaptive"] is False

    def test_subsampling_above_max_sample_is_reproducible(self):
        """The subsample RNG is seeded, so repeated calls agree exactly."""
        rng = np.random.default_rng(3)
        lats = rng.normal(55.0, 0.2, 500)
        lons = rng.normal(11.0, 0.2, 500)

        first = analyze_spatial(lats, lons, max_sample=50)
        second = analyze_spatial(lats, lons, max_sample=50)

        assert first == second
        assert 10.0 <= first["bandwidth_km"] <= 200.0

    def test_bandwidth_is_five_nearest_neighbour_medians_when_within_bounds(self):
        rng = np.random.default_rng(7)
        lats = rng.normal(55.0, 0.1, 300)
        lons = rng.normal(11.0, 0.1, 300)

        result = analyze_spatial(lats, lons)

        expected = 5 * result["nn_median_km"]
        np.testing.assert_allclose(result["bandwidth_km"], expected, rtol=1e-12)
        np.testing.assert_allclose(result["bandwidth_km_derived"], expected, rtol=1e-12)
        assert result["bandwidth_clamped"] is False
        assert result["density_cv"] >= 0.0
        assert result["adaptive"] == (result["density_cv"] > 1.5)

    def test_a_harbour_scale_bandwidth_is_not_replaced_by_a_floor(self):
        """The defect: a 10 km floor always won where spacing is tens of metres.

        Nearest-neighbour spacing at harbour scale is a fraction of a kilometre,
        so ``5 * nn_median`` lands well under 10 and the old floor returned 10.0
        regardless — tens of times more smoothing than the data implied, with
        nothing in the result saying so. BuildKDE's description tells agents to use
        this value, so the advice had to be measurement (#761).
        """
        rng = np.random.default_rng(3)
        # Two terminals a few km apart inside a ~13 km scene.
        lats = np.concatenate([
            rng.normal(33.70, 0.0035, 800),
            rng.normal(33.74, 0.0035, 800),
        ])
        lons = np.concatenate([
            rng.normal(-118.30, 0.0035, 800),
            rng.normal(-118.24, 0.0035, 800),
        ])

        result = analyze_spatial(lats, lons)

        assert result["bandwidth_km"] < 1.0, result["bandwidth_km"]
        assert result["bandwidth_clamped"] is False
        np.testing.assert_allclose(
            result["bandwidth_km"], 5 * result["nn_median_km"], rtol=1e-12
        )

    def test_the_extent_is_reported_so_the_bandwidth_can_be_read_against_it(self):
        rng = np.random.default_rng(4)
        lats = rng.normal(33.7, 0.0035, 400)
        lons = rng.normal(-118.3, 0.0035, 400)

        result = analyze_spatial(lats, lons)

        assert 0.0 < result["extent_km"] < 10.0, result["extent_km"]
        assert result["bandwidth_km"] < result["extent_km"]

    def test_an_all_duplicate_input_is_clamped_and_says_so(self):
        """Zero spacing implies a zero bandwidth, which is a degenerate kernel.

        This is the only reason a floor survives, and unlike the old 10 km one it
        announces itself.
        """
        result = analyze_spatial(np.full(50, 33.7), np.full(50, -118.3))

        assert result["bandwidth_km_derived"] == 0.0
        assert result["bandwidth_km"] > 0.0
        assert result["bandwidth_clamped"] is True

    def test_a_continent_scale_input_is_capped_and_says_so(self):
        """The 200 km ceiling is retained, but reported rather than silent."""
        rng = np.random.default_rng(5)
        lats = rng.uniform(-60.0, 60.0, 300)
        lons = rng.uniform(-170.0, 170.0, 300)

        result = analyze_spatial(lats, lons)

        assert result["bandwidth_km"] == 200.0
        assert result["bandwidth_km_derived"] > 200.0
        assert result["bandwidth_clamped"] is True

    def test_the_fallback_reports_the_same_keys(self):
        """A caller reading bandwidth_clamped must not have to guard for its
        absence on the too-few-points path."""
        result = analyze_spatial(np.array([33.7]), np.array([-118.3]))

        assert result["bandwidth_km"] == 80.0
        assert result["bandwidth_km_derived"] == 80.0
        assert result["bandwidth_clamped"] is False
        assert result["extent_km"] == 0.0


class TestAnalyzeDistribution:
    def test_fewer_than_five_finite_values_returns_unit_bandwidth(self):
        result = analyze_distribution(np.array([1.0, 2.0, 3.0]))

        assert result["bandwidth"] == 1.0
        assert result["log_transform"] is False
        assert result["kernel_params"] == {"bandwidth": 1.0, "log": False}

    def test_non_finite_values_are_excluded_from_the_sample_count(self):
        """Four finite values plus NaN/inf is still below the five-value floor."""
        values = np.array([1.0, 2.0, np.nan, np.inf, 3.0, 4.0])

        result = analyze_distribution(values)

        assert result["bandwidth"] == 1.0
        assert result["skewness"] == 0

    def test_all_negative_values_use_unit_median_for_the_range_ratio(self):
        values = np.array([-1.0, -2.0, -3.0, -4.0, -5.0, -6.0])

        result = analyze_distribution(values)

        np.testing.assert_allclose(result["range_ratio"], -1.0, rtol=1e-12)
        assert result["log_transform"] is False
        np.testing.assert_allclose(result["skewness"], 0.0, atol=1e-12)

    def test_wide_range_selects_log_transform_at_moderate_skew(self):
        """range_ratio > 20 alone selects the log scale; skew here is only 0.71."""
        values = np.concatenate([
            np.full(40, 1.0),
            np.full(40, 2.0),
            np.full(40, 60.0),
        ])

        result = analyze_distribution(values)

        np.testing.assert_allclose(result["range_ratio"], 30.0, rtol=1e-12)
        assert result["skewness"] < 1.5
        assert result["log_transform"] is True
        assert result["kernel_params"]["log"] is True
        assert result["bandwidth"] > 0

    def test_high_skew_selects_log_transform_at_narrow_range(self):
        """Skew > 1.5 alone selects the log scale even when range_ratio is small."""
        rng = np.random.default_rng(13)
        values = 100.0 + rng.lognormal(0.0, 1.0, 400)

        result = analyze_distribution(values)

        assert result["skewness"] > 1.5
        assert result["range_ratio"] < 20.0
        assert result["log_transform"] is True


class TestAnalyzeCircular:
    def test_single_angle_reports_maximum_circular_variance(self):
        result = analyze_circular(np.array([90.0]))

        assert result["R1"] == 0
        assert result["circular_variance"] == 1
        assert result["kappa"] == 0.5
        assert "rayleigh_pvalue" not in result

    def test_identical_angles_saturate_concentration_at_fifty(self):
        result = analyze_circular(np.array([90.0, 90.0, 90.0]))

        np.testing.assert_allclose(result["R1"], 1.0, rtol=1e-12)
        np.testing.assert_allclose(result["circular_mean"], 90.0, atol=1e-9)
        np.testing.assert_allclose(result["circular_variance"], 0.0, atol=1e-12)
        assert result["kappa"] == 50.0
        assert 0.0 <= result["rayleigh_pvalue"] <= 1.0

    def test_antipodal_angles_give_zero_first_and_unit_second_moment(self):
        """Axial data: the mean direction vanishes but the doubled angle aligns."""
        result = analyze_circular(np.array([0.0, 180.0]))

        np.testing.assert_allclose(result["R1"], 0.0, atol=1e-12)
        np.testing.assert_allclose(result["R2"], 1.0, rtol=1e-12)
        assert result["kappa"] == 0.5
        np.testing.assert_allclose(result["rayleigh_pvalue"], 1.0, atol=1e-9)

    def test_kappa_follows_the_mardia_approximation_between_the_clamps(self):
        rng = np.random.default_rng(21)
        angles = (rng.normal(45.0, 30.0, 400)) % 360

        result = analyze_circular(angles)

        r1 = result["R1"]
        expected = r1 * (2 - r1**2) / (1 - r1**2)
        np.testing.assert_allclose(result["kappa"], expected, rtol=1e-12)
        assert 0.5 <= result["kappa"] <= 50.0
        np.testing.assert_allclose(result["circular_variance"], 1 - r1, rtol=1e-12)
        assert 0.0 <= result["circular_mean"] < 360.0

    def test_uniform_angles_yield_rayleigh_pvalue_near_one(self):
        angles = np.linspace(0.0, 360.0, 360, endpoint=False)

        result = analyze_circular(angles)

        assert result["rayleigh_pvalue"] > 0.9
        assert result["R1"] < 1e-6


class TestEstimateBandwidth:
    def test_single_value_returns_unit_bandwidth(self):
        assert estimate_bandwidth(np.array([5.0])) == {"bandwidth": 1.0}

    def test_empty_input_returns_unit_bandwidth(self):
        assert estimate_bandwidth(np.array([])) == {"bandwidth": 1.0}

    def test_log_mode_discards_non_positive_values_before_counting(self):
        """Only positive values survive the log transform, leaving none here."""
        result = estimate_bandwidth(np.array([-1.0, -2.0, 0.0]), log=True)

        assert result["bandwidth"] == 1.0

    def test_zero_variance_input_returns_the_positive_floor(self):
        result = estimate_bandwidth(np.full(10, 3.0))

        assert result["bandwidth"] == 1e-10

    def test_scott_rule_equals_sigma_times_n_to_the_minus_one_fifth(self):
        values = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 20.0, 30.0])

        result = estimate_bandwidth(values, method="scott")

        sigma = float(np.std(values, ddof=1))
        expected = sigma * len(values) ** (-1 / 5)
        np.testing.assert_allclose(result["bandwidth"], expected, rtol=1e-12)

    def test_silverman_rule_uses_the_smaller_of_sigma_and_scaled_iqr(self):
        values = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 20.0, 30.0])

        result = estimate_bandwidth(values, method="silverman")

        sigma = float(np.std(values, ddof=1))
        iqr = float(np.percentile(values, 75) - np.percentile(values, 25))
        expected = 0.9 * min(sigma, iqr / 1.34) * len(values) ** (-1 / 5)
        np.testing.assert_allclose(result["bandwidth"], expected, rtol=1e-12)
        assert result["bandwidth"] < estimate_bandwidth(values)["bandwidth"]

    def test_log_mode_bandwidth_matches_bandwidth_of_logged_values(self):
        rng = np.random.default_rng(4)
        values = rng.lognormal(1.0, 0.8, 200)

        logged = estimate_bandwidth(values, log=True)
        direct = estimate_bandwidth(np.log(values))

        np.testing.assert_allclose(logged["bandwidth"], direct["bandwidth"], rtol=1e-12)


class TestAnalyzeTrend:
    def test_single_value_returns_default_halflife(self):
        result = analyze_trend(np.array([5.0]))

        assert result["halflife_hours"] == 168
        assert result["slope_pct_month"] == 0
        assert result["kernel_params"] == {"halflife_hours": 168.0}

    def test_zero_mean_series_reports_no_slope_and_maximum_halflife(self):
        """A zero mean disables the percentage slope, so the halflife clamps high."""
        values = np.tile([-1.0, 1.0], 50)

        result = analyze_trend(values, stride_hours=STRIDE_HOURS)

        assert result["slope_pct_month"] == 0
        assert result["cv"] == 0
        assert result["halflife_hours"] == 672.0

    def test_halflife_shrinks_as_the_monthly_slope_steepens(self):
        gentle = np.linspace(100.0, 110.0, 400)
        steep = np.linspace(100.0, 400.0, 400)

        gentle_result = analyze_trend(gentle, stride_hours=1.0)
        steep_result = analyze_trend(steep, stride_hours=1.0)

        assert steep_result["slope_pct_month"] > gentle_result["slope_pct_month"] > 0
        assert steep_result["halflife_hours"] < gentle_result["halflife_hours"]
        assert 24.0 <= steep_result["halflife_hours"] <= 672.0

    def test_decreasing_series_reports_negative_slope_with_positive_halflife(self):
        values = np.linspace(400.0, 100.0, 400)

        result = analyze_trend(values, stride_hours=1.0)

        assert result["slope_pct_month"] < 0
        assert 24.0 <= result["halflife_hours"] <= 672.0
        np.testing.assert_allclose(
            result["halflife_hours"],
            float(
                np.clip(168.0 / max(abs(result["slope_pct_month"]) / 5, 0.1), 24, 672)
            ),
            rtol=1e-12,
        )


class TestAnalyzeTemporalAutocorrelation:
    def test_series_shorter_than_ten_samples_returns_default_halflife(self):
        result = analyze_temporal_autocorrelation(np.arange(5.0))

        assert result["decorrelation_hours"] == 24
        assert result["halflife_hours"] == 36
        assert result["kernel_params"] == {"halflife_hours": 36.0}

    def test_constant_series_decorrelates_immediately_and_clamps_halflife(self):
        """Centering a constant series zeroes the ACF, so lag 0 is already below."""
        result = analyze_temporal_autocorrelation(
            np.full(50, 7.0), stride_hours=STRIDE_HOURS
        )

        assert result["decorrelation_hours"] == 0.0
        assert result["halflife_hours"] == 24.0

    def test_white_noise_decorrelates_within_one_stride(self):
        rng = np.random.default_rng(0)

        result = analyze_temporal_autocorrelation(
            rng.normal(0, 1, 200), stride_hours=STRIDE_HOURS
        )

        np.testing.assert_allclose(result["decorrelation_hours"], STRIDE_HOURS)
        assert result["halflife_hours"] == 24.0

    def test_smooth_ramp_decorrelates_slower_than_white_noise(self):
        rng = np.random.default_rng(1)
        noise = rng.normal(0, 1, 200)

        ramp_result = analyze_temporal_autocorrelation(
            np.arange(200.0), stride_hours=STRIDE_HOURS
        )
        noise_result = analyze_temporal_autocorrelation(
            noise, stride_hours=STRIDE_HOURS
        )

        assert ramp_result["decorrelation_hours"] > noise_result["decorrelation_hours"]
        max_lag_hours = (200 // 2) * STRIDE_HOURS
        assert 24.0 <= ramp_result["halflife_hours"] <= max_lag_hours
        np.testing.assert_allclose(
            ramp_result["halflife_hours"],
            1.5 * ramp_result["decorrelation_hours"],
            rtol=1e-12,
        )

    def test_a_single_nan_does_not_change_the_measurement(self):
        """Non-finite values are dropped on entry, as in every sibling analyser.

        One NaN survived mean-centring, spread through the FFT-based ACF until
        every element was NaN, and then no lag compared below ``1/e`` — so the
        function fell through to ``decorr_steps = n // 2`` and reported the
        *largest* value that fallback can produce. A caller could not tell that
        from genuinely maximal autocorrelation (#719).

        The fallback turned out to be reachable in practice only that way: the
        ACF is zero-padded, so it decays toward zero as the overlap shrinks and a
        crossing is effectively guaranteed. A search over 3000 varied finite
        series never reached the ceiling.
        """
        clean = np.arange(20.0)
        dirty = clean.copy()
        dirty[3] = np.nan

        clean_result = analyze_temporal_autocorrelation(
            clean, stride_hours=STRIDE_HOURS
        )
        dirty_result = analyze_temporal_autocorrelation(
            dirty, stride_hours=STRIDE_HOURS
        )

        np.testing.assert_allclose(
            dirty_result["decorrelation_hours"],
            clean_result["decorrelation_hours"],
            rtol=0.5,
        )
        assert dirty_result["decorrelation_measured"] is True

    def test_an_all_nan_series_reports_insufficient_data(self):
        """Not the n // 2 ceiling, which would read as maximal correlation."""
        result = analyze_temporal_autocorrelation(
            np.full(20, np.nan), stride_hours=STRIDE_HOURS
        )

        assert result["decorrelation_hours"] == 24
        assert result["halflife_hours"] == 36
        assert result["decorrelation_measured"] is False

    def test_too_few_finite_values_reports_insufficient_data(self):
        """The floor counts *finite* samples, not the length of the input."""
        mostly_nan = np.full(40, np.nan)
        mostly_nan[:9] = np.arange(9.0)

        result = analyze_temporal_autocorrelation(mostly_nan, stride_hours=STRIDE_HOURS)

        assert result["decorrelation_hours"] == 24
        assert result["decorrelation_measured"] is False

    def test_a_measured_crossing_is_flagged_as_measured(self):
        """The flag is what separates a measurement from a fallback."""
        rng = np.random.default_rng(0)

        result = analyze_temporal_autocorrelation(
            rng.normal(0, 1, 200), stride_hours=STRIDE_HOURS
        )

        assert result["decorrelation_measured"] is True
        np.testing.assert_allclose(result["decorrelation_hours"], STRIDE_HOURS)

    def test_non_finite_values_do_not_report_maximal_autocorrelation(self):
        """A NaN must not make the series look maximally autocorrelated.

        Every ``acf < 1/e`` comparison against NaN is False, so no lag registers
        as the decorrelation point and the function falls through to
        ``decorr_steps = n // 2`` — the largest value that fallback can produce.
        A caller cannot distinguish that from a genuine measurement.

        The desired behaviour is to filter non-finite values as the sibling
        ``analyze_*`` functions do, so a mostly-clean series reports the same
        decorrelation as the clean one.
        """
        clean = np.arange(20.0)
        dirty = clean.copy()
        dirty[3] = np.nan

        clean_result = analyze_temporal_autocorrelation(
            clean, stride_hours=STRIDE_HOURS
        )
        dirty_result = analyze_temporal_autocorrelation(
            dirty, stride_hours=STRIDE_HOURS
        )

        np.testing.assert_allclose(
            dirty_result["decorrelation_hours"],
            clean_result["decorrelation_hours"],
            rtol=0.5,
        )


class TestAnalyzeCellPeriodicity:
    def test_coverage_counts_only_cells_with_enough_points_and_a_cycle(self):
        counts = {
            "cyclic": 10.0 + 5.0 * make_sinusoid(24.0, n=200),
            "flat": np.full(200, 20.0),
            "short": np.arange(10.0),
        }

        result = analyze_cell_periodicity(
            make_cell_counts(counts), stride_hours=STRIDE_HOURS
        )

        assert result["n_cells_total"] == 3
        assert result["n_cells_with_cycles"] == 1
        np.testing.assert_allclose(result["cycle_coverage"], 1.0 / 3.0, rtol=1e-12)
        assert set(result["cell_periods"]) == {"cyclic"}
        assert list(result["cell_periods"]["cyclic"].columns) == [
            "period_hours",
            "power_fraction",
        ]
        np.testing.assert_allclose(
            result["cell_periods"]["cyclic"]["period_hours"].iloc[0], 24.0, rtol=1e-9
        )

    def test_missing_timestamps_are_filled_with_zero_before_the_fft(self):
        counts = {"cyclic": 10.0 + 5.0 * make_sinusoid(24.0, n=200)}
        frame = make_cell_counts(counts).drop(index=[5, 6, 7, 50])

        result = analyze_cell_periodicity(
            frame, stride_hours=STRIDE_HOURS, power_threshold=0.5
        )

        assert result["n_cells_with_cycles"] == 1
        np.testing.assert_allclose(
            result["cell_periods"]["cyclic"]["period_hours"].iloc[0], 24.0, rtol=1e-9
        )

    def test_cells_below_the_point_floor_leave_coverage_at_zero(self):
        counts = {"a": np.arange(10.0), "b": np.arange(10.0)}

        result = analyze_cell_periodicity(
            make_cell_counts(counts), stride_hours=STRIDE_HOURS
        )

        assert result["n_cells_total"] == 2
        assert result["n_cells_with_cycles"] == 0
        assert result["cycle_coverage"] == 0.0
        assert result["cell_periods"] == {}

    def test_min_points_override_admits_shorter_series(self):
        counts = {"cyclic": 10.0 + 5.0 * make_sinusoid(24.0, n=32)}

        result = analyze_cell_periodicity(
            make_cell_counts(counts),
            stride_hours=STRIDE_HOURS,
            power_threshold=0.5,
            min_points=16,
        )

        assert result["n_cells_with_cycles"] == 1
        assert result["cycle_coverage"] == 1.0


class TestAnalyzeSpatialAutocorrelation:
    def test_fewer_than_five_points_returns_no_bands(self):
        lats, lons, values = make_two_clusters(n_per_cluster=2)

        result = analyze_spatial_autocorrelation(values, lats, lons)

        assert result["bands"] == []
        assert result["correlation_length_km"] == 0

    def test_zero_variance_values_report_zero_moran_i_in_every_band(self):
        lats, lons, _ = make_two_clusters()

        result = analyze_spatial_autocorrelation(np.full(20, 3.0), lats, lons)

        assert [band["distance_km"] for band in result["bands"]] == [
            25,
            50,
            100,
            200,
            400,
        ]
        assert all(band["morans_i"] == 0 for band in result["bands"])
        assert result["correlation_length_km"] == 0

    def test_two_constant_clusters_give_unit_moran_i_within_cluster_bands(self):
        """Every within-cluster pair contributes z_i·z_j = var, so I = 1 exactly."""
        lats, lons, values = make_two_clusters()

        result = analyze_spatial_autocorrelation(
            values, lats, lons, distance_bands_km=[25, 50]
        )

        for band in result["bands"]:
            np.testing.assert_allclose(band["morans_i"], 1.0, rtol=1e-12)
        assert result["correlation_length_km"] == 50

    def test_correlation_length_is_the_first_band_below_the_tenth(self):
        lats, lons, values = make_two_clusters()

        result = analyze_spatial_autocorrelation(
            values, lats, lons, distance_bands_km=[25, 200, 400]
        )

        np.testing.assert_allclose(result["bands"][0]["morans_i"], 1.0, rtol=1e-12)
        assert result["bands"][1]["morans_i"] < 0.1
        assert result["correlation_length_km"] == 200

    def test_band_with_no_neighbour_pairs_reports_zero_moran_i(self):
        lats, lons, values = make_two_clusters()

        result = analyze_spatial_autocorrelation(
            values, lats, lons, distance_bands_km=[1e-4]
        )

        assert result["bands"] == [{"distance_km": 1e-4, "morans_i": 0.0}]
        assert result["correlation_length_km"] == 1e-4


class TestAnalyzeCrossCorrelation:
    def test_fewer_than_five_paired_values_returns_zeros(self):
        result = analyze_cross_correlation(np.arange(3.0), np.arange(3.0))

        assert result == {"correlation": 0, "mutual_information": 0}

    def test_exact_linear_dependence_gives_unit_correlation(self):
        x = np.arange(50.0)

        result = analyze_cross_correlation(x, 2 * x)

        np.testing.assert_allclose(result["correlation"], 1.0, rtol=1e-9)

    def test_bijective_binning_yields_mutual_information_of_log_bin_count(self):
        """50 samples give 10 bins; a bijection puts all mass on the diagonal."""
        x = np.arange(50.0)

        result = analyze_cross_correlation(x, 2 * x)

        np.testing.assert_allclose(
            result["mutual_information"], np.log(10.0), rtol=1e-9
        )

    def test_negatively_sloped_relation_reports_positive_correlation_magnitude(self):
        x = np.arange(50.0)

        result = analyze_cross_correlation(x, -3 * x)

        np.testing.assert_allclose(result["correlation"], 1.0, rtol=1e-9)

    def test_independent_samples_report_near_zero_correlation(self):
        rng = np.random.default_rng(1)

        result = analyze_cross_correlation(rng.normal(0, 1, 400), rng.normal(0, 1, 400))

        assert abs(result["correlation"]) < 0.15
        assert result["mutual_information"] >= 0.0

    def test_non_finite_pairs_are_dropped_before_scoring(self):
        x = np.arange(50.0)
        y = 2 * x
        x_with_gap = x.copy()
        x_with_gap[0] = np.nan

        with_gap = analyze_cross_correlation(x_with_gap, y)
        without_first = analyze_cross_correlation(x[1:], y[1:])

        np.testing.assert_allclose(
            with_gap["correlation"], without_first["correlation"], rtol=1e-12
        )
        np.testing.assert_allclose(
            with_gap["mutual_information"],
            without_first["mutual_information"],
            rtol=1e-12,
        )

    def test_circular_x_decomposition_detects_a_cosine_relation(self):
        angles = np.linspace(0.0, 350.0, 100)

        result = analyze_cross_correlation(
            angles, np.cos(np.deg2rad(angles)), circular_x=True
        )

        np.testing.assert_allclose(result["correlation"], 1.0, rtol=1e-9)
        assert result["mutual_information"] > 0.0

    def test_circular_y_conversion_detects_a_cosine_relation(self):
        angles = np.linspace(0.0, 350.0, 100)

        result = analyze_cross_correlation(
            np.cos(np.deg2rad(angles)), angles, circular_y=True
        )

        np.testing.assert_allclose(result["correlation"], 1.0, rtol=1e-9)

    def test_circular_x_uses_the_stronger_of_cosine_and_sine_components(self):
        angles = np.linspace(0.0, 350.0, 100)
        target = np.sin(np.deg2rad(angles))

        result = analyze_cross_correlation(angles, target, circular_x=True)

        np.testing.assert_allclose(result["correlation"], 1.0, rtol=1e-9)


class TestAnalyzeSpatiotemporalInteraction:
    def test_no_cells_reports_a_single_uniform_temporal_cluster(self):
        result = analyze_spatiotemporal_interaction({})

        assert result == {
            "period_similarity": 1.0,
            "n_temporal_clusters": 1,
            "dominant_global_periods": [],
        }

    def test_one_cell_reports_a_single_uniform_temporal_cluster(self):
        cells = {"a": pd.DataFrame({"period_hours": [24.0], "power_fraction": [1.0]})}

        result = analyze_spatiotemporal_interaction(cells)

        assert result["period_similarity"] == 1.0
        assert result["n_temporal_clusters"] == 1

    def test_cells_without_detected_periods_report_no_global_periods(self):
        empty = pd.DataFrame(columns=["period_hours", "power_fraction"])
        cells = {"a": empty, "b": empty.copy()}

        result = analyze_spatiotemporal_interaction(cells)

        assert result["period_similarity"] == 1.0
        assert result["dominant_global_periods"] == []

    def test_identical_top_periods_give_unit_similarity(self):
        cells = {
            key: pd.DataFrame({"period_hours": [24.0], "power_fraction": [1.0]})
            for key in ("a", "b", "c")
        }

        result = analyze_spatiotemporal_interaction(cells)

        np.testing.assert_allclose(result["period_similarity"], 1.0, rtol=1e-12)
        assert result["n_temporal_clusters"] >= 1

    def test_similarity_equals_one_minus_coefficient_of_variation(self):
        periods = [24.0, 24.5, 25.0, 48.0, 12.0, 26.0]
        cells = {
            f"c{i}": pd.DataFrame({
                "period_hours": [p],
                "power_fraction": [1.0],
            })
            for i, p in enumerate(periods)
        }

        result = analyze_spatiotemporal_interaction(cells)

        arr = np.array(periods)
        expected = 1 - float(np.std(arr) / np.mean(arr))
        np.testing.assert_allclose(result["period_similarity"], expected, rtol=1e-12)

    def test_a_concentrated_period_mode_is_returned_as_a_global_period(self):
        periods = [24.0] + [96.0] * 10 + [168.0]
        cells = {
            f"c{i}": pd.DataFrame({
                "period_hours": [p],
                "power_fraction": [1.0],
            })
            for i, p in enumerate(periods)
        }

        result = analyze_spatiotemporal_interaction(cells)

        assert result["n_temporal_clusters"] == 1
        assert len(result["dominant_global_periods"]) == 1
        assert 24.0 <= result["dominant_global_periods"][0] <= 168.0
        np.testing.assert_allclose(
            result["dominant_global_periods"][0], 96.0, atol=20.0
        )

    def test_zero_valued_periods_give_zero_similarity(self):
        cells = {
            f"c{i}": pd.DataFrame({"period_hours": [0.0], "power_fraction": [1.0]})
            for i in range(3)
        }

        result = analyze_spatiotemporal_interaction(cells)

        assert result["period_similarity"] == 0


class TestClassifyPeriodRelationships:
    def test_empty_period_list_recommends_multiplicative_composition(self):
        result = classify_period_relationships([])

        assert result == {
            "groups": [],
            "composition": "multiplicative",
            "all_harmonics": False,
        }

    def test_single_period_forms_one_additive_group(self):
        result = classify_period_relationships([24.0])

        assert result["all_harmonics"] is True
        assert result["composition"] == "multiplicative"
        assert result["groups"] == [
            {
                "periods": [24.0],
                "fundamental": 24.0,
                "composition": "additive",
            }
        ]

    def test_integer_ratio_periods_group_under_a_common_fundamental(self):
        result = classify_period_relationships([24.0, 12.0, 8.0])

        assert len(result["groups"]) == 1
        assert result["groups"][0]["fundamental"] == 24.0
        assert result["groups"][0]["periods"] == [24.0, 12.0, 8.0]
        assert result["all_harmonics"] is True
        assert result["composition"] == "additive"

    def test_periods_are_grouped_in_descending_order(self):
        result = classify_period_relationships([8.0, 24.0, 12.0])

        assert result["groups"][0]["periods"] == [24.0, 12.0, 8.0]

    def test_ratios_above_the_sixth_harmonic_form_separate_groups(self):
        """168/24 = 7 exceeds the 6th-harmonic cutoff, so daily stays apart."""
        result = classify_period_relationships([168.0, 24.0])

        assert len(result["groups"]) == 2
        assert result["groups"][0]["periods"] == [168.0]
        assert result["groups"][1]["periods"] == [24.0]
        assert result["composition"] == "multiplicative"
        assert result["all_harmonics"] is False

    def test_period_claimed_by_an_earlier_fundamental_is_not_regrouped(self):
        """48 claims 24 (ratio 2); 30 is left as its own single-period group."""
        result = classify_period_relationships([48.0, 30.0, 24.0])

        assert [group["periods"] for group in result["groups"]] == [
            [48.0, 24.0],
            [30.0],
        ]
        assert result["all_harmonics"] is False
        assert result["composition"] == "multiplicative"

    def test_tolerance_widening_admits_an_approximate_harmonic(self):
        periods = [48.0, 30.0]

        strict = classify_period_relationships(periods, tolerance=0.10)
        loose = classify_period_relationships(periods, tolerance=0.25)

        assert len(strict["groups"]) == 2
        assert len(loose["groups"]) == 1
        assert loose["groups"][0]["periods"] == [48.0, 30.0]

    def test_every_period_appears_in_exactly_one_group(self):
        periods = [168.0, 84.0, 48.0, 30.0, 24.0, 12.0]

        result = classify_period_relationships(periods)

        grouped = [p for group in result["groups"] for p in group["periods"]]
        assert sorted(grouped) == sorted(float(p) for p in periods)
        assert len(grouped) == len(set(grouped))


def _daily_cycle(keep, days: int = 20, stride_hours: float = 3.0):
    """A 24h sinusoid sampled on a 3h grid, keeping only bins ``keep`` accepts.

    Args:
        keep: Predicate on the bin timestamp.
        days: Days of record.
        stride_hours: Grid spacing.

    Returns:
        Tuple of (values, timestamps) for the surviving bins.
    """
    rows = []
    bins_per_day = int(24 / stride_hours)
    for d in range(days):
        for b in range(bins_per_day):
            t = pd.Timestamp("2024-01-01") + pd.Timedelta(
                hours=stride_hours * (bins_per_day * d + b)
            )
            if keep(t):
                rows.append((t, 10.0 + 5.0 * np.sin(2 * np.pi * t.hour / 24.0)))
    frame = pd.DataFrame(rows, columns=["timestamp", "value"])
    return frame["value"].values, frame["timestamp"].values


class TestPeriodicityWithGappyCoverage:
    """Sparse coverage must not contract the reported period (#718).

    The kinematic cycle-detection path fed ``analyze_periodicity`` only the bins
    where observations existed. That series' index no longer tracks elapsed time,
    so the FFT reported a period shortened by the coverage factor — and reported
    it as significant. Duty-cycled and daylight-only coverage is normal for AIS
    and sensor feeds, so this was a likely-in-production wrong answer rather than
    an edge case.
    """

    def test_a_daily_cycle_seen_only_by_day_is_still_reported_as_daily(self):
        """The ticket's case: 06:00-18:00 coverage of a 24h rhythm.

        Reported 12.0h at p=0.005 before the fix — exactly the four surviving
        bins per day times the 3h stride.
        """
        values, times = _daily_cycle(lambda t: 6 <= t.hour < 18)

        result = analyze_periodicity(values, stride_hours=3.0, sample_times=times)

        assert result["estimator"] == "lomb_scargle"
        assert result["dominant_period"]["period_hours"] == pytest.approx(
            24.0, rel=0.05
        )

    def test_without_the_times_the_same_series_is_still_wrong(self):
        """Pins *why* the parameter is needed, not just that it works.

        Omitting ``sample_times`` cannot be made safe — the gaps are unknowable
        from the values alone — so this documents the failure that remains
        available to a caller who does not pass them.
        """
        values, _ = _daily_cycle(lambda t: 6 <= t.hour < 18)

        result = analyze_periodicity(values, stride_hours=3.0)

        assert result["estimator"] == "fft"
        assert result["dominant_period"]["period_hours"] == pytest.approx(12.0)

    def test_a_regularly_thinned_series_is_not_read_as_its_alias(self):
        """Every other bin: a real 6h spacing, where 8h is an alias of 24h.

        Caught while choosing the frequency grid. Evaluating up to the *nominal*
        stride's Nyquist limit rather than the observed spacing's let the 8h alias
        outrank the true 24h cycle.
        """
        values, times = _daily_cycle(lambda t: (t.hour // 3) % 2 == 0)

        result = analyze_periodicity(values, stride_hours=3.0, sample_times=times)

        assert result["dominant_period"]["period_hours"] == pytest.approx(
            24.0, rel=0.05
        )

    def test_weekday_only_coverage_recovers_the_daily_cycle(self):
        values, times = _daily_cycle(lambda t: t.dayofweek < 5)

        result = analyze_periodicity(values, stride_hours=3.0, sample_times=times)

        assert result["dominant_period"]["period_hours"] == pytest.approx(
            24.0, rel=0.05
        )

    def test_one_observation_per_day_reports_nothing_rather_than_a_period(self):
        """Sampling at a single phase identifies no cycle at all.

        The Lomb-Scargle model fits ``a*cos + b*sin + c``, so a candidate whose
        samples occupy fewer than three phases is fitted exactly whatever the data
        holds; its power would otherwise outrank every genuine cycle.
        """
        values, times = _daily_cycle(lambda t: t.hour == 6)

        result = analyze_periodicity(values, stride_hours=3.0, sample_times=times)

        assert result["n_periods"] == 0
        assert result["dominant_period"] is None

    def test_an_unresolvable_alias_is_disclosed_not_hidden(self):
        """Observations inside a 6h daily window fit 24h and its 8h alias equally.

        No estimator can separate them, so the honest output is to say so.
        ``alias_ambiguity`` near 1 means the reported period is one of several
        candidates the sampling cannot distinguish; near 0 it is well resolved.
        """
        cramped, cramped_times = _daily_cycle(lambda t: 9 <= t.hour < 15)
        spread, spread_times = _daily_cycle(lambda t: (t.hour // 3) % 2 == 0)

        cramped_result = analyze_periodicity(
            cramped, stride_hours=3.0, sample_times=cramped_times
        )
        spread_result = analyze_periodicity(
            spread, stride_hours=3.0, sample_times=spread_times
        )

        assert cramped_result["alias_ambiguity"] > 0.9
        assert spread_result["alias_ambiguity"] < 0.5

    def test_coverage_is_reported_so_the_caller_can_judge_the_answer(self):
        values, times = _daily_cycle(lambda t: 6 <= t.hour < 18)

        result = analyze_periodicity(values, stride_hours=3.0, sample_times=times)

        assert result["coverage"] == pytest.approx(0.5, abs=0.05)

    def test_a_complete_series_takes_the_fft_path_unchanged(self):
        """Supplying times must not perturb data that never had gaps."""
        values, times = _daily_cycle(lambda t: True)

        without = analyze_periodicity(values, stride_hours=3.0)
        with_times = analyze_periodicity(values, stride_hours=3.0, sample_times=times)

        assert without["estimator"] == with_times["estimator"] == "fft"
        assert without["coverage"] == with_times["coverage"] == 1.0
        assert without["dominant_period"] == with_times["dominant_period"]

    def test_misaligned_times_are_rejected(self):
        values, times = _daily_cycle(lambda t: True)

        with pytest.raises(ValueError, match="must align with values"):
            analyze_periodicity(values, stride_hours=3.0, sample_times=times[:-3])

    def test_float_hours_are_accepted_as_well_as_timestamps(self):
        """Callers holding elapsed hours should not have to build timestamps."""
        values, times = _daily_cycle(lambda t: 6 <= t.hour < 18)
        hours = (times - times.min()) / np.timedelta64(1, "h")

        from_stamps = analyze_periodicity(values, stride_hours=3.0, sample_times=times)
        from_hours = analyze_periodicity(
            values, stride_hours=3.0, sample_times=hours.astype(float)
        )

        assert from_hours["dominant_period"] == from_stamps["dominant_period"]


class TestRegularGridCoverage:
    """The gap measurement both cycle-detection paths share (#718)."""

    def test_a_complete_series_is_fully_covered(self):
        times = pd.date_range("2024-01-01", periods=10, freq="3h").values

        n_grid, coverage = regular_grid_coverage(times, 3.0)

        assert (n_grid, coverage) == (10, 1.0)

    def test_a_half_observed_series_reports_half_coverage(self):
        times = pd.date_range("2024-01-01", periods=10, freq="6h").values

        n_grid, coverage = regular_grid_coverage(times, 3.0)

        # 10 observations spanning 54 hours, which is 19 bins of 3 hours.
        assert n_grid == 19
        assert coverage == pytest.approx(10 / 19)

    def test_a_single_observation_has_no_gap_structure(self):
        times = pd.date_range("2024-01-01", periods=1, freq="3h").values

        assert regular_grid_coverage(times, 3.0) == (1, 1.0)

    def test_a_non_positive_stride_is_rejected(self):
        times = pd.date_range("2024-01-01", periods=4, freq="3h").values

        with pytest.raises(ValueError, match="stride_hours must be positive"):
            regular_grid_coverage(times, 0.0)


class TestPeriodicityPvalueAlignment:
    """Each period must carry its own p-value (#726).

    The frame was sorted by power and the permutation p-values, computed in
    frequency-bin order, were then assigned positionally. Low bins are long
    periods, so frequency order is longest-first while the frame is
    strongest-first: whenever the two disagree — the normal case — every period
    received another period's p-value. A caller filtering on ``pvalue < 0.05``
    then discarded dominant real cycles and kept weak artefacts.
    """

    def test_the_dominant_component_gets_the_smaller_pvalue(self):
        """The ticket's case: a weak 48h against a dominant 12h.

        Reported 12h at 0.045 and 48h at 0.005 before the fix — the floor
        ``1/(n+1)``, meaning "never exceeded in any permutation", went to the
        component with 2% of the power.
        """
        t = np.arange(240) * 1.0
        values = 1.0 * np.sin(2 * np.pi * t / 48.0) + 6.0 * np.sin(2 * np.pi * t / 12.0)

        periods = analyze_periodicity(values, stride_hours=1.0, n_permutations=199)[
            "periods"
        ]

        dominant = periods.iloc[0]
        weak = periods.iloc[1]
        assert dominant.period_hours == pytest.approx(12.0)
        assert dominant.power_fraction > weak.power_fraction
        assert dominant.pvalue < weak.pvalue

    @pytest.mark.parametrize(("min_period", "max_period"), [(40.0, 56.0), (10.0, 14.0)])
    def test_a_periods_pvalue_does_not_depend_on_what_else_was_in_band(
        self, min_period: float, max_period: float
    ):
        """AC 2, tested as an invariant rather than by inspecting magnitudes.

        The p-value counts permutations exceeding the observed *raw* power at one
        frequency, which does not depend on which other frequencies were reported.
        So narrowing the band to isolate a single component — where only one row
        exists and misassignment is impossible — must reproduce exactly the
        p-value that component carries in the full result.

        This is what catches misassignment by identity. Comparing p-value
        magnitudes across rows does not always: when two components are both
        strong enough never to be exceeded, they share the floor and a swap
        between them is invisible.
        """
        t = np.arange(240) * 1.0
        values = 1.0 * np.sin(2 * np.pi * t / 48.0) + 6.0 * np.sin(2 * np.pi * t / 12.0)

        full = analyze_periodicity(values, stride_hours=1.0, n_permutations=199)[
            "periods"
        ]
        isolated = analyze_periodicity(
            values,
            stride_hours=1.0,
            n_permutations=199,
            min_period_hours=min_period,
            max_period_hours=max_period,
        )["periods"]

        alone = isolated.iloc[0]
        in_full = full[np.isclose(full["period_hours"], alone.period_hours)].iloc[0]
        assert in_full.pvalue == alone.pvalue

    def test_the_lomb_scargle_path_aligns_them_too(self):
        """The gapped path attaches p-values before sorting, and must keep doing so."""
        t = np.arange(480) * 1.0
        values = 1.0 * np.sin(2 * np.pi * t / 48.0) + 6.0 * np.sin(2 * np.pi * t / 12.0)
        keep = (t % 24) < 16

        result = analyze_periodicity(
            values[keep], stride_hours=1.0, sample_times=t[keep], n_permutations=199
        )

        assert result["estimator"] == "lomb_scargle"
        deltas = result["periods"]["pvalue"].diff().dropna()
        assert (deltas >= -1e-12).all()

    def test_disabling_the_test_leaves_every_pvalue_nan(self):
        """The alignment fix must not disturb the no-permutation path."""
        t = np.arange(240) * 1.0
        values = 1.0 * np.sin(2 * np.pi * t / 48.0) + 6.0 * np.sin(2 * np.pi * t / 12.0)

        periods = analyze_periodicity(values, stride_hours=1.0, n_permutations=0)[
            "periods"
        ]

        assert periods["pvalue"].isna().all()

    def test_the_cell_aggregator_carries_aligned_pvalues(self):
        """AC 4: the aggregation over cells consumes these p-values.

        ``detect_cell_cycles`` collects each cell's rows and reports
        ``median_pvalue`` per period bin, so a misassignment reached the tool
        output. ``analyze_cell_periodicity`` drops ``pvalue`` entirely and was
        never affected.
        """
        from fangorn.roots.geospatial.science.cells import detect_cell_cycles

        rows = []
        for cell in ("cell_a", "cell_b"):
            for i in range(240):
                t = pd.Timestamp("2024-01-01") + pd.Timedelta(hours=i)
                count = (
                    10.0
                    + 1.0 * np.sin(2 * np.pi * i / 48.0)
                    + 6.0 * np.sin(2 * np.pi * i / 12.0)
                )
                rows.append((cell, t, count))
        counts = pd.DataFrame(rows, columns=["h3_cell", "timestamp", "entity_count"])

        result = detect_cell_cycles(counts, stride_hours=1.0, min_points=50)

        by_power = sorted(
            result["periods"], key=lambda p: p["max_power_fraction"], reverse=True
        )
        assert by_power[0]["period_hours"] == pytest.approx(12.0, rel=0.2)
        assert by_power[0]["median_pvalue"] <= by_power[-1]["median_pvalue"]
