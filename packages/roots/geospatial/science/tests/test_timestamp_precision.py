"""Mixed fractional-second precision must not crash any timestamp path.

Real observation data mixes precision within one column — an AIS export or a SQL
result set carries ``...T00:00:00.999999999`` next to a bare ``...T01:30:00``.
``pd.to_datetime`` infers the format from the first element, locks onto
``%...%S.%f``, and then raises ``ValueError`` on the first row without a
fractional part. :func:`fangorn.roots.geospatial.science.schema.parse_timestamps` exists precisely
to avoid that, by passing ``format="ISO8601"`` so pandas parses each string on its
own terms.

Nineteen call sites parsed caller data with a bare ``pd.to_datetime`` anyway
(#733). ``prediction/data.py`` explained the hazard in its own module docstring
and then did it three times. Measured before the fix, **nine public entry points
raised** on this input while ``segment_tracks`` — which routes through
``parse_timestamps`` — did not.

Every case below is one of those paths. They are grouped by the function that
takes the timestamps rather than by module, because that is what a caller sees.
The assertion is deliberately weak — "does not raise" plus a parsed dtype —
because the contract under test is that precision variation is tolerated, not what
any particular analysis returns.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science import features
from fangorn.roots.geospatial.science.cells import (
    compute_cell_counts,
    compute_cell_kinematics,
)
from fangorn.roots.geospatial.science.kde.kernels import _to_hours_vec
from fangorn.roots.geospatial.science.movement import segment_tracks
from fangorn.roots.geospatial.science.prediction import (
    detect_sampling_interval,
    extract_transitions,
    prepare_track_times,
)
from fangorn.roots.geospatial.science.spatial import (
    assign_h3_cells,
    spacetime_correlate,
)
from fangorn.roots.geospatial.science.spatial.correlation import pairwise_cooccurrence

# Alternating precision: nanoseconds, none, half-seconds, none, ...
_MIXED = [
    "2024-01-01T00:00:00.999999999",
    "2024-01-01T01:00:00",
    "2024-01-01T02:00:00.5",
    "2024-01-01T03:00:00",
    "2024-01-01T04:00:00.25",
    "2024-01-01T05:00:00",
]
_N = len(_MIXED)


def test_the_fixture_is_actually_mixed_precision():
    """Guard the guard: uniform strings would make every case below vacuous."""
    with pytest.raises(ValueError):
        pd.to_datetime(pd.Series(_MIXED))


def _observations(time_col: str = "TIMESTAMP", lat: str = "LAT", lon: str = "LON"):
    return pd.DataFrame({
        "CRAFT_ID": ["a"] * _N,
        time_col: _MIXED,
        lat: np.linspace(55.0, 55.5, _N),
        lon: np.linspace(11.0, 11.5, _N),
        "SPEED": np.full(_N, 10.0),
        "COURSE": np.full(_N, 45.0),
    })


def _lowercase_observations():
    return _observations(time_col="timestamp", lat="latitude", lon="longitude")


class TestMovementAndPrediction:
    def test_segment_tracks(self):
        """The path that already worked — the control for this whole module."""
        assert not segment_tracks(_observations()).empty

    def test_prepare_track_times(self):
        hours, parsed = prepare_track_times(_observations()["TIMESTAMP"])
        assert len(hours) == _N
        assert pd.api.types.is_datetime64_any_dtype(parsed)

    def test_detect_sampling_interval(self):
        assert detect_sampling_interval(_observations()) > 0

    def test_extract_transitions(self):
        transitions = extract_transitions(
            _observations(), step_offset=1, max_gap_hours=6.0
        )
        assert transitions is not None


class TestCellSeries:
    def test_compute_cell_counts(self):
        cells = assign_h3_cells(_observations(), lat_col="LAT", lon_col="LON")
        assert not compute_cell_counts(cells, entity_id_col="CRAFT_ID").empty

    def test_compute_cell_kinematics(self):
        cells = assign_h3_cells(_observations(), lat_col="LAT", lon_col="LON")
        assert not compute_cell_kinematics(cells).empty


class TestCorrelation:
    def test_spacetime_correlate(self):
        frames = [_lowercase_observations(), _lowercase_observations()]
        result = spacetime_correlate(frames, within_meters=50_000, within_seconds=3600)
        assert result is not None

    def test_pairwise_cooccurrence(self):
        pairs = pairwise_cooccurrence(
            _lowercase_observations(), _lowercase_observations()
        )
        assert pairs is not None


class TestFeatureBuilders:
    def test_temporal_features(self):
        out = features.temporal_features(_observations(time_col="timestamp"))
        assert "hour_of_day" in out.columns

    def test_rolling_stats(self):
        out = features.rolling_stats(
            _observations(time_col="timestamp"), value_col="SPEED"
        )
        assert len(out) == _N

    def test_dwell_features(self):
        frame = assign_h3_cells(
            _lowercase_observations(), lat_col="latitude", lon_col="longitude"
        ).assign(entity_id="a", speed_kph=5.0)
        assert features.dwell_features(frame, time_col="timestamp") is not None

    def test_interaction_features(self):
        frame = assign_h3_cells(
            _lowercase_observations(), lat_col="latitude", lon_col="longitude"
        )
        out = features.interaction_features(frame, frame.copy(), time_col="timestamp")
        assert "cooccurrence_count" in out.columns


class TestKernelTimeAxis:
    """``_to_hours_vec`` feeds every time-conditioned kernel."""

    def test_series_of_mixed_precision_strings(self):
        hours = _to_hours_vec(pd.Series(_MIXED))
        assert len(hours) == _N
        assert np.all(np.diff(hours) > 0)

    def test_list_input_still_works(self):
        """It accepts bare sequences too; the fix must not narrow that."""
        assert len(_to_hours_vec(_MIXED)) == _N

    def test_float_array_passes_through_untouched(self):
        already_hours = np.array([1.0, 2.0, 3.0])
        np.testing.assert_array_equal(_to_hours_vec(already_hours), already_hours)
