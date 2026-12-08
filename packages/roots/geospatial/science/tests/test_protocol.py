"""Tests for prediction.protocol.

The published protocol was previously bare integer offsets inside an experiment script.
These pin it: which tracks are eligible, where the origin sits, where truth is read from,
and that a gapped track is rejected rather than scored against a longer horizon than the
one it is labelled with.
"""

from __future__ import annotations

import pandas as pd
import pytest

from fangorn.roots.geospatial.science.prediction.protocol import (
    count_evaluation_windows,
    densify_positions,
    iter_evaluation_windows,
)


def make_track(
    traj_id: str = "t1",
    n_obs: int = 36,
    interval_min: int = 10,
    start: str = "2019-12-01 00:00:00",
    gap_after: int | None = None,
    gap_minutes: int = 120,
) -> pd.DataFrame:
    """A regularly sampled synthetic track, optionally with one injected gap."""
    times, t = [], pd.Timestamp(start)
    for i in range(n_obs):
        times.append(t)
        step = (
            gap_minutes if (gap_after is not None and i == gap_after) else interval_min
        )
        t = t + pd.Timedelta(minutes=step)
    return pd.DataFrame({
        "TRAJ_ID": traj_id,
        "LAT": [56.0 + 0.01 * i for i in range(n_obs)],
        "LON": [11.0 + 0.01 * i for i in range(n_obs)],
        "SPEED": 10.0,
        "COURSE": 45.0,
        "TIMESTAMP": times,
    })


class TestEligibility:
    def test_exactly_36_observations_is_evaluable(self):
        assert count_evaluation_windows(make_track(n_obs=36)) == 1

    def test_35_observations_is_not(self):
        """18 observed + 3 steps x 6 offsets = 36 needed; one short must be skipped."""
        assert count_evaluation_windows(make_track(n_obs=35)) == 0

    def test_one_window_per_track_by_default(self):
        df = pd.concat([make_track("a", 80), make_track("b", 80)], ignore_index=True)
        assert count_evaluation_windows(df) == 2

    def test_stride_yields_overlapping_windows(self):
        df = make_track(n_obs=60)
        assert count_evaluation_windows(df, stride=6) > 1


class TestWindowContents:
    def test_origin_is_the_last_observed_step(self):
        w = next(iter_evaluation_windows(make_track()))
        assert w.start_index == 17

    def test_truth_is_read_at_step_offsets_from_the_origin(self):
        track = make_track()
        w = next(iter_evaluation_windows(track))
        for k in (1, 2, 3):
            expected = track.iloc[17 + k * 6]
            assert w.truth_positions[k - 1] == (expected.LAT, expected.LON)

    def test_three_truth_positions_for_a_three_step_horizon(self):
        w = next(iter_evaluation_windows(make_track()))
        assert w.n_steps == 3

    def test_state_comes_from_the_origin_row(self):
        track = make_track()
        w = next(iter_evaluation_windows(track))
        origin = track.iloc[17]
        assert (w.lat, w.lon, w.speed, w.bearing) == (
            origin.LAT,
            origin.LON,
            origin.SPEED,
            origin.COURSE,
        )

    def test_temporal_context_comes_from_the_origin_timestamp(self):
        w = next(iter_evaluation_windows(make_track(start="2019-12-02 06:30:00")))
        # origin is 17 steps of 10 minutes after the start: 06:30 + 170min = 09:20
        assert w.hour == pytest.approx(9 + 20 / 60)
        assert w.dow == pd.Timestamp("2019-12-02").dayofweek

    def test_truth_times_advance_by_one_hour_per_step(self):
        w = next(iter_evaluation_windows(make_track()))
        assert w.truth_times[1] - w.truth_times[0] == pd.Timedelta(hours=1)


class TestGapRejection:
    def test_a_gap_inside_the_horizon_rejects_the_window(self):
        """Positional offsets would otherwise label a longer span as a 3-hour horizon."""
        assert count_evaluation_windows(make_track(n_obs=36, gap_after=20)) == 0

    def test_a_gap_in_the_observed_history_rejects_the_window(self):
        assert count_evaluation_windows(make_track(n_obs=36, gap_after=5)) == 0

    def test_disabling_the_check_admits_a_gapped_track(self):
        assert (
            count_evaluation_windows(
                make_track(n_obs=36, gap_after=20), max_gap_minutes=None
            )
            == 1
        )

    def test_tolerance_admits_jitter(self):
        assert (
            count_evaluation_windows(make_track(n_obs=36, gap_after=20, gap_minutes=15))
            == 1
        )


class TestProtocolParameters:
    def test_horizon_steps_controls_the_truth_count(self):
        w = next(iter_evaluation_windows(make_track(n_obs=60), horizon_steps=5))
        assert w.n_steps == 5

    def test_step_offset_changes_the_truth_spacing(self):
        track = make_track(n_obs=60)
        w = next(iter_evaluation_windows(track, step_offset=3))
        assert w.truth_times[0] - pd.Timestamp(
            track.iloc[17].TIMESTAMP
        ) == pd.Timedelta(minutes=30)

    def test_columns_resolve_case_insensitively(self):
        renamed = make_track().rename(columns={"LAT": "lat", "COURSE": "course"})
        assert count_evaluation_windows(renamed) == 1


class TestDensifyPositions:
    """Putting a coarse-step prediction on a finer evaluation grid.

    The property that matters most is that densifying cannot change a metric evaluated at an
    original waypoint — otherwise adding ADE would silently move the published FDE numbers.
    """

    ORIGIN = (56.0, 11.0)
    PATH = [ORIGIN, (56.1, 11.0), (56.2, 11.0), (56.3, 11.0)]

    def test_emits_subdivisions_per_step_excluding_the_origin(self):
        out = densify_positions(self.PATH, 6)
        assert len(out) == 3 * 6

    def test_original_waypoints_are_reproduced_exactly(self):
        """A waypoint must survive densification untouched, or FDE would shift."""
        out = densify_positions(self.PATH, 6)
        for step, waypoint in enumerate(self.PATH[1:], start=1):
            assert out[step * 6 - 1] == pytest.approx(waypoint)

    def test_final_position_is_the_final_waypoint(self):
        assert densify_positions(self.PATH, 6)[-1] == pytest.approx(self.PATH[-1])

    def test_subdivisions_of_one_returns_the_original_steps(self):
        out = densify_positions(self.PATH, 1)
        assert len(out) == len(self.PATH[1:])
        for got, want in zip(out, self.PATH[1:], strict=True):
            assert got == pytest.approx(want)

    def test_intermediate_points_lie_between_their_waypoints(self):
        out = densify_positions(self.PATH, 6)
        # The first five sub-steps sit between the origin and the first waypoint.
        for p in out[:5]:
            assert self.ORIGIN[0] < p[0] < self.PATH[1][0]

    def test_spacing_is_even_along_a_leg(self):
        from fangorn.roots.geospatial.science.spatial.geo import haversine

        out = densify_positions([self.ORIGIN, (56.6, 11.0)], 6)
        legs = [haversine(*self.ORIGIN, *out[0])] + [
            haversine(*out[i], *out[i + 1]) for i in range(len(out) - 1)
        ]
        assert max(legs) - min(legs) < 1e-6

    def test_a_stationary_path_stays_put(self):
        out = densify_positions([self.ORIGIN, self.ORIGIN], 6)
        assert all(p == pytest.approx(self.ORIGIN) for p in out)

    def test_empty_for_a_path_with_no_step(self):
        assert densify_positions([self.ORIGIN], 6) == []

    def test_rejects_zero_subdivisions(self):
        with pytest.raises(ValueError, match="subdivisions"):
            densify_positions(self.PATH, 0)
