"""Types written to S3 as companion artifacts must keep their field names.

``BuildTransitionTable`` writes a ``TransitionTable`` to ``.transition_table.npz``
and ``BuildKDE`` writes a ``KdeGridBounds`` to ``.bounds.npz``. Those artifacts
outlive the process that wrote them: ``PredictTrajectory`` and
``DetectRouteDeviations`` load a table built by an earlier call, possibly days
earlier, and ``FindHotspots`` loads bounds written by a separate ``BuildKDE``.

The format (roots' ``spatial_analytics.services.artifact_codec``) stores each
object's attributes by name and restores them onto a bare instance, so the
field names are part of a persisted data format. Renaming one, or converting
the class to a Pydantic ``BaseModel``, can make every artifact already in a
workspace unreadable. Types are named by a stable name, not a module path, so
moving a module is safe. The full round trip through the format is tested in
roots (``test_artifact_format.py``); fangorn.roots.geospatial.science can't import roots, so
these tests pin the shape the format relies on.
"""

from __future__ import annotations

import pickle

import numpy as np
import pytest

from fangorn.roots.geospatial.science.density.grid import KdeGridBounds
from fangorn.roots.geospatial.science.prediction.transition_table import TransitionTable


def _transitions(n: int = 60) -> dict[str, np.ndarray]:
    """Minimal transition arrays in the shape ``TransitionTable.build`` expects."""
    rng = np.random.default_rng(0)
    return {
        "curr_lat": -25.0 + 0.01 * np.arange(n),
        "curr_lon": 113.0 + np.zeros(n),
        "curr_sog": np.full(n, 11.0),
        "curr_cog": np.zeros(n),
        "curr_hour": rng.uniform(0, 24, n),
        "curr_dow": rng.integers(0, 7, n).astype(float),
        "next_lat": -25.0 + 0.01 * np.arange(1, n + 1),
        "next_lon": 113.0 + np.zeros(n),
    }


class TestTransitionTableArtifact:
    """``.transition_table.npz`` is written by one call and read by another."""

    def test_survives_a_pickle_round_trip(self):
        table = TransitionTable.build(_transitions(), bandwidth_km=5.0)

        restored = pickle.loads(pickle.dumps(table))

        assert isinstance(restored, TransitionTable)
        np.testing.assert_allclose(restored.curr_lat, table.curr_lat)
        np.testing.assert_allclose(restored.next_lon, table.next_lon)
        assert restored.sampling_interval_min == table.sampling_interval_min
        assert restored.step_offset == table.step_offset

    def test_the_fitted_spatial_index_survives_and_still_queries(self):
        """The BallTree is the reason this is pickled rather than re-derived.

        A round trip that preserved the arrays but lost the fitted index would
        pass a shallower test and then fail at prediction time.
        """
        table = TransitionTable.build(_transitions(), bandwidth_km=5.0)

        restored = pickle.loads(pickle.dumps(table))

        assert restored.spatial_index is not None
        # Inside the fixture's extent (lat -25.0 .. -24.41 along lon 113.0) so
        # the 5 km radius actually reaches neighbours.
        query = (-24.70, 113.0)
        original_weights, original_idx = table.spatial_index.weights(query, None)
        restored_weights, restored_idx = restored.spatial_index.weights(query, None)
        assert len(original_idx) > 0, "fixture query must reach neighbours"
        np.testing.assert_array_equal(restored_idx, original_idx)
        np.testing.assert_allclose(restored_weights, original_weights)

    def test_field_names_are_stable(self):
        """Renaming a field silently invalidates every persisted artifact."""
        table = TransitionTable.build(_transitions(), bandwidth_km=5.0)

        for field in (
            "spatial_index",
            "curr_lat",
            "curr_lon",
            "curr_sog",
            "curr_cog",
            "curr_cog_rad",
            "curr_hour",
            "curr_dow",
            "next_lat",
            "next_lon",
            "sampling_interval_min",
            "step_offset",
        ):
            assert hasattr(table, field), (
                f"{field} is part of the .transition_table.npz contract"
            )


class TestKdeGridBoundsArtifact:
    """``.bounds.npz`` is written by BuildKDE and read by FindHotspots."""

    def test_survives_a_pickle_round_trip(self):
        original = KdeGridBounds(
            min_lat=-26.0, min_lon=112.0, max_lat=-24.0, max_lon=114.0
        )

        restored = pickle.loads(pickle.dumps(original))

        assert isinstance(restored, KdeGridBounds)
        assert restored.min_lat == pytest.approx(-26.0)
        assert restored.max_lon == pytest.approx(114.0)

    def test_fields_are_reachable_by_name(self):
        """Consumers use attribute access, so a rename breaks them.

        ``build_grid`` reads ``bounds.min_lat`` and friends, so the names are the
        contract regardless of the underlying container type.
        """
        bounds = KdeGridBounds(
            min_lat=-26.0, min_lon=112.0, max_lat=-24.0, max_lon=114.0
        )
        for field in ("min_lat", "min_lon", "max_lat", "max_lon"):
            assert isinstance(getattr(bounds, field), float)
