"""Tool-body tests for ScoreAnomaly, FindAnomalousEntities and ProfileEntity.

These invoke the MCP handlers in ``tools/anomaly.py`` in-process against a
mocked storage and worker context, following the harness documented in
``test_tool_invocation.py``. Two constraints carry over from there:

1. **Pass every parameter explicitly.** A ``@app.tool``-decorated function
   called directly does not resolve its ``Field`` defaults, so an omitted
   argument arrives as a ``FieldInfo`` and fails deep inside pandas/NumPy.
2. **Patch ``get_worker_context`` where it is used** — in ``tools._helpers``.

The datasets these tools consume are *outputs of other tools*, not raw
observations: TagVisits emits ``entity_id``/``hotspot_index``/``dwell_hours``
and SegmentTracks emits ``entity_id``/``track_id``, so the fixtures reproduce
those shapes rather than inventing column names. Where a role genuinely is
caller-supplied (``speed_col``), the fixture uses a non-default name (``spd``)
so the test can only pass by mapping it.
"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from mcp.shared.exceptions import McpError  # noqa: E402

from fangorn.heartwood.mcp import WorkerContextError  # noqa: E402
from fangorn.roots.geospatial.science.kde import (  # noqa: E402
    DecayKernel,
    GaussianKernel,
    ProductKDE,
    SpatialKernel,
)
from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.config import (  # noqa: E402
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.tools.anomaly import (  # noqa: E402
    find_anomalous_entities_tool,
    profile_entity_tool,
    score_anomaly,
)

from ._state import restore_app_state  # noqa: F401

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)
_LOAD = "fangorn.roots.geospatial.spatial_analytics.tools.anomaly.load_artifact"

_CLUSTER = (-25.0, 113.0)
_REMOTE = (-40.0, 130.0)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


def _visit(
    track_id: int,
    entity_id: str,
    hotspot_index: int,
    entry: pd.Timestamp,
    dwell_hours: float,
    visit_order: int,
) -> dict:
    """One TagVisits row."""
    return {
        "track_id": track_id,
        "entity_id": entity_id,
        "hotspot_index": hotspot_index,
        "entry_time": entry,
        "exit_time": entry + pd.Timedelta(hours=dwell_hours),
        "dwell_hours": float(dwell_hours),
        "visit_order": visit_order,
    }


def _visit_series(
    entity_id: str,
    track_id: int,
    hotspots: tuple[int, ...],
    interval_hours: tuple[float, ...],
    dwell_hours: float = 6.0,
    start: str = "2024-01-01",
) -> list[dict]:
    """Visits for one entity at the given cumulative interval offsets."""
    rows = []
    entry = pd.Timestamp(start)
    for order, hotspot in enumerate(hotspots):
        if order > 0:
            entry = entry + pd.Timedelta(hours=interval_hours[order - 1])
        rows.append(_visit(track_id, entity_id, hotspot, entry, dwell_hours, order))
    return rows


def _population_visits() -> pd.DataFrame:
    """Four entities with deliberately different behavioural signatures."""
    rows: list[dict] = []
    # Clockwork daily visitor alternating two hotspots.
    rows += _visit_series("clockwork", 1, (0, 1, 0, 1, 0, 1), (24.0,) * 5, 6.0)
    # Erratic: bursty intervals, long dwells, three hotspots.
    rows += _visit_series("erratic", 2, (0, 0, 1, 2, 2), (1.0, 2.0, 300.0, 4.0), 40.0)
    # Loyal: one hotspot only, brief stays.
    rows += _visit_series("loyal", 3, (0, 0, 0, 0), (12.0,) * 3, 1.0)
    # Rare: below the default min_visits threshold.
    rows += _visit_series("rare", 4, (2, 2), (5.0,), 3.0)
    return pd.DataFrame(rows)


def _tracks(*, with_speed: bool = True, with_entity: bool = True) -> pd.DataFrame:
    """SegmentTracks-shaped output, with ``spd`` as the caller-mapped speed."""
    frame = pd.DataFrame({
        "track_id": [1, 1, 2, 3, 4],
        "entity_id": ["clockwork", "clockwork", "erratic", "loyal", "rare"],
        "start_time": pd.to_datetime([
            "2024-01-01",
            "2024-01-02",
            "2024-01-01",
            "2024-01-01",
            "2024-01-01",
        ]),
        "spd": [10.0, 12.0, 3.0, 8.0, 20.0],
    })
    if not with_speed:
        frame = frame.drop(columns=["spd"])
    if not with_entity:
        frame = frame.drop(columns=["entity_id"])
    return frame


def _sequence_visits() -> pd.DataFrame:
    """Three tracks whose transitions give a known origin-0 departure split."""
    rows = [
        _visit(1, "A", 0, pd.Timestamp("2024-01-01"), 6.0, 0),
        _visit(1, "A", 1, pd.Timestamp("2024-01-02"), 6.0, 1),
        _visit(2, "A", 0, pd.Timestamp("2024-01-03"), 6.0, 0),
        _visit(2, "A", 1, pd.Timestamp("2024-01-04"), 6.0, 1),
        _visit(3, "B", 0, pd.Timestamp("2024-01-05"), 6.0, 0),
        _visit(3, "B", 2, pd.Timestamp("2024-01-06"), 6.0, 1),
    ]
    return pd.DataFrame(rows)


def _hotspots(n: int = 3) -> pd.DataFrame:
    return pd.DataFrame({
        "hotspot_index": list(range(n)),
        "centroid_lat": [-25.0 + i for i in range(n)],
        "centroid_lon": [113.0 + i for i in range(n)],
    })


_CORRIDORS = [
    {
        "origin": 0,
        "destination": 1,
        "transit_hours_all": [10.0, 11.0, 12.0, 13.0, 30.0],
    }
]


def _fitted_kde(
    *, with_decay: bool = False, with_speed: bool = False, n: int = 120
) -> ProductKDE:
    """A tight single-cluster KDE — dense at ``_CLUSTER``, empty elsewhere.

    ``with_speed`` adds a speed dimension whose observations are all identical.
    An unnormalized Gaussian kernel queried at that value weights every
    observation by 1.0, so density must match the spatial-only fit — which is
    how the "default the speed dimension to its median" rule gets checked.
    """
    rs = np.random.RandomState(11)
    lats = _CLUSTER[0] + rs.normal(0, 0.03, n)
    lons = _CLUSTER[1] + rs.normal(0, 0.03, n)
    sk = SpatialKernel(bandwidth_km=15.0, adaptive=False).fit(lats, lons)
    kernels: dict = {"space": sk}
    data: dict = {"space": np.column_stack([lats, lons])}
    if with_decay:
        kernels["time"] = DecayKernel(halflife_hours=48.0)
        data["time"] = pd.date_range("2024-01-01", periods=n, freq="1h").values
    if with_speed:
        kernels["speed"] = GaussianKernel(bandwidth=2.0)
        data["speed"] = np.full(n, 10.0)
    return ProductKDE(kernels=kernels, data=data)


def _harness(frames: list[pd.DataFrame]):
    """Wire app.state to serve ``frames`` in read order."""
    worker_ctx = MagicMock()
    worker_ctx.workspace_id = "ws-test"
    worker_ctx.tool_call_id = "tc-test"
    worker_ctx.log_context.return_value = {}

    storage = MagicMock()
    storage.read_dataset = AsyncMock(side_effect=[gpd.GeoDataFrame(f) for f in frames])
    storage.persist_and_respond = AsyncMock(return_value=["persisted"])
    storage.get_output_location = MagicMock(return_value="s3://bucket/out.parquet")
    storage.workspace_prefix = MagicMock(return_value="s3://bucket/")
    storage.empty_result = MagicMock(return_value=["empty"])
    app.state.storage = storage
    app.state.config = SpatialAnalyticsWorkerConfig(
        s3_bucket="test-bucket", warden_url="http://warden:8010"
    )
    return worker_ctx, storage


def _dataset(name: str = "ds") -> MagicMock:
    dataset = MagicMock()
    dataset.location = f"s3://bucket/{name}.parquet"
    dataset.id = f"{name}-1"
    return dataset


def _payload(result: list) -> dict:
    return json.loads(result[0].text)


def _persisted_gdf(storage: MagicMock) -> gpd.GeoDataFrame:
    return storage.persist_and_respond.await_args.kwargs["gdf"]


def _error_code(exc: McpError) -> str:
    return exc.error.data["error_code"]


def _call_score_anomaly(
    *,
    frames: list[pd.DataFrame] | None = None,
    artifact=None,
    load_error: Exception | None = None,
    worker_ctx_error: bool = False,
    **overrides,
) -> list:
    worker_ctx, _storage = _harness(frames or [])
    kwargs: dict = dict(
        ctx=MagicMock(),
        scoring_type="presence",
        kde_dataset=None,
        visits_dataset=None,
        hotspots_dataset=None,
        corridors_dataset=None,
        latitudes="",
        longitudes="",
        timestamps="",
        origin=0,
        destination=0,
        observed_hours=0.0,
    )
    kwargs.update(overrides)

    load = (
        AsyncMock(side_effect=load_error)
        if load_error is not None
        else AsyncMock(return_value=artifact)
    )
    ctx_patch = (
        patch(_PATCH_CTX, side_effect=WorkerContextError("no workspace in context"))
        if worker_ctx_error
        else patch(_PATCH_CTX, return_value=worker_ctx)
    )
    with ctx_patch, patch(_LOAD, new=load):
        return asyncio.run(score_anomaly(**kwargs))


def _call_find_anomalous(
    frames: list[pd.DataFrame],
    *,
    read_error: Exception | None = None,
    worker_ctx_error: bool = False,
    **overrides,
) -> tuple[list, MagicMock]:
    worker_ctx, storage = _harness(frames)
    if read_error is not None:
        storage.read_dataset = AsyncMock(side_effect=read_error)
    kwargs: dict = dict(
        ctx=MagicMock(),
        visits_dataset=_dataset("visits"),
        tracks_dataset=None,
        min_visits=3,
        top_n=15,
        speed_col="spd",
        output_title="anomalies-out",
    )
    kwargs.update(overrides)
    ctx_patch = (
        patch(_PATCH_CTX, side_effect=WorkerContextError("no workspace in context"))
        if worker_ctx_error
        else patch(_PATCH_CTX, return_value=worker_ctx)
    )
    with ctx_patch:
        result = asyncio.run(find_anomalous_entities_tool(**kwargs))
    return result, storage


def _call_profile_entity(
    frames: list[pd.DataFrame],
    *,
    read_error: Exception | None = None,
    worker_ctx_error: bool = False,
    **overrides,
) -> dict:
    worker_ctx, storage = _harness(frames)
    if read_error is not None:
        storage.read_dataset = AsyncMock(side_effect=read_error)
    kwargs: dict = dict(
        ctx=MagicMock(),
        visits_dataset=_dataset("visits"),
        entity_id="clockwork",
        tracks_dataset=None,
        speed_col="spd",
        entity_id_col="entity_id",
    )
    kwargs.update(overrides)
    ctx_patch = (
        patch(_PATCH_CTX, side_effect=WorkerContextError("no workspace in context"))
        if worker_ctx_error
        else patch(_PATCH_CTX, return_value=worker_ctx)
    )
    with ctx_patch:
        return _payload(asyncio.run(profile_entity_tool(**kwargs)))


# ---------------------------------------------------------------------------
# ScoreAnomaly — presence
# ---------------------------------------------------------------------------


class TestScoreAnomalyPresence:
    def test_one_score_per_query_point_with_density_and_percentile(self):
        result = _call_score_anomaly(
            scoring_type="presence",
            kde_dataset=_dataset("kde"),
            artifact=_fitted_kde(),
            latitudes=f"{_CLUSTER[0]},{_REMOTE[0]}",
            longitudes=f"{_CLUSTER[1]},{_REMOTE[1]}",
        )

        scores = _payload(result)["scores"]
        assert len(scores) == 2
        assert set(scores[0]) == {"density", "percentile"}
        assert all(0.0 <= s["percentile"] <= 100.0 for s in scores)

    def test_location_inside_the_cluster_outranks_one_with_no_activity(self):
        result = _call_score_anomaly(
            scoring_type="presence",
            kde_dataset=_dataset("kde"),
            artifact=_fitted_kde(),
            latitudes=f"{_CLUSTER[0]},{_REMOTE[0]}",
            longitudes=f"{_CLUSTER[1]},{_REMOTE[1]}",
        )

        inside, outside = _payload(result)["scores"]
        assert inside["density"] > 0.0
        assert outside["density"] == 0.0
        assert inside["percentile"] > outside["percentile"]
        assert outside["percentile"] == 0.0, "no historical activity is the 0th pct"

    def test_presence_without_a_kde_dataset_names_the_required_input(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=None,
                latitudes="-25.0",
                longitudes="113.0",
            )
        assert "kde_dataset required" in str(exc.value)
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_temporal_kde_without_timestamps_asks_for_timestamps(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=_dataset("kde"),
                artifact=_fitted_kde(with_decay=True),
                latitudes="-25.0",
                longitudes="113.0",
                timestamps="",
            )
        msg = str(exc.value)
        assert "temporal kernels" in msg
        assert "timestamps" in msg

    def test_timestamp_long_after_the_data_scores_a_lower_percentile(self):
        """A decay kernel makes the same place less expected as time passes."""
        result = _call_score_anomaly(
            scoring_type="presence",
            kde_dataset=_dataset("kde"),
            artifact=_fitted_kde(with_decay=True),
            latitudes=f"{_CLUSTER[0]},{_CLUSTER[0]}",
            longitudes=f"{_CLUSTER[1]},{_CLUSTER[1]}",
            timestamps="2024-01-03T00:00:00,2025-01-01T00:00:00",
        )

        during, long_after = _payload(result)["scores"]
        assert during["density"] > long_after["density"] > 0.0
        assert during["percentile"] > long_after["percentile"]

    def test_speed_dimension_is_queried_at_the_median_observed_speed(self):
        """No speed is supplied for a query point, so the median stands in."""
        spatial_only = _payload(
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=_dataset("kde"),
                artifact=_fitted_kde(),
                latitudes=str(_CLUSTER[0]),
                longitudes=str(_CLUSTER[1]),
            )
        )["scores"]
        with_speed = _payload(
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=_dataset("kde"),
                artifact=_fitted_kde(with_speed=True),
                latitudes=str(_CLUSTER[0]),
                longitudes=str(_CLUSTER[1]),
            )
        )["scores"]

        assert with_speed[0]["density"] == pytest.approx(spatial_only[0]["density"])
        assert with_speed[0]["density"] > 0.0

    def test_missing_kde_artifact_is_reported_as_a_scoring_failure(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=_dataset("kde"),
                load_error=FileNotFoundError("no such key"),
                latitudes="-25.0",
                longitudes="113.0",
            )
        msg = str(exc.value)
        assert "Scoring failed" in msg
        assert "no such key" in msg
        assert _error_code(exc.value) == "INVOCATION_ERROR"


# ---------------------------------------------------------------------------
# ScoreAnomaly — destination
# ---------------------------------------------------------------------------


class TestScoreAnomalyPresenceRejectsMismatchedCoordinates:
    """The presence path shared the truncating ``zip`` with EvaluateDensity.

    Same defect, same shape: a short longitude list silently reduced a
    multi-point question to one score, and the response was well-formed enough
    that neither an agent nor a reviewer had any signal (#722). Both tools now
    parse through one validated helper, so they cannot drift apart again.
    """

    @pytest.mark.parametrize(
        ("latitudes", "longitudes"),
        [
            ("-25.0,-24.0,-23.0", "113.0"),  # the reported case
            ("-25.0", "113.0,114.0,115.0"),
        ],
    )
    def test_unequal_coordinate_counts_raise_reporting_both(
        self, latitudes: str, longitudes: str
    ):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=_dataset("kde"),
                artifact=_fitted_kde(),
                latitudes=latitudes,
                longitudes=longitudes,
            )

        message = str(exc.value)
        assert str(len(latitudes.split(","))) in message
        assert str(len(longitudes.split(","))) in message

    def test_timestamps_of_the_wrong_length_are_rejected(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(
                scoring_type="presence",
                kde_dataset=_dataset("kde"),
                artifact=_fitted_kde(),
                latitudes=f"{_CLUSTER[0]},{_REMOTE[0]}",
                longitudes=f"{_CLUSTER[1]},{_REMOTE[1]}",
                timestamps="2024-01-01",
            )
        assert "one value per query point" in str(exc.value)

    def test_no_timestamps_stays_valid_for_a_non_temporal_kde(self):
        result = _call_score_anomaly(
            scoring_type="presence",
            kde_dataset=_dataset("kde"),
            artifact=_fitted_kde(),
            latitudes=f"{_CLUSTER[0]},{_REMOTE[0]}",
            longitudes=f"{_CLUSTER[1]},{_REMOTE[1]}",
            timestamps="",
        )
        assert len(_payload(result)["scores"]) == 2


class TestScoreAnomalyDestination:
    def test_transition_probability_matches_the_observed_departure_split(self):
        """Origin 0 departs twice to hotspot 1 and once to hotspot 2."""
        result = _call_score_anomaly(
            scoring_type="destination",
            visits_dataset=_dataset("visits"),
            hotspots_dataset=_dataset("hotspots"),
            frames=[_sequence_visits(), _hotspots(3)],
            origin=0,
            destination=1,
        )

        payload = _payload(result)
        assert payload["transition_count"] == 2
        assert payload["origin_total_departures"] == 3
        assert payload["transition_probability"] == 0.6667
        assert payload["n_destinations_from_origin"] == 2

    def test_never_observed_destination_scores_zero_probability(self):
        result = _call_score_anomaly(
            scoring_type="destination",
            visits_dataset=_dataset("visits"),
            hotspots_dataset=_dataset("hotspots"),
            frames=[_sequence_visits(), _hotspots(3)],
            origin=1,
            destination=2,
        )

        payload = _payload(result)
        assert payload["transition_count"] == 0
        assert payload["transition_probability"] == 0.0

    @pytest.mark.parametrize("omitted", ["visits_dataset", "hotspots_dataset"])
    def test_destination_requires_both_visit_and_hotspot_inputs(self, omitted):
        kwargs = {
            "visits_dataset": _dataset("visits"),
            "hotspots_dataset": _dataset("hotspots"),
        }
        kwargs[omitted] = None
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(scoring_type="destination", **kwargs)
        assert "visits_dataset and hotspots_dataset required" in str(exc.value)

    def test_hotspot_index_beyond_the_matrix_reports_the_matrix_size(self):
        result = _call_score_anomaly(
            scoring_type="destination",
            visits_dataset=_dataset("visits"),
            hotspots_dataset=_dataset("hotspots"),
            frames=[_sequence_visits(), _hotspots(3)],
            origin=7,
            destination=1,
        )
        assert _payload(result)["error"] == "Index out of range (matrix is 3x3)"


# ---------------------------------------------------------------------------
# ScoreAnomaly — transit_time
# ---------------------------------------------------------------------------


class TestScoreAnomalyTransitTime:
    def test_percentile_and_quartiles_come_from_the_corridor_history(self):
        result = _call_score_anomaly(
            scoring_type="transit_time",
            corridors_dataset=_dataset("corridors"),
            artifact=_CORRIDORS,
            origin=0,
            destination=1,
            observed_hours=12.5,
        )

        payload = _payload(result)
        assert payload["n_historical"] == 5
        assert payload["median_hours"] == 12.0
        assert payload["p25_hours"] == 11.0
        assert payload["p75_hours"] == 13.0
        assert payload["observed_hours"] == 12.5
        assert payload["percentile"] == 60.0
        assert payload["ratio_to_median"] == 1.04

    def test_faster_transit_scores_a_lower_percentile_than_a_slower_one(self):
        fast = _payload(
            _call_score_anomaly(
                scoring_type="transit_time",
                corridors_dataset=_dataset("corridors"),
                artifact=_CORRIDORS,
                origin=0,
                destination=1,
                observed_hours=9.0,
            )
        )
        slow = _payload(
            _call_score_anomaly(
                scoring_type="transit_time",
                corridors_dataset=_dataset("corridors"),
                artifact=_CORRIDORS,
                origin=0,
                destination=1,
                observed_hours=40.0,
            )
        )
        assert fast["percentile"] == 0.0
        assert slow["percentile"] == 100.0

    def test_transit_time_without_a_corridors_dataset_names_the_input(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(
                scoring_type="transit_time",
                corridors_dataset=None,
                observed_hours=5.0,
            )
        assert "corridors_dataset required" in str(exc.value)

    def test_corridor_absent_from_the_history_reports_the_pair(self):
        result = _call_score_anomaly(
            scoring_type="transit_time",
            corridors_dataset=_dataset("corridors"),
            artifact=_CORRIDORS,
            origin=2,
            destination=5,
            observed_hours=5.0,
        )
        assert _payload(result)["error"] == "No corridor found for 2 -> 5"


class TestScoreAnomalyDispatch:
    def test_unknown_scoring_type_is_quoted_in_the_error(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(scoring_type="vibes")
        assert "Unknown scoring_type 'vibes'" in str(exc.value)

    def test_absent_worker_context_raises_auth_required(self):
        with pytest.raises(McpError) as exc:
            _call_score_anomaly(scoring_type="presence", worker_ctx_error=True)
        assert _error_code(exc.value) == "AUTH_REQUIRED"
        assert "no workspace in context" in str(exc.value)


# ---------------------------------------------------------------------------
# FindAnomalousEntities
# ---------------------------------------------------------------------------


class TestFindAnomalousEntities:
    def test_rows_are_ordered_by_descending_composite_score(self):
        result, storage = _call_find_anomalous([_population_visits()])

        gdf = _persisted_gdf(storage)
        scores = list(gdf["composite_score"])
        assert scores == sorted(scores, reverse=True)
        assert result == ["persisted"]

    def test_top_n_returns_the_highest_scoring_entities_not_merely_n_of_them(self):
        """The identity of the returned entities is the contract, not the count.

        Truncating from the wrong end of a descending frame still yields a
        descending slice of the requested length, so ordering and length
        assertions alone cannot tell the most anomalous entities from the least.
        This compares a truncated call against the full ranking.
        """
        _full, full_storage = _call_find_anomalous([_population_visits()], top_n=99)
        ranked = list(_persisted_gdf(full_storage)["entity_id"])
        assert len(ranked) >= 3, "fixture must score enough entities to truncate"

        _top2, storage = _call_find_anomalous([_population_visits()], top_n=2)
        returned = list(_persisted_gdf(storage)["entity_id"])

        assert returned == ranked[:2], (
            f"expected the two highest-scoring entities {ranked[:2]}, got {returned}"
        )
        assert ranked[-1] not in returned, (
            "the lowest-scoring entity must never appear in a top-N result"
        )

    def test_top_n_caps_the_rows_and_the_description_reports_both_counts(self):
        _result, storage = _call_find_anomalous([_population_visits()], top_n=2)

        assert len(_persisted_gdf(storage)) == 2
        description = storage.persist_and_respond.await_args.kwargs["description"]
        assert "Top 2" in description
        assert "from 3 scored" in description

    def test_each_documented_percentile_dimension_is_scored(self):
        _result, storage = _call_find_anomalous([_population_visits()])

        gdf = _persisted_gdf(storage)
        assert {
            "median_dwell_pct",
            "interval_cv_pct",
            "route_entropy_pct",
            "n_visits_pct",
        } <= set(gdf.columns)
        assert "median_speed_pct" not in gdf.columns, (
            "speed needs a tracks dataset, which was not supplied"
        )

    def test_tracks_dataset_adds_the_median_speed_dimension(self):
        _result, storage = _call_find_anomalous(
            [_population_visits(), _tracks()], tracks_dataset=_dataset("tracks")
        )

        gdf = _persisted_gdf(storage)
        assert "median_speed_pct" in gdf.columns
        assert "median_speed" in gdf.columns
        speeds = dict(zip(gdf["entity_id"], gdf["median_speed"]))
        assert speeds["clockwork"] == 11.0, "median of that entity's track speeds"
        assert speeds["erratic"] == 3.0

    def test_entities_below_the_visit_threshold_are_excluded(self):
        _result, storage = _call_find_anomalous([_population_visits()], min_visits=3)
        assert set(_persisted_gdf(storage)["entity_id"]) == {
            "clockwork",
            "erratic",
            "loyal",
        }

    def test_raising_the_visit_threshold_narrows_the_population(self):
        _result, storage = _call_find_anomalous([_population_visits()], min_visits=5)
        assert set(_persisted_gdf(storage)["entity_id"]) == {"clockwork", "erratic"}

    def test_clockwork_schedule_has_lower_interval_variability_than_bursty_one(self):
        _result, storage = _call_find_anomalous([_population_visits()])

        cv = dict(
            zip(
                _persisted_gdf(storage)["entity_id"],
                _persisted_gdf(storage)["interval_cv"],
            )
        )
        assert cv["clockwork"] == 0.0, "equal intervals have no variation"
        assert cv["erratic"] > 0.7, "bursts then a long gap is irregular"

    def test_route_entropy_is_zero_for_a_single_hotspot_visitor(self):
        _result, storage = _call_find_anomalous([_population_visits()])

        entropy = dict(
            zip(
                _persisted_gdf(storage)["entity_id"],
                _persisted_gdf(storage)["route_entropy"],
            )
        )
        assert entropy["loyal"] == pytest.approx(0.0, abs=1e-6)
        assert entropy["erratic"] > entropy["loyal"]

    def test_no_entity_meeting_the_threshold_returns_an_empty_result(self):
        result, storage = _call_find_anomalous([_population_visits()], min_visits=99)

        storage.persist_and_respond.assert_not_awaited()
        summary = storage.empty_result.call_args.kwargs["summary"]
        assert "No entities met the minimum visit threshold" in summary
        assert result == ["empty"]

    def test_visits_without_a_dwell_column_raise_a_scoring_failure(self):
        visits = _population_visits().drop(columns=["dwell_hours"])
        with pytest.raises(McpError) as exc:
            _call_find_anomalous([visits])
        assert "Entity scoring failed" in str(exc.value)
        assert _error_code(exc.value) == "INVOCATION_ERROR"

    def test_unreadable_visits_dataset_is_reported_as_a_load_failure(self):
        with pytest.raises(McpError) as exc:
            _call_find_anomalous(
                [_population_visits()], read_error=OSError("s3 object missing")
            )
        msg = str(exc.value)
        assert "Failed to load inputs" in msg
        assert "s3 object missing" in msg
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_absent_worker_context_raises_auth_required(self):
        with pytest.raises(McpError) as exc:
            _call_find_anomalous([_population_visits()], worker_ctx_error=True)
        assert _error_code(exc.value) == "AUTH_REQUIRED"


# ---------------------------------------------------------------------------
# ProfileEntity
# ---------------------------------------------------------------------------


class TestProfileEntity:
    def test_profile_counts_visits_hotspots_and_the_active_window(self):
        profile = _call_profile_entity([_population_visits()])

        assert profile["entity_id"] == "clockwork"
        assert profile["n_visits"] == 6
        assert profile["n_hotspots_visited"] == 2
        assert profile["first_seen"].startswith("2024-01-01")
        assert profile["last_seen"].startswith("2024-01-06")
        # Five 24-hour gaps plus a final 6-hour dwell.
        assert profile["active_days"] == 5.2

    def test_hotspot_visit_fractions_reflect_the_visit_counts(self):
        profile = _call_profile_entity([_population_visits()])

        visits = {v["hotspot_index"]: v for v in profile["hotspot_visits"]}
        assert visits[0]["count"] == 3
        assert visits[1]["count"] == 3
        assert sum(v["fraction"] for v in profile["hotspot_visits"]) == 1.0

    def test_dwell_statistics_summarise_constant_stays_without_spread(self):
        profile = _call_profile_entity([_population_visits()])

        assert profile["dwell"] == {
            "median_hours": 6.0,
            "mean_hours": 6.0,
            "std_hours": 0.0,
        }

    def test_evenly_spaced_visits_are_classified_regular(self):
        profile = _call_profile_entity([_population_visits()])

        intervals = profile["intervals"]
        assert intervals["median_hours"] == 24.0
        assert intervals["cv"] == 0.0
        assert intervals["regularity"] == "regular"

    def test_bursty_visits_with_a_long_gap_are_classified_irregular(self):
        profile = _call_profile_entity([_population_visits()], entity_id="erratic")

        intervals = profile["intervals"]
        assert intervals["cv"] > 0.7
        assert intervals["regularity"] == "irregular"

    def test_unknown_entity_id_is_reported_rather_than_profiled(self):
        profile = _call_profile_entity([_population_visits()], entity_id="ghost")

        assert profile == {"error": "No visits found for entity 'ghost'"}

    def test_speed_quartiles_come_from_the_tracks_dataset(self):
        profile = _call_profile_entity(
            [_population_visits(), _tracks()], tracks_dataset=_dataset("tracks")
        )

        assert profile["speed"] == {"median": 11.0, "p25": 10.5, "p75": 11.5}

    def test_speed_statistics_omitted_when_tracks_carry_no_speed_column(self):
        profile = _call_profile_entity(
            [_population_visits(), _tracks(with_speed=False)],
            tracks_dataset=_dataset("tracks"),
        )

        assert "speed" not in profile
        assert profile["n_visits"] == 6, "the rest of the profile still resolves"

    def test_tracks_without_an_entity_column_are_joined_on_track_id(self):
        """SegmentTracks output may lack the entity column; visits carry track_id."""
        profile = _call_profile_entity(
            [_population_visits(), _tracks(with_entity=False)],
            tracks_dataset=_dataset("tracks"),
        )

        assert profile["speed"] == {"median": 11.0, "p25": 10.5, "p75": 11.5}

    def test_speed_column_name_is_taken_from_the_caller(self):
        """``speed_col`` must be honoured — the fixture's column is ``spd``."""
        profile = _call_profile_entity(
            [_population_visits(), _tracks()],
            tracks_dataset=_dataset("tracks"),
            speed_col="knots",
        )

        assert "speed" not in profile, "an unmatched speed column adds no stats"

    def test_visits_without_an_entry_time_column_raise_a_profiling_failure(self):
        visits = _population_visits().drop(columns=["entry_time"])
        with pytest.raises(McpError) as exc:
            _call_profile_entity([visits])
        assert "Entity profiling failed" in str(exc.value)
        assert _error_code(exc.value) == "INVOCATION_ERROR"

    def test_unreadable_visits_dataset_is_reported_as_a_load_failure(self):
        with pytest.raises(McpError) as exc:
            _call_profile_entity(
                [_population_visits()], read_error=OSError("s3 object missing")
            )
        assert "Failed to load inputs" in str(exc.value)
        assert _error_code(exc.value) == "QUERY_ERROR"

    def test_absent_worker_context_raises_auth_required(self):
        with pytest.raises(McpError) as exc:
            _call_profile_entity([_population_visits()], worker_ctx_error=True)
        assert _error_code(exc.value) == "AUTH_REQUIRED"
