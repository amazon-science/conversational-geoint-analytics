"""Tests for aggregate pattern scoring and per-cell dwell analysis.

Covers ``fangorn.roots.geospatial.science.scoring.patterns.score_pattern`` (its measure dispatch,
cell filtering and historical ranking) and
``fangorn.roots.geospatial.science.movement.dwell.cell_dwell`` (span construction from entity/cell
changes and time gaps).

The frames are built so that every rolling-window mean and every span duration
is an exact number, letting the assertions pin analytic values instead of
ranges.
"""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.movement.dwell import cell_dwell
from fangorn.roots.geospatial.science.scoring.patterns import score_pattern

# A 6-hour query window covering the last quarter of a 24-hour history.
WINDOW_START = "2024-01-01 18:00"
WINDOW_END = "2024-01-02 00:00"


def _hourly_counts(counts: list[int], cell: str = "cell_a") -> pd.DataFrame:
    """Build a compute_cell_counts-shaped frame with one row per hour.

    Args:
        counts: Entity count for each successive hour from 2024-01-01T00:00.
        cell: H3 cell id assigned to every row.

    Returns:
        DataFrame with h3_cell, timestamp and entity_count columns.
    """
    return pd.DataFrame({
        "h3_cell": [cell] * len(counts),
        "timestamp": pd.date_range("2024-01-01", periods=len(counts), freq="1h"),
        "entity_count": counts,
    })


def _kinematics_frame(
    cells: list[str],
    hours: list[int],
    median_speed: list[float],
    bearing_r: list[float],
    bearing_r2: list[float],
) -> pd.DataFrame:
    """Build a compute_cell_kinematics-shaped frame from parallel columns.

    Args:
        cells: H3 cell id per row.
        hours: Hour offset from 2024-01-01T00:00 per row.
        median_speed: Median speed per row.
        bearing_r: First-order bearing concentration per row.
        bearing_r2: Second-order (bidirectional) concentration per row.

    Returns:
        DataFrame with timestamp, h3_cell and the three kinematic columns.
    """
    base = pd.Timestamp("2024-01-01")
    return pd.DataFrame({
        "h3_cell": cells,
        "timestamp": [base + pd.Timedelta(hours=h) for h in hours],
        "median_speed": median_speed,
        "bearing_R": bearing_r,
        "bearing_R2": bearing_r2,
    })


def _two_cell_kinematics() -> pd.DataFrame:
    """Build 24 hourly bins with two cells each.

    Hours 0-17 hold speeds 10 and 20 per bin (mean 15, IQR 5); hours 18-23 hold
    speeds 1 and 1 (mean 1, IQR 0). Bearing columns are constant and distinct so
    the measure-to-column mapping is observable.

    Returns:
        Kinematics frame with 48 rows.
    """
    cells: list[str] = []
    hours: list[int] = []
    speeds: list[float] = []
    for hour in range(24):
        cells += ["cell_a", "cell_b"]
        hours += [hour, hour]
        speeds += [10.0, 20.0] if hour < 18 else [1.0, 1.0]
    n = len(cells)
    return _kinematics_frame(cells, hours, speeds, [0.9] * n, [0.2] * n)


def _observations(rows: list[tuple[str, str, float, float, float]]) -> pd.DataFrame:
    """Build an observation frame for cell_dwell.

    Args:
        rows: Tuples of (entity_id, h3_cell, hour_offset, lat, lon) where the
            hour offset is measured from 2024-01-01T00:00.

    Returns:
        DataFrame with ENTITY_ID, h3_cell, TIMESTAMP, LAT and LON columns.
    """
    base = pd.Timestamp("2024-01-01")
    return pd.DataFrame({
        "ENTITY_ID": [r[0] for r in rows],
        "h3_cell": [r[1] for r in rows],
        "TIMESTAMP": [base + pd.Timedelta(hours=r[2]) for r in rows],
        "LAT": [r[3] for r in rows],
        "LON": [r[4] for r in rows],
    })


# Two cells for one entity: cell_1 holds two spans (2h and 4h) split by a 6-hour
# gap, cell_2 holds a single 1-hour span. Used with gap_hours=5.0.
_TWO_SPAN_ROWS: list[tuple[str, str, float, float, float]] = [
    ("v1", "cell_1", 0.0, 55.0, 11.0),
    ("v1", "cell_1", 2.0, 55.0, 11.0),
    ("v1", "cell_1", 8.0, 55.4, 11.2),
    ("v1", "cell_1", 12.0, 55.6, 11.4),
    ("v1", "cell_2", 13.0, 56.0, 12.0),
    ("v1", "cell_2", 14.0, 56.0, 12.0),
]


class TestScorePatternDispatch:
    def test_activity_measure_without_counts_frame_reports_required_input(self):
        """The activity measure cannot run without compute_cell_counts output."""
        result = score_pattern(
            window_start=WINDOW_START, window_end=WINDOW_END, measure="activity"
        )
        assert result["error"] == "cell_counts_df required for activity measure"

    @pytest.mark.parametrize(
        "measure",
        [
            "speed_median",
            "speed_spread",
            "bearing_concentration",
            "bearing_bidirectional",
        ],
    )
    def test_kinematic_measures_without_kinematics_frame_report_required_input(
        self, measure: str
    ):
        """Every kinematic measure needs compute_cell_kinematics output."""
        result = score_pattern(
            window_start=WINDOW_START, window_end=WINDOW_END, measure=measure
        )
        assert result["error"] == "cell_kinematics_df required for kinematic measures"

    def test_kinematic_frame_does_not_satisfy_the_activity_measure(self):
        """Supplying the wrong frame for the measure is still reported as missing."""
        result = score_pattern(
            cell_kinematics_df=_two_cell_kinematics(),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
        )
        assert "error" in result


class TestScoreActivity:
    def test_window_above_all_history_ranks_at_the_top_percentile(self):
        """A 10x activity spike in the query window outranks every past window."""
        counts = [1] * 18 + [10] * 6
        result = score_pattern(
            cell_counts_df=_hourly_counts(counts),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
        )
        assert result["measure"] == "mean_entity_count"
        assert result["window_value"] == 10.0
        assert result["percentile"] == 100.0
        # History is the three complete 6-hour bins before the window.
        assert result["n_historical_windows"] == 3
        assert result["historical_median"] == 1.0
        assert result["historical_p5"] == 1.0
        assert result["historical_p95"] == 1.0

    def test_window_below_all_history_ranks_at_the_bottom_percentile(self):
        """A 10x activity drop in the query window falls under all past windows."""
        counts = [10] * 18 + [1] * 6
        result = score_pattern(
            cell_counts_df=_hourly_counts(counts),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
        )
        assert result["window_value"] == 1.0
        assert result["percentile"] == 0.0
        assert result["historical_median"] == 10.0

    def test_window_matching_all_history_ranks_at_the_midpoint(self):
        """An utterly ordinary window scores 50, not 0.

        ``_rank`` used left insertion, so a window equal to every historical
        window landed at percentile 0.0 — reading as "unprecedented low" on the
        tool's own interpretation scale (#725). That matters because this
        percentile is what deviation alerting thresholds against: the flattest
        possible history would have fired a suppression alert. Ties now take the
        midrank, as in scipy's ``percentileofscore(kind="mean")``.
        """
        result = score_pattern(
            cell_counts_df=_hourly_counts([5] * 24),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
        )
        assert result["window_value"] == 5.0
        assert result["historical_median"] == 5.0
        assert result["percentile"] == 50.0

    def test_cell_filter_restricts_the_aggregate_to_the_listed_cells(self):
        """Summing one of two equally busy cells halves the window value."""
        both = pd.concat(
            [_hourly_counts([5] * 24, "cell_a"), _hourly_counts([5] * 24, "cell_b")],
            ignore_index=True,
        )
        unfiltered = score_pattern(
            cell_counts_df=both,
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
        )
        filtered = score_pattern(
            cell_counts_df=both,
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
            cells=["cell_a"],
        )
        assert unfiltered["window_value"] == 10.0
        assert filtered["window_value"] == 5.0
        assert filtered["historical_median"] == 5.0

    def test_cell_filter_matching_nothing_reports_insufficient_history(self):
        """Filtering every row away leaves no historical windows to rank against."""
        result = score_pattern(
            cell_counts_df=_hourly_counts([5] * 24),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
            cells=["cell_that_is_absent"],
        )
        assert result["error"] == "Insufficient historical data"

    def test_percentile_stays_within_zero_and_one_hundred(self):
        """The percentile is a rank fraction, so it is bounded by 0 and 100."""
        rng = np.random.default_rng(42)
        result = score_pattern(
            cell_counts_df=_hourly_counts(list(rng.poisson(5, 240))),
            window_start="2024-01-09 00:00",
            window_end="2024-01-09 06:00",
            measure="activity",
        )
        assert 0.0 <= result["percentile"] <= 100.0
        assert result["n_historical_windows"] > 0

    def test_window_outside_the_data_range_scores_a_zero_value(self):
        """A query window with no observations contributes no activity."""
        result = score_pattern(
            cell_counts_df=_hourly_counts([5] * 24),
            window_start="2025-06-01 00:00",
            window_end="2025-06-01 06:00",
            measure="activity",
        )
        assert result["window_value"] == 0.0
        assert result["percentile"] == 0.0

    def test_historical_bins_with_no_observations_are_omitted(self):
        """Rolling windows spanning a data gap contribute no historical value."""
        base = pd.Timestamp("2024-01-01")
        hours = list(range(6)) + list(range(18, 24))
        frame = pd.DataFrame({
            "h3_cell": ["cell_a"] * len(hours),
            "timestamp": [base + pd.Timedelta(hours=h) for h in hours],
            "entity_count": [1] * 6 + [10] * 6,
        })

        result = score_pattern(
            cell_counts_df=frame,
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="activity",
        )

        # Bins are [00,06), [06,12), [12,18); only the first holds observations.
        assert result["n_historical_windows"] == 1
        assert result["historical_median"] == 1.0
        assert result["window_value"] == 10.0
        assert result["percentile"] == 100.0


class TestScoreKinematic:
    def test_speed_median_averages_cell_medians_per_time_bin(self):
        """The window value is the mean of per-cell median speeds in that bin."""
        result = score_pattern(
            cell_kinematics_df=_two_cell_kinematics(),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="speed_median",
        )
        assert result["measure"] == "speed_median"
        assert result["window_value"] == 1.0
        # Historical bins each average speeds 10 and 20.
        assert result["historical_median"] == 15.0
        assert result["percentile"] == 0.0
        assert result["n_historical_windows"] == 3

    def test_speed_spread_reports_the_interquartile_range_across_cells(self):
        """Spread collapses to 0 when both cells report the same speed."""
        result = score_pattern(
            cell_kinematics_df=_two_cell_kinematics(),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="speed_spread",
        )
        assert result["measure"] == "speed_spread"
        # Window bins hold speeds (1, 1) -> IQR 0; history holds (10, 20) -> IQR 5.
        assert result["window_value"] == 0.0
        assert result["historical_median"] == 5.0

    def test_speed_spread_of_a_single_cell_per_bin_is_zero(self):
        """One observation per time bin has no interquartile range to measure."""
        hours = list(range(24))
        n = len(hours)
        frame = _kinematics_frame(
            ["cell_a"] * n,
            hours,
            [float(10 + h) for h in hours],
            [0.5] * n,
            [0.5] * n,
        )
        result = score_pattern(
            cell_kinematics_df=frame,
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="speed_spread",
        )
        assert result["window_value"] == 0.0
        assert result["historical_median"] == 0.0

    def test_bearing_measures_read_their_own_concentration_columns(self):
        """bearing_concentration reads bearing_R; bearing_bidirectional reads R2."""
        frame = _two_cell_kinematics()
        first_order = score_pattern(
            cell_kinematics_df=frame,
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="bearing_concentration",
        )
        second_order = score_pattern(
            cell_kinematics_df=frame,
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="bearing_bidirectional",
        )
        assert first_order["measure"] == "bearing_concentration"
        assert first_order["window_value"] == 0.9
        assert second_order["measure"] == "bearing_bidirectional"
        assert second_order["window_value"] == 0.2
        for result in (first_order, second_order):
            assert 0.0 <= result["window_value"] <= 1.0

    def test_kinematic_cell_filter_selects_the_listed_cell_only(self):
        """Restricting to the slow cell drops the fast cell from the mean."""
        result = score_pattern(
            cell_kinematics_df=_two_cell_kinematics(),
            window_start="2024-01-01 00:00",
            window_end="2024-01-01 06:00",
            measure="speed_median",
            cells=["cell_a"],
        )
        # cell_a alone reports 10.0 in every historical bin, not the 15.0 mean.
        assert result["window_value"] == 10.0

    def test_kinematic_cell_filter_matching_nothing_reports_insufficient_history(self):
        """An empty filtered frame yields no rolling windows to rank against."""
        result = score_pattern(
            cell_kinematics_df=_two_cell_kinematics(),
            window_start=WINDOW_START,
            window_end=WINDOW_END,
            measure="speed_median",
            cells=["cell_that_is_absent"],
        )
        assert result["error"] == "Insufficient historical data"


class TestCellDwell:
    def test_spans_split_at_gaps_and_cell_changes(self):
        """A gap beyond the threshold and a cell change each start a new span."""
        results = cell_dwell(_observations(_TWO_SPAN_ROWS), gap_hours=5.0)

        assert [r["h3_cell"] for r in results] == ["cell_1", "cell_2"]
        first, second = results
        # cell_1: spans of 2h and 4h -> median 3h across 2 spans.
        assert first["n_spans"] == 2
        np.testing.assert_allclose(first["median_dwell_hours"], 3.0, rtol=1e-12)
        # cell_2: one 1-hour span.
        assert second["n_spans"] == 1
        np.testing.assert_allclose(second["median_dwell_hours"], 1.0, rtol=1e-12)

    def test_span_centroid_averages_the_per_span_means(self):
        """Reported lat/lon is the mean of each span's mean position."""
        results = cell_dwell(_observations(_TWO_SPAN_ROWS), gap_hours=5.0)

        first = results[0]
        # Span means are (55.0, 11.0) and (55.5, 11.3).
        np.testing.assert_allclose(first["lat"], 55.25, rtol=1e-12)
        np.testing.assert_allclose(first["lon"], 11.15, rtol=1e-12)

    def test_raising_gap_hours_merges_spans_into_one_longer_stay(self):
        """A threshold above the 6-hour gap yields a single 12-hour span."""
        merged = cell_dwell(_observations(_TWO_SPAN_ROWS), gap_hours=10.0)

        by_cell = {r["h3_cell"]: r for r in merged}
        assert by_cell["cell_1"]["n_spans"] == 1
        np.testing.assert_allclose(
            by_cell["cell_1"]["median_dwell_hours"], 12.0, rtol=1e-12
        )
        # The cell change still separates cell_2 regardless of the gap threshold.
        assert by_cell["cell_2"]["n_spans"] == 1

    def test_results_are_ordered_by_descending_median_dwell(self):
        """Cells are ranked by median dwell, longest first."""
        rows = [
            ("v1", "cell_1", 0.0, 55.0, 11.0),
            ("v1", "cell_1", 1.0, 55.0, 11.0),
            ("v1", "cell_2", 2.0, 55.1, 11.1),
            ("v1", "cell_2", 5.0, 55.1, 11.1),
            ("v1", "cell_3", 6.0, 55.2, 11.2),
            ("v1", "cell_3", 12.0, 55.2, 11.2),
        ]
        results = cell_dwell(_observations(rows), gap_hours=10.0)

        medians = [r["median_dwell_hours"] for r in results]
        assert medians == sorted(medians, reverse=True)
        np.testing.assert_allclose(medians, [6.0, 3.0, 1.0], rtol=1e-12)

    def test_top_n_keeps_only_the_longest_dwelling_cells(self):
        """top_n truncates the ranking without reordering it."""
        rows = [
            ("v1", "cell_1", 0.0, 55.0, 11.0),
            ("v1", "cell_1", 1.0, 55.0, 11.0),
            ("v1", "cell_2", 2.0, 55.1, 11.1),
            ("v1", "cell_2", 5.0, 55.1, 11.1),
            ("v1", "cell_3", 6.0, 55.2, 11.2),
            ("v1", "cell_3", 12.0, 55.2, 11.2),
        ]
        results = cell_dwell(_observations(rows), gap_hours=10.0, top_n=2)

        assert [r["h3_cell"] for r in results] == ["cell_3", "cell_2"]

    def test_profile_is_absent_when_a_cell_has_too_few_spans(self):
        """dwell_profile needs 10 samples, so a 2-span cell reports no profile."""
        results = cell_dwell(_observations(_TWO_SPAN_ROWS), gap_hours=5.0)

        assert all(r["profile"] is None for r in results)

    def test_profile_summarises_dwell_distribution_once_enough_spans_exist(self):
        """Twelve one-entity-per-span stays produce a full log-space KDE profile."""
        durations = [1.0 + 0.5 * i for i in range(12)]
        rows: list[tuple[str, str, float, float, float]] = []
        start = 0.0
        for i, duration in enumerate(durations):
            entity = f"v{i:02d}"
            rows.append((entity, "cell_1", start, 55.0, 11.0))
            rows.append((entity, "cell_1", start + duration, 55.0, 11.0))
            start += duration + 1.0

        results = cell_dwell(_observations(rows), gap_hours=100.0)

        assert len(results) == 1
        cell = results[0]
        assert cell["n_spans"] == 12
        expected_median = float(np.median(durations))
        np.testing.assert_allclose(
            cell["median_dwell_hours"], expected_median, rtol=1e-12
        )
        profile = cell["profile"]
        assert profile is not None
        assert profile["n_samples"] == 12
        np.testing.assert_allclose(profile["median_hours"], expected_median, rtol=1e-12)
        assert profile["p25_hours"] <= profile["median_hours"] <= profile["p75_hours"]
        assert profile["p75_hours"] <= profile["p95_hours"]
        assert profile["n_modes"] == len(profile["modes"])
        lo = float(np.percentile(durations, 0.5))
        hi = float(np.percentile(durations, 99.5))
        for mode in profile["modes"]:
            assert lo <= mode["value"] <= hi
            assert 0.0 < mode["ratio_to_peak"] <= 1.0

    def test_lowercase_columns_resolve_against_the_uppercase_defaults(self):
        """resolve_col bridges case differences from lowercasing data sources."""
        upper = _observations(_TWO_SPAN_ROWS)
        lower = upper.rename(
            columns={"ENTITY_ID": "entity_id", "TIMESTAMP": "timestamp", "LAT": "lat"}
        )

        from_upper = cell_dwell(upper, gap_hours=5.0)
        from_lower = cell_dwell(lower, gap_hours=5.0)

        assert [r["h3_cell"] for r in from_lower] == [r["h3_cell"] for r in from_upper]
        np.testing.assert_allclose(
            [r["median_dwell_hours"] for r in from_lower],
            [r["median_dwell_hours"] for r in from_upper],
            rtol=1e-12,
        )

    def test_absent_cell_column_names_the_missing_role(self):
        """A wrong h3 column name fails with an actionable KeyError."""
        df = _observations(_TWO_SPAN_ROWS).rename(columns={"h3_cell": "hex_id"})

        with pytest.raises(KeyError, match="h3_cell"):
            cell_dwell(df, gap_hours=5.0)

    def test_string_timestamps_parse_without_mutating_the_input_frame(self):
        """The caller's frame keeps its original dtypes; parsing happens on a copy."""
        df = _observations(_TWO_SPAN_ROWS)
        df["TIMESTAMP"] = df["TIMESTAMP"].dt.strftime("%Y-%m-%dT%H:%M:%S")
        original = df.copy()

        results = cell_dwell(df, gap_hours=5.0)

        np.testing.assert_allclose(results[0]["median_dwell_hours"], 3.0, rtol=1e-12)
        pd.testing.assert_frame_equal(df, original)
