"""Tests for route deviation scoring in fangorn.roots.geospatial.science.prediction.scoring.

Three areas are covered:

* ``_resolve_schema`` — how ``*_col`` overrides compose with the package's
  default column names, and what its all-roles-required resolution rejects.
* ``RouteDeviationRecord.to_geodataframe`` — the max-deviation geometry.
* ``evaluate_route_deviations`` — entity qualification, evaluation-point
  selection, aggregation and ranking.

The transition table is a synthetic northbound corridor: every historical
transition moves +0.15 degrees of latitude. A track that follows that drift is
predicted well; a track running the opposite way is not. That gives a hard
ordering invariant to assert instead of eyeballed magnitudes.
"""

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
from shapely.geometry import Point

from fangorn.roots.geospatial.science.prediction.scoring import (
    RouteDeviationRecord,
    _resolve_schema,
    evaluate_route_deviations,
)
from fangorn.roots.geospatial.science.prediction.transition_table import TransitionTable
from fangorn.roots.geospatial.science.schema import TrackSchema

# Latitude advance of one historical transition, and of one track observation
# chosen so that STEP_OFFSET observations reproduce exactly one transition.
TRANSITION_DLAT = 0.15
STEP_OFFSET = 3
N_STEPS = 2
OBS_DLAT = TRANSITION_DLAT / STEP_OFFSET


def _northbound_table(n: int = 600, seed: int = 42) -> TransitionTable:
    """Build a transition table whose every transition heads due north.

    Args:
        n: Number of historical transitions.
        seed: Seed for the position/speed/time jitter.

    Returns:
        Fitted TransitionTable covering latitudes 56.0-56.8 near longitude 11.
    """
    rng = np.random.default_rng(seed)
    curr_lat = 56.0 + rng.uniform(0.0, 0.8, n)
    curr_lon = 11.0 + rng.uniform(-0.05, 0.05, n)
    transitions = {
        "curr_lat": curr_lat,
        "curr_lon": curr_lon,
        "curr_sog": 10.0 + rng.normal(0.0, 0.5, n),
        "curr_cog": rng.normal(0.0, 5.0, n) % 360,
        "curr_hour": rng.uniform(0.0, 24.0, n),
        "curr_dow": rng.integers(0, 7, n).astype(float),
        "next_lat": curr_lat + TRANSITION_DLAT,
        "next_lon": curr_lon,
    }
    return TransitionTable.build(
        transitions, bandwidth_km=20.0, step_offset=STEP_OFFSET
    )


def _track(
    entity: str,
    lats: np.ndarray,
    course: float,
    lon: float = 11.0,
    speed: float = 10.0,
) -> pd.DataFrame:
    """Build a single entity's hourly observation frame.

    Args:
        entity: Entity identifier.
        lats: Latitude per observation.
        course: Constant course over ground in degrees.
        lon: Constant longitude.
        speed: Constant speed over ground in knots.

    Returns:
        DataFrame with the default TrackSchema column names.
    """
    n = len(lats)
    return pd.DataFrame({
        "CRAFT_ID": [entity] * n,
        "TIMESTAMP": pd.date_range("2024-01-01", periods=n, freq="1h"),
        "LAT": lats,
        "LON": [lon] * n,
        "SPEED": [speed] * n,
        "COURSE": [course] * n,
    })


def _follower(n_obs: int = 15, entity: str = "follower") -> pd.DataFrame:
    """Build a track that drifts north at exactly the corridor's rate."""
    return _track(entity, 56.0 + OBS_DLAT * np.arange(n_obs), course=0.0)


def _reverser(n_obs: int = 15, entity: str = "reverser") -> pd.DataFrame:
    """Build a track that runs south through the northbound corridor."""
    top = 56.0 + OBS_DLAT * (n_obs - 1)
    return _track(entity, top - OBS_DLAT * np.arange(n_obs), course=180.0)


def _record(entity: str, mean_km: float, max_km: float) -> RouteDeviationRecord:
    """Build a RouteDeviationRecord with the given deviation magnitudes."""
    return RouteDeviationRecord(
        entity_id=entity,
        mean_deviation_km=mean_km,
        max_deviation_km=max_km,
        n_eval_points=2,
        max_deviation_lat=56.25,
        max_deviation_lon=11.5,
        track_start_lat=56.0,
        track_start_lon=11.0,
        track_end_lat=56.5,
        track_end_lon=11.2,
        n_observations=15,
    )


class TestResolveSchema:
    def test_an_override_wins_over_the_package_default(self):
        """A named column is used in place of the default for that role."""
        df = pd.DataFrame(
            columns=["vessel", "TIMESTAMP", "LAT", "LON", "SPEED", "COURSE"],
            dtype=float,
        )

        resolved = _resolve_schema(df, "vessel", None, None, None, None, None)

        assert resolved.entity_id == "vessel"
        assert resolved.time == "TIMESTAMP"

    def test_every_role_can_be_named_at_once(self):
        """All six roles are the caller's to state — #736's single mechanism."""
        df = pd.DataFrame(
            columns=["mmsi", "t", "latitude", "longitude", "sog", "cog"], dtype=float
        )

        resolved = _resolve_schema(
            df, "mmsi", "t", "latitude", "longitude", "sog", "cog"
        )

        assert resolved.model_dump() == {
            "entity_id": "mmsi",
            "time": "t",
            "lat": "latitude",
            "lon": "longitude",
            "speed": "sog",
            "bearing": "cog",
        }

    def test_defaults_are_used_when_no_override_is_given(self):
        """Every role omitted falls back to the OMTAD-shaped defaults."""
        df = pd.DataFrame(
            columns=["CRAFT_ID", "TIMESTAMP", "LAT", "LON", "SPEED", "COURSE"],
            dtype=float,
        )

        resolved = _resolve_schema(df, None, None, None, None, None, None)

        assert resolved.model_dump() == TrackSchema().model_dump()

    def test_every_override_replaces_its_matching_default(self):
        """All six overrides are applied independently of one another."""
        df = pd.DataFrame(
            columns=["mmsi", "ts", "y", "x", "knots", "heading"], dtype=float
        )

        resolved = _resolve_schema(df, "mmsi", "ts", "y", "x", "knots", "heading")

        assert resolved.model_dump() == {
            "entity_id": "mmsi",
            "time": "ts",
            "lat": "y",
            "lon": "x",
            "speed": "knots",
            "bearing": "heading",
        }

    def test_empty_string_override_falls_back_to_the_default(self):
        """Overrides are applied only when truthy, so "" defers to the default."""
        df = pd.DataFrame(
            columns=["CRAFT_ID", "TIMESTAMP", "LAT", "LON", "SPEED", "COURSE"],
            dtype=float,
        )

        resolved = _resolve_schema(df, "", None, None, None, None, None)

        assert resolved.entity_id == "CRAFT_ID"

    def test_resolution_matches_column_names_case_insensitively(self):
        """Lowercased source columns resolve against the uppercase defaults."""
        df = pd.DataFrame(
            columns=["craft_id", "timestamp", "lat", "lon", "speed", "course"],
            dtype=float,
        )

        resolved = _resolve_schema(df, None, None, None, None, None, None)

        assert resolved.model_dump() == {
            "entity_id": "craft_id",
            "time": "timestamp",
            "lat": "lat",
            "lon": "lon",
            "speed": "speed",
            "bearing": "course",
        }

    def test_resolution_does_not_match_semantic_aliases(self):
        """``LAT`` is a case bridge only and must not silently accept latitude."""
        df = pd.DataFrame(
            columns=["CRAFT_ID", "TIMESTAMP", "latitude", "LON", "SPEED", "COURSE"],
            dtype=float,
        )

        with pytest.raises(KeyError) as excinfo:
            _resolve_schema(df, None, None, None, None, None, None)

        message = str(excinfo.value)
        assert "lat='LAT'" in message
        assert "latitude" in message  # listed among the available columns

    def test_speed_and_bearing_are_required_by_this_caller(self):
        """Deviation scoring needs all six roles, unlike TrackSchema's default."""
        df = pd.DataFrame(columns=["CRAFT_ID", "TIMESTAMP", "LAT", "LON"], dtype=float)

        # TrackSchema.resolve() alone treats speed/bearing as optional.
        assert TrackSchema().resolve(df).speed == "SPEED"

        with pytest.raises(KeyError) as excinfo:
            _resolve_schema(df, None, None, None, None, None, None)

        assert "speed='SPEED'" in str(excinfo.value)

    def test_all_unresolved_roles_are_reported_in_one_error(self):
        """Batched resolution names every failing role in a single KeyError."""
        df = pd.DataFrame(columns=["CRAFT_ID", "TIMESTAMP"], dtype=float)

        with pytest.raises(KeyError) as excinfo:
            _resolve_schema(df, None, None, None, None, None, None)

        message = str(excinfo.value)
        assert "4 column role(s) could not be resolved" in message
        for role in ("lat='LAT'", "lon='LON'", "speed='SPEED'", "bearing='COURSE'"):
            assert role in message

    def test_resolution_does_not_mutate_the_package_defaults(self):
        """Resolution returns a copy; TrackSchema's defaults stay as declared."""
        df = pd.DataFrame(
            columns=["craft_id", "timestamp", "lat", "lon", "speed", "course"],
            dtype=float,
        )

        resolved = _resolve_schema(df, None, None, None, None, None, None)

        assert TrackSchema().lat == "LAT"
        assert resolved.lat == "lat"


class TestRouteDeviationRecordGeometry:
    def test_geometry_is_the_max_deviation_point_in_lon_lat_order(self):
        """Geometry follows the project [longitude, latitude] convention."""
        records = [_record("a", 5.0, 9.0), _record("b", 1.0, 2.0)]
        records[1] = records[1].model_copy(
            update={"max_deviation_lat": 57.5, "max_deviation_lon": 12.25}
        )

        gdf = RouteDeviationRecord.to_geodataframe(records)

        assert isinstance(gdf, gpd.GeoDataFrame)
        assert gdf.crs == "EPSG:4326"
        assert len(gdf) == 2
        assert gdf.geometry.iloc[0].equals(Point(11.5, 56.25))
        assert gdf.geometry.iloc[1].equals(Point(12.25, 57.5))
        # x is longitude, y is latitude — not the reverse.
        np.testing.assert_allclose(gdf.geometry.iloc[1].x, 12.25, rtol=1e-12)
        np.testing.assert_allclose(gdf.geometry.iloc[1].y, 57.5, rtol=1e-12)

    def test_every_record_field_becomes_a_column(self):
        """The frame carries the full record payload alongside the geometry."""
        gdf = RouteDeviationRecord.to_geodataframe([_record("a", 5.0, 9.0)])

        for field in RouteDeviationRecord.model_fields:
            assert field in gdf.columns
        assert gdf["entity_id"].iloc[0] == "a"
        np.testing.assert_allclose(gdf["mean_deviation_km"].iloc[0], 5.0, rtol=1e-12)


class TestEvaluateRouteDeviations:
    @pytest.fixture
    def table(self) -> TransitionTable:
        """Northbound corridor table shared by the scoring tests."""
        return _northbound_table()

    def test_counter_flow_track_scores_a_larger_deviation_than_a_conforming_one(
        self, table
    ):
        """The corridor predicts north, so a southbound track deviates far more."""
        df = pd.concat([_follower(), _reverser()], ignore_index=True)

        results = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )

        by_entity = {r.entity_id: r for r in results}
        assert set(by_entity) == {"follower", "reverser"}
        assert (
            by_entity["reverser"].mean_deviation_km
            > by_entity["follower"].mean_deviation_km
        )
        # One reversed step is 2 x 0.15 deg of latitude, well over 20 km.
        assert by_entity["reverser"].mean_deviation_km > 20.0
        assert by_entity["follower"].mean_deviation_km < 10.0

    def test_records_are_ranked_by_descending_mean_deviation(self, table):
        """Results lead with the most anomalous entity."""
        df = pd.concat(
            [_follower(), _reverser(), _follower(entity="follower_2")],
            ignore_index=True,
        )

        results = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )

        means = [r.mean_deviation_km for r in results]
        assert means == sorted(means, reverse=True)
        assert results[0].entity_id == "reverser"

    def test_max_deviation_bounds_the_mean_and_locates_an_observed_point(self, table):
        """Max >= mean, and the max-deviation point is one of the track's pings."""
        df = _follower()

        (record,) = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )

        assert record.max_deviation_km >= record.mean_deviation_km >= 0.0
        assert record.max_deviation_lat in set(df["LAT"])
        np.testing.assert_allclose(record.max_deviation_lon, 11.0, rtol=1e-12)

    def test_track_endpoints_and_observation_count_come_from_the_entity_track(
        self, table
    ):
        """Reported endpoints match the first and last row of the sorted track."""
        df = _follower(n_obs=15)

        (record,) = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )

        assert record.n_observations == 15
        np.testing.assert_allclose(record.track_start_lat, 56.0, rtol=1e-12)
        np.testing.assert_allclose(
            record.track_end_lat, 56.0 + OBS_DLAT * 14, rtol=1e-12
        )
        np.testing.assert_allclose(record.track_start_lon, 11.0, rtol=1e-12)
        np.testing.assert_allclose(record.track_end_lon, 11.0, rtol=1e-12)

    def test_entities_below_the_observation_floor_are_omitted(self, table):
        """An entity needs step_offset * (n_steps + 2) observations to be scored."""
        floor = STEP_OFFSET * (N_STEPS + 2)
        long_enough = _follower(n_obs=floor, entity="long_enough")
        too_short = _follower(n_obs=floor - 1, entity="too_short")
        df = pd.concat([long_enough, too_short], ignore_index=True)

        results = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )

        assert [r.entity_id for r in results] == ["long_enough"]

    def test_no_qualifying_entity_yields_an_empty_result(self, table):
        """Every track being too short produces no records at all."""
        df = _follower(n_obs=4)

        assert (
            evaluate_route_deviations(
                table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
            )
            == []
        )

    def test_index_spacing_places_evaluation_points_every_five_observations(
        self, table
    ):
        """Without an interval the fallback stride is max(5, step_offset)."""
        df = _follower(n_obs=15)

        (record,) = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )

        # max_eval_idx = 15 - 2*3 - 1 = 8 -> indices 0 and 5.
        assert record.n_eval_points == 2

    def test_time_interval_spacing_places_one_point_per_interval(self, table):
        """Hourly data with a 2-hour interval gives points at hours 0,2,4,6,8."""
        df = _follower(n_obs=15)

        (record,) = evaluate_route_deviations(
            table,
            df,
            n_steps=N_STEPS,
            step_offset=STEP_OFFSET,
            eval_interval_hours=2.0,
        )

        assert record.n_eval_points == 5

    def test_parallel_scoring_reproduces_the_serial_result(self, table):
        """Thread pool execution is a pure speed-up over serial scoring."""
        df = pd.concat([_follower(), _reverser()], ignore_index=True)
        kwargs = {"n_steps": N_STEPS, "step_offset": STEP_OFFSET}

        serial = evaluate_route_deviations(table, df, max_workers=1, **kwargs)
        parallel = evaluate_route_deviations(table, df, max_workers=4, **kwargs)

        assert [r.entity_id for r in parallel] == [r.entity_id for r in serial]
        np.testing.assert_allclose(
            [r.mean_deviation_km for r in parallel],
            [r.mean_deviation_km for r in serial],
            rtol=1e-12,
        )
        np.testing.assert_allclose(
            [r.max_deviation_km for r in parallel],
            [r.max_deviation_km for r in serial],
            rtol=1e-12,
        )

    def test_row_order_does_not_change_the_scores(self, table):
        """Observations are sorted by entity then time before scoring."""
        df = pd.concat([_follower(), _reverser()], ignore_index=True)
        shuffled = df.sample(frac=1.0, random_state=7).reset_index(drop=True)
        kwargs = {"n_steps": N_STEPS, "step_offset": STEP_OFFSET}

        ordered = evaluate_route_deviations(table, df, **kwargs)
        scrambled = evaluate_route_deviations(table, shuffled, **kwargs)

        assert [r.entity_id for r in scrambled] == [r.entity_id for r in ordered]
        np.testing.assert_allclose(
            [r.mean_deviation_km for r in scrambled],
            [r.mean_deviation_km for r in ordered],
            rtol=1e-12,
        )

    def test_column_overrides_score_a_renamed_frame_identically(self, table):
        """Explicit ``*_col`` arguments make non-default column names work."""
        df = pd.concat([_follower(), _reverser()], ignore_index=True)
        renamed = df.rename(
            columns={
                "CRAFT_ID": "mmsi",
                "TIMESTAMP": "ping_time",
                "LAT": "latitude",
                "LON": "longitude",
                "SPEED": "sog",
                "COURSE": "cog",
            }
        )
        kwargs = {"n_steps": N_STEPS, "step_offset": STEP_OFFSET}

        baseline = evaluate_route_deviations(table, df, **kwargs)
        overridden = evaluate_route_deviations(
            table,
            renamed,
            entity_id_col="mmsi",
            time_col="ping_time",
            lat_col="latitude",
            lon_col="longitude",
            speed_col="sog",
            bearing_col="cog",
            **kwargs,
        )

        assert [r.entity_id for r in overridden] == [r.entity_id for r in baseline]
        np.testing.assert_allclose(
            [r.mean_deviation_km for r in overridden],
            [r.mean_deviation_km for r in baseline],
            rtol=1e-12,
        )

    def test_missing_speed_column_raises_before_any_scoring(self, table):
        """Schema resolution fails up front rather than deep inside the loop."""
        df = _follower().drop(columns=["SPEED"])

        with pytest.raises(KeyError, match="speed='SPEED'"):
            evaluate_route_deviations(
                table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
            )

    def test_zero_step_horizon_yields_no_records(self, table):
        """With no forecast steps there is no future position to compare against.

        ``n_steps=0`` leaves every evaluation point without ground truth, so each
        one is skipped and the entity drops out of the ranking entirely.
        """
        df = _follower(n_obs=15)

        assert (
            evaluate_route_deviations(table, df, n_steps=0, step_offset=STEP_OFFSET)
            == []
        )

    def test_scored_records_convert_to_a_geodataframe(self, table):
        """The scoring output feeds straight into the geometry helper."""
        df = pd.concat([_follower(), _reverser()], ignore_index=True)

        results = evaluate_route_deviations(
            table, df, n_steps=N_STEPS, step_offset=STEP_OFFSET
        )
        gdf = RouteDeviationRecord.to_geodataframe(results)

        assert len(gdf) == len(results)
        assert gdf.crs == "EPSG:4326"
        np.testing.assert_allclose(
            gdf.geometry.y.to_numpy(),
            [r.max_deviation_lat for r in results],
            rtol=1e-12,
        )
