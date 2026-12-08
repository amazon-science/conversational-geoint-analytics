"""Reversal-of-travel-direction detection (#760).

``compute_cell_axial_reversal`` answers "does traffic here periodically turn
round?". The assertions below are the ones that distinguish it from the three
things it is easily confused with:

- a *wobble* across due north, which a plain FFT of the mean bearing scores as
  strongly as a genuine reversal because the numbers jump 340 degrees;
- *organisation*, which ``bearing_R`` and ``bearing_R2`` measure and which is
  unchanged by a reversal;
- a *turn*, where the heading changes without the along-corridor component
  changing sign.

Design and measurements: ``docs/cycle_detection.md``.
"""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.cells import compute_cell_axial_reversal
from fangorn.roots.geospatial.science.signal import analyze_periodicity

STRIDE_HOURS = 3.0
BINS_PER_HALF_CYCLE = 2  # 6h one way, 6h the other -> a 12h period


def observations(
    headings_per_bin: list[float | None],
    n_per_bin: int = 40,
    jitter_deg: float = 8.0,
    cell: str = "cell-a",
    seed: int = 0,
) -> pd.DataFrame:
    """One cell's observations, each time bin centred on a given heading.

    ``None`` marks a bin whose traffic has no direction at all (uniform
    headings), which is how an anchorage rather than a corridor looks.
    """
    rng = np.random.default_rng(seed)
    rows = []
    start = pd.Timestamp("2024-01-01")
    for index, heading in enumerate(headings_per_bin):
        if heading is None:
            bearings = rng.uniform(0.0, 360.0, n_per_bin)
        else:
            bearings = rng.normal(heading, jitter_deg, n_per_bin) % 360.0
        stamp = start + pd.Timedelta(hours=index * STRIDE_HOURS)
        for bearing in bearings:
            rows.append({"h3_cell": cell, "TIMESTAMP": stamp, "COURSE": bearing})
    return pd.DataFrame(rows)


def alternating(first: float, second: float, days: int = 8) -> list[float]:
    """Headings that flip every half cycle, giving a 12h period."""
    one_cycle = [first] * BINS_PER_HALF_CYCLE + [second] * BINS_PER_HALF_CYCLE
    return one_cycle * (days * 4)


def detected_period(result: dict) -> tuple[float, float] | None:
    """Run the periodogram over the projection, as the tool does."""
    series = result["series"]
    if series.empty:
        return None
    found = analyze_periodicity(
        series["axial_projection"].values.astype(float),
        stride_hours=STRIDE_HOURS,
        sample_times=series["timestamp"].values,
    )
    if found["n_periods"] == 0:
        return None
    top = found["periods"].iloc[0]
    return float(top.period_hours), float(top.power_fraction)


class TestReversalIsDetected:
    def test_a_tidal_reversal_reports_its_period(self):
        """Six hours one way and six the other is a 12h cycle."""
        result = compute_cell_axial_reversal(observations(alternating(0.0, 180.0)))

        assert result["n_cells_scored"] == 1
        period, power = detected_period(result)
        assert period == pytest.approx(12.0, abs=0.5)
        assert power > 0.9

    def test_a_full_about_turn_scores_near_maximum_amplitude(self):
        """Amplitude is the completeness of the turn: 1.0 is a full reversal."""
        result = compute_cell_axial_reversal(observations(alternating(0.0, 180.0)))

        assert result["cells"].iloc[0]["amplitude"] > 0.95

    def test_the_projection_spans_both_signs(self):
        """The series must run positive one way along the corridor and negative
        the other — that sign change is what makes a reversal visible."""
        series = compute_cell_axial_reversal(observations(alternating(0.0, 180.0)))[
            "series"
        ]

        assert series["axial_projection"].min() < -0.9
        assert series["axial_projection"].max() > 0.9

    def test_the_axis_recovers_the_corridor_line(self):
        """North-south traffic lies on the 0/180 line, reported mod 180."""
        cells = compute_cell_axial_reversal(observations(alternating(0.0, 180.0)))[
            "cells"
        ]
        axis = float(cells.iloc[0]["axis_deg"])

        assert min(axis, 180.0 - axis) < 5.0

    def test_an_east_west_corridor_is_found_the_same_way(self):
        """Nothing about the method is special to north, so a corridor at 90/270
        must behave identically — the seam at 0/360 is not involved."""
        result = compute_cell_axial_reversal(observations(alternating(90.0, 270.0)))

        assert result["n_cells_scored"] == 1
        period, power = detected_period(result)
        assert period == pytest.approx(12.0, abs=0.5)
        assert power > 0.9
        assert float(result["cells"].iloc[0]["axis_deg"]) == pytest.approx(90, abs=5)


class TestLookalikesAreRejected:
    def test_a_wobble_across_north_is_not_a_reversal(self):
        """350 <-> 10 is a 20 degree change, and the case a plain FFT of
        ``mean_bearing`` scores at power 1.00 because the numbers jump 340."""
        result = compute_cell_axial_reversal(observations(alternating(350.0, 10.0)))

        assert result["n_cells_scored"] == 0
        assert result["n_cells_without_reversal"] == 1
        assert result["cells"].iloc[0]["amplitude"] < 0.1

    def test_a_plain_fft_of_the_mean_bearing_would_be_fooled(self):
        """Pin the reason the projection exists, not just its effect.

        If this ever stops holding, the naive series became safe and the
        projection's justification needs revisiting — so assert the failure
        directly rather than describing it in a comment.
        """
        wobble = observations(alternating(350.0, 10.0))
        rad = np.deg2rad(wobble["COURSE"].values)
        binned = (
            wobble
            .assign(c=np.cos(rad), s=np.sin(rad))
            .groupby("TIMESTAMP")
            .agg(c=("c", "mean"), s=("s", "mean"))
        )
        mean_bearing = np.rad2deg(np.arctan2(binned.s, binned.c)) % 360

        naive = analyze_periodicity(mean_bearing.values, stride_hours=STRIDE_HOURS)

        assert naive["n_periods"] > 0, "the naive FFT finds a cycle in a 20deg wobble"
        assert float(naive["periods"].iloc[0].power_fraction) > 0.9

    def test_steady_one_way_traffic_has_no_reversal(self):
        result = compute_cell_axial_reversal(observations([90.0] * 64))

        assert result["n_cells_scored"] == 0
        assert result["n_cells_without_reversal"] == 1

    def test_undirected_traffic_is_reported_separately_from_no_reversal(self):
        """An anchorage has nothing to reverse. Distinguishing the two reasons is
        what makes a nil result readable rather than ambiguous.
        """
        result = compute_cell_axial_reversal(observations([None] * 64))

        assert result["n_cells_scored"] == 0
        assert result["n_cells_undirected"] == 1
        assert result["n_cells_without_reversal"] == 0

    def test_perpendicular_alternation_is_excluded_not_scored(self):
        """At exactly 90 degrees the doubled angles cancel, so the axis is
        arbitrary and the projection is jitter on it. Its ``power_fraction``
        still reads ~0.96, so power cannot reject it — amplitude must.
        """
        result = compute_cell_axial_reversal(observations(alternating(0.0, 90.0)))

        assert result["n_cells_scored"] == 0
        assert result["cells"].iloc[0]["amplitude"] < 0.3


class TestTheGates:
    def test_the_coherence_gate_is_not_a_gate_on_axial_alignment(self):
        """The R2 gate #760 proposed would have discarded real reversals.

        Pooled R2 is about concentration x |cos delta|, so it approaches zero
        both for undirected traffic and for a genuine reversal near 90 degrees. A
        0 <-> 95 reversal has R2 ~0.08, indistinguishable from uniform bearings,
        yet it must be scored. Mean per-bin R1 separates them.
        """
        undirected = compute_cell_axial_reversal(observations([None] * 64))
        real = compute_cell_axial_reversal(observations(alternating(0.0, 95.0)))

        # Both have near-zero axial alignment ...
        for frame in (undirected["cells"], real["cells"]):
            rad = np.deg2rad(2 * frame["axis_deg"].values)
            assert np.isfinite(rad).all()
        # ... but only one has a direction, and only one is scored.
        assert float(undirected["cells"].iloc[0]["coherence"]) < 0.3
        assert float(real["cells"].iloc[0]["coherence"]) > 0.9
        assert undirected["n_cells_scored"] == 0
        assert real["n_cells_scored"] == 1

    @pytest.mark.parametrize("delta", [0.0, 20.0, 45.0, 70.0, 85.0])
    def test_turns_of_ninety_degrees_or_less_are_not_reversals(self, delta):
        """Below the flip the two headings sit on the same side of the axis, so
        the along-corridor component never changes sign."""
        result = compute_cell_axial_reversal(observations(alternating(0.0, delta)))

        assert result["n_cells_scored"] == 0

    @pytest.mark.parametrize("delta", [95.0, 110.0, 135.0, 160.0, 180.0])
    def test_turns_past_ninety_degrees_are_reversals(self, delta):
        result = compute_cell_axial_reversal(observations(alternating(0.0, delta)))

        assert result["n_cells_scored"] == 1

    def test_amplitude_rises_with_the_size_of_the_turn(self):
        """Monotonic above the flip, so amplitude can be read as completeness."""
        amplitudes = [
            float(
                compute_cell_axial_reversal(observations(alternating(0.0, delta)))[
                    "cells"
                ].iloc[0]["amplitude"]
            )
            for delta in (95.0, 110.0, 135.0, 160.0, 180.0)
        ]

        assert amplitudes == sorted(amplitudes)

    def test_the_gates_are_echoed_so_a_thin_result_is_readable(self):
        result = compute_cell_axial_reversal(
            observations(alternating(0.0, 180.0)),
            min_coherence=0.4,
            min_amplitude=0.7,
        )

        assert result["min_coherence"] == 0.4
        assert result["min_amplitude"] == 0.7

    def test_raising_the_amplitude_gate_excludes_a_partial_reversal(self):
        """The gate is honoured, not decorative."""
        partial = observations(alternating(0.0, 95.0))

        assert compute_cell_axial_reversal(partial)["n_cells_scored"] == 1
        strict = compute_cell_axial_reversal(partial, min_amplitude=0.9)
        assert strict["n_cells_scored"] == 0
        assert strict["n_cells_without_reversal"] == 1


class TestSignConvention:
    def test_the_detected_period_survives_a_global_sign_flip(self):
        """An axial mean is a line, so axis and axis+180 are equally valid and
        flip the whole series. Period detection must not depend on which was
        picked, because nothing chooses it.
        """
        result = compute_cell_axial_reversal(observations(alternating(0.0, 180.0)))
        projection = result["series"]["axial_projection"].values.astype(float)
        times = result["series"]["timestamp"].values

        forward = analyze_periodicity(
            projection, stride_hours=STRIDE_HOURS, sample_times=times
        )
        flipped = analyze_periodicity(
            -projection, stride_hours=STRIDE_HOURS, sample_times=times
        )

        assert float(forward["periods"].iloc[0].period_hours) == pytest.approx(
            float(flipped["periods"].iloc[0].period_hours)
        )

    def test_reversing_which_heading_comes_first_reports_the_same_period(self):
        """Starting the window on the outbound or the inbound half is arbitrary."""
        outbound = compute_cell_axial_reversal(observations(alternating(0.0, 180.0)))
        inbound = compute_cell_axial_reversal(observations(alternating(180.0, 0.0)))

        assert detected_period(outbound)[0] == pytest.approx(
            detected_period(inbound)[0], abs=0.5
        )


class TestMultipleCellsAndDegenerateInput:
    def test_each_cell_gets_its_own_axis(self):
        """A north-south strait and an east-west strait in one frame must both be
        found, which a single global axis could not do.
        """
        north_south = observations(alternating(0.0, 180.0), cell="ns")
        east_west = observations(alternating(90.0, 270.0), cell="ew", seed=1)

        result = compute_cell_axial_reversal(
            pd.concat([north_south, east_west], ignore_index=True)
        )

        assert result["n_cells"] == 2
        assert result["n_cells_scored"] == 2
        axes = result["cells"].set_index("h3_cell")["axis_deg"]
        assert min(axes["ns"], 180 - axes["ns"]) < 5
        assert axes["ew"] == pytest.approx(90, abs=5)

    def test_a_scored_and_an_unscored_cell_coexist(self):
        result = compute_cell_axial_reversal(
            pd.concat(
                [
                    observations(alternating(0.0, 180.0), cell="strait"),
                    observations([None] * 64, cell="anchorage", seed=2),
                ],
                ignore_index=True,
            )
        )

        assert result["n_cells"] == 2
        assert result["n_cells_scored"] == 1
        assert result["n_cells_undirected"] == 1
        assert set(result["series"]["h3_cell"]) == {"strait"}

    def test_an_empty_frame_returns_the_documented_shape(self):
        result = compute_cell_axial_reversal(
            pd.DataFrame({"h3_cell": [], "TIMESTAMP": [], "COURSE": []})
        )

        assert result["n_cells"] == 0
        assert result["series"].empty and result["cells"].empty
        assert list(result["series"].columns) == [
            "h3_cell",
            "timestamp",
            "axial_projection",
            "bearing_R",
            "n_obs",
        ]
        assert list(result["cells"].columns) == [
            "h3_cell",
            "axis_deg",
            "coherence",
            "amplitude",
            "n_bins",
            "scored",
        ]

    def test_non_finite_headings_are_dropped_rather_than_poisoning_the_axis(self):
        """One NaN would propagate through the cell's second-order mean and leave
        the axis undefined, silently yielding no cycle for the whole cell.
        """
        frame = observations(alternating(0.0, 180.0))
        frame.loc[frame.index[:5], "COURSE"] = np.nan
        frame.loc[frame.index[5], "COURSE"] = np.inf

        result = compute_cell_axial_reversal(frame)

        assert result["n_cells_scored"] == 1
        assert np.isfinite(result["series"]["axial_projection"]).all()
        period, _ = detected_period(result)
        assert period == pytest.approx(12.0, abs=0.5)

    def test_all_headings_non_finite_reports_no_cells(self):
        frame = observations(alternating(0.0, 180.0))
        frame["COURSE"] = np.nan

        result = compute_cell_axial_reversal(frame)

        assert result["n_cells"] == 0
        assert result["n_cells_scored"] == 0

    def test_a_single_bin_cell_is_not_scored_as_a_reversal(self):
        """One bin cannot show alternation, so amplitude is zero."""
        result = compute_cell_axial_reversal(observations([0.0]))

        assert result["n_cells_scored"] == 0
        assert float(result["cells"].iloc[0]["amplitude"]) == pytest.approx(
            0.0, abs=0.1
        )

    def test_gapped_coverage_still_reports_the_real_period(self):
        """Bins exist only where observations do, so the tool passes
        ``sample_times``; the projection must survive that path (#718).
        """
        full = observations(alternating(0.0, 180.0))
        # Drop a contiguous run of bins to open a real gap.
        stamps = sorted(full["TIMESTAMP"].unique())
        dropped = set(stamps[20:28])
        gapped = full[~full["TIMESTAMP"].isin(dropped)]

        result = compute_cell_axial_reversal(gapped)

        assert result["n_cells_scored"] == 1
        period, _ = detected_period(result)
        assert period == pytest.approx(12.0, abs=1.0)
