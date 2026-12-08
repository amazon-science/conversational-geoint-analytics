"""Tests for GeoNamespace — ref-only signatures, no _to_dataset_ref."""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk import geo as geo_module
from fangorn.entmoot.infrastructure.sandbox.sdk.geo import GeoNamespace


@pytest.fixture()
def invoker():
    mock = MagicMock()
    mock.invoke = MagicMock(return_value={"status": "ok"})
    mock.coerce_ref = MagicMock(side_effect=lambda v: v)
    return mock


@pytest.fixture()
def geo(invoker):
    return GeoNamespace(invoker)


class TestGeocode:
    def test_geocode_passes_address(self, invoker, geo):
        geo.geocode("742 Evergreen Terrace", title="home")
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-location_Geocode",
            {"query_text": "742 Evergreen Terrace", "output_title": "home"},
        )


class TestBuffer:
    def test_buffer_coerces_dataset(self, invoker, geo):
        geo.buffer("ds-1", distance_m=500)
        invoker.coerce_ref.assert_called_once_with("ds-1")
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-geoprocessing_Buffer",
            {
                "dataset": "ds-1",
                "distance_meters": 500,
                "output_title": "Buffer 500m",
            },
        )


class TestBufferAroundACoordinate:
    """``geo.buffer((lon, lat), 10_000)`` must reach the tool's point path.

    Buffering a bare coordinate needs the point path: the tool requires a dataset
    with CRS metadata, and ``workspace.save`` of a lat/lon frame yields a TABULAR
    dataset (no geometry column, so no CRS) that Buffer refuses.

    The branching is what this pins: a coordinate must NOT be coerced as a dataset
    ref, and a dataset must NOT be read as a coordinate.
    """

    def test_a_positional_pair_becomes_a_point(self, invoker, geo):
        geo.buffer((2.1734, 41.3851), distance_m=10_000)

        invoker.invoke.assert_called_once_with(
            "roots-geospatial-geoprocessing_Buffer",
            {
                "distance_meters": 10_000,
                "point": {"lon": 2.1734, "lat": 41.3851},
                "output_title": "Buffer 10000m",
            },
        )
        # A coordinate is not a dataset — coercing it would fabricate a ref.
        invoker.coerce_ref.assert_not_called()

    def test_a_list_pair_works_too(self, invoker, geo):
        """The agent writes both; a list must not fall through to the dataset path."""
        geo.buffer([2.0, 41.0], distance_m=5_000)

        args = invoker.invoke.call_args.args[1]
        assert args["point"] == {"lon": 2.0, "lat": 41.0}
        assert "dataset" not in args

    def test_lon_lat_keywords_become_a_point(self, invoker, geo):
        geo.buffer(lon=2.1734, lat=41.3851, distance_m=10_000)

        args = invoker.invoke.call_args.args[1]
        assert args["point"] == {"lon": 2.1734, "lat": 41.3851}
        assert "dataset" not in args

    def test_integer_coordinates_are_floats_on_the_wire(self, invoker, geo):
        """The tool's model expects floats; ints must not reach it as ints."""
        geo.buffer((2, 41), distance_m=1_000)

        point = invoker.invoke.call_args.args[1]["point"]
        assert isinstance(point["lon"], float)
        assert isinstance(point["lat"], float)

    def test_a_title_rides_along_with_a_point(self, invoker, geo):
        geo.buffer((2.0, 41.0), distance_m=1_000, title="Barcelona 10km")

        assert invoker.invoke.call_args.args[1]["output_title"] == "Barcelona 10km"

    def test_a_dataset_handle_still_takes_the_dataset_path(self, invoker, geo):
        """Regression: adding the coordinate path must not divert a dataset."""
        geo.buffer("ds-1", distance_m=500)

        args = invoker.invoke.call_args.args[1]
        assert args["dataset"] == "ds-1"
        assert "point" not in args
        invoker.coerce_ref.assert_called_once_with("ds-1")

    def test_a_three_element_sequence_is_not_a_coordinate(self, invoker, geo):
        """Only a 2-sequence is a point; anything else must not be guessed at."""
        with pytest.raises(ValueError, match="dataset handle or a coordinate"):
            geo.buffer((1.0, 2.0, 3.0), distance_m=100)

    def test_non_numeric_pair_is_refused_not_coerced(self, invoker, geo):
        with pytest.raises(ValueError, match="dataset handle or a coordinate"):
            geo.buffer(("north", "east"), distance_m=100)

    def test_neither_argument_names_both_forms(self, invoker, geo):
        """The error has to teach the two shapes, or the agent guesses again."""
        with pytest.raises(ValueError, match="dataset handle or a coordinate"):
            geo.buffer(distance_m=1_000)

    @pytest.mark.parametrize("half", [{"lon": 2.0}, {"lat": 41.0}])
    def test_half_a_coordinate_is_refused(self, invoker, geo, half):
        """Either half alone must fail, never silently become a dataset call or
        get dropped in favour of the whole-world default."""
        with pytest.raises(ValueError, match="BOTH lon= and lat="):
            geo.buffer(distance_m=1_000, **half)

        invoker.invoke.assert_not_called()

    @pytest.mark.parametrize("half", [{"lon": 2.0}, {"lat": 41.0}])
    def test_half_a_coordinate_alongside_a_dataset_is_refused(self, invoker, geo, half):
        """Previously the stray half was silently ignored and the dataset was
        buffered, so the caller never learned their coordinate went nowhere."""
        with pytest.raises(ValueError, match="BOTH lon= and lat="):
            geo.buffer("ds-1", 1_000, **half)

        invoker.invoke.assert_not_called()

    def test_a_dataset_and_a_full_coordinate_is_refused(self, invoker, geo):
        """The point used to win and the dataset was dropped, so the caller got a
        buffer around a point while believing they buffered their data."""
        with pytest.raises(ValueError, match="both a dataset and a lon/lat"):
            geo.buffer("ds-1", 1_000, lon=2.0, lat=41.0)

        invoker.invoke.assert_not_called()

    @pytest.mark.parametrize("distance", [None, 0, -5])
    def test_a_missing_or_non_positive_radius_is_refused(self, invoker, geo, distance):
        """The server returns the input unchanged for a non-positive distance, so
        either case would persist something labelled a buffer that isn't one."""
        kwargs = {} if distance is None else {"distance_m": distance}

        with pytest.raises(ValueError, match="positive radius"):
            geo.buffer("ds-1", **kwargs)

        invoker.invoke.assert_not_called()


class TestIntersect:
    def test_intersect_coerces_both_datasets(self, invoker, geo):
        geo.intersect("ds-a", "ds-b", title="overlap")
        assert invoker.coerce_ref.call_count == 2
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-geoprocessing_Intersect",
            {"dataset_a": "ds-a", "dataset_b": "ds-b", "output_title": "overlap"},
        )


class TestDistance:
    def test_distance_coerces_both_datasets(self, invoker, geo):
        geo.distance("ds-a", "ds-b")
        assert invoker.coerce_ref.call_count == 2
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-geoprocessing_Distance",
            {
                "dataset_a": "ds-a",
                "dataset_b": "ds-b",
                "output_title": "Distances",
            },
        )


class TestCorrelate:
    def test_correlate_coerces_all_datasets(self, invoker, geo):
        geo.correlate(
            ["ds-a", "ds-b", "ds-c"],
            within_meters=500,
            within_seconds=3600,
        )
        assert invoker.coerce_ref.call_count == 3
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-spatial-analytics_SpaceTimeCorroboration",
            {
                "datasets": ["ds-a", "ds-b", "ds-c"],
                "within_meters": 500,
                "within_seconds": 3600,
                "output_title": "Correlation within 500m",
            },
        )


class TestEveryVerbSendsTheRequiredOutputTitle:
    """The tools declare ``output_title`` REQUIRED, so no verb may omit it.

    A verb that forwarded it only when the caller passed one sent a payload the
    tool's schema rejects — and the short form the docstrings promote
    (``geo.buffer(ds, 10_000)``) is precisely the one that omitted it. Calling a
    tool from Python hides this, because an omitted Field arrives as a
    ``FieldInfo`` rather than raising, so nothing failed until the wire.

    Asserted per verb rather than on one of them: the omission was identical in
    all five, so a single case would leave the other four to regress.
    """

    def _title(self, invoker) -> str:
        return invoker.invoke.call_args.args[1]["output_title"]

    def test_geocode(self, invoker, geo):
        geo.geocode("742 Evergreen Terrace")
        assert self._title(invoker) == "Geocode of 742 Evergreen Terrace"

    def test_buffer_a_dataset(self, invoker, geo):
        geo.buffer("ds-1", distance_m=10_000)
        assert self._title(invoker) == "Buffer 10000m"

    def test_buffer_a_point(self, invoker, geo):
        geo.buffer((2.0, 41.0), distance_m=250.5)
        assert self._title(invoker) == "Buffer 250.5m"

    def test_intersect(self, invoker, geo):
        geo.intersect("ds-a", "ds-b")
        assert self._title(invoker) == "Intersection"

    def test_distance(self, invoker, geo):
        geo.distance("ds-a", "ds-b")
        assert self._title(invoker) == "Distances"

    def test_correlate(self, invoker, geo):
        geo.correlate(["ds-a", "ds-b"], within_meters=500, within_seconds=60)
        assert self._title(invoker) == "Correlation within 500m"

    @pytest.mark.parametrize(
        ("call", "expected"),
        [
            (lambda g: g.geocode("somewhere", title="mine"), "mine"),
            (lambda g: g.buffer("ds-1", distance_m=1, title="mine"), "mine"),
            (lambda g: g.intersect("a", "b", title="mine"), "mine"),
            (lambda g: g.distance("a", "b", title="mine"), "mine"),
            (
                lambda g: g.correlate(["a", "b"], 1, 1, title="mine"),
                "mine",
            ),
        ],
    )
    def test_an_explicit_title_still_wins(self, invoker, geo, call, expected):
        call(geo)
        assert self._title(invoker) == expected

    def test_no_verb_leaves_the_field_out(self, invoker, geo):
        """A property over the namespace, so a NEW verb is covered for free.

        Every verb whose tool takes an output dataset must send a title; a sixth
        one added later with the old `if title:` shape would otherwise reintroduce
        the same wire failure with no test naming it.
        """
        calls = (
            lambda: geo.geocode("somewhere"),
            lambda: geo.buffer("ds-1", distance_m=1),
            lambda: geo.buffer((1.0, 2.0), distance_m=1),
            lambda: geo.intersect("a", "b"),
            lambda: geo.distance("a", "b"),
            lambda: geo.correlate(["a", "b"], 1, 1),
        )
        for call in calls:
            invoker.invoke.reset_mock()
            call()
            arguments = invoker.invoke.call_args.args[1]
            tool = invoker.invoke.call_args.args[0]
            assert arguments.get("output_title"), (
                f"{tool} was called without output_title, which its schema "
                f"requires: {arguments}"
            )

    def test_correlate_uses_full_within_names_matching_server(self):
        """Regression: within_m / within_s would silently fall through to
        server defaults (1000m, 3600s) because the tool's declared
        parameters are within_meters / within_seconds.
        """
        src = inspect.getsource(GeoNamespace.correlate)
        assert '"within_meters"' in src
        assert '"within_seconds"' in src
        # Abbreviated forms must not appear.
        assert '"within_m"' not in src
        assert '"within_s"' not in src


class _Handle:
    """Stand-in for a WorkspaceObject handle exposing size/title/id."""

    def __init__(self, id, size, title=None):
        self.id = id
        self.size = size
        self.title = title


class TestCorrelateEmptyInputGuard:
    """geo.correlate must give a TRUTHFUL error when an input is empty, instead
    of letting the server drop the empty dataset and report the misleading
    'At least 2 datasets are required' (the exact opposite of the real cause).
    """

    def test_empty_handle_raises_truthful_error_not_reaching_server(self, invoker, geo):
        eq = _Handle("cedar-eq", size=519, title="earthquakes")
        hz = _Handle("cedar-hz", size=0, title="hazards")
        with pytest.raises(ValueError) as exc:
            geo.correlate([eq, hz], within_meters=250000, within_seconds=86400)
        msg = str(exc.value)
        # Names the empty source and states the real requirement.
        assert "hazards" in msg
        assert "NON-EMPTY" in msg
        assert "0 rows" in msg
        # It must NOT have dispatched to the server (that's where the misleading
        # error comes from).
        invoker.invoke.assert_not_called()

    def test_empty_ref_dict_also_caught(self, invoker, geo):
        with pytest.raises(ValueError, match="NON-EMPTY"):
            geo.correlate(
                [{"id": "a", "size": 10}, {"id": "b", "size": 0, "title": "empty-b"}],
                within_meters=1000,
                within_seconds=3600,
            )
        invoker.invoke.assert_not_called()

    def test_handle_without_title_or_id_is_named_unnamed(self, invoker, geo):
        """An object handle whose id is None reads "unnamed", not "None"."""
        eq = _Handle("cedar-eq", size=519)
        anon = _Handle(None, size=0)
        with pytest.raises(ValueError) as exc:
            geo.correlate([eq, anon], within_meters=1000, within_seconds=3600)
        msg = str(exc.value)
        assert "unnamed" in msg
        assert "None" not in msg
        invoker.invoke.assert_not_called()

    def test_populated_handles_pass_through_to_server(self, invoker, geo):
        eq = _Handle("cedar-eq", size=519)
        hz = _Handle("cedar-hz", size=42)
        geo.correlate([eq, hz], within_meters=1000, within_seconds=3600)
        invoker.invoke.assert_called_once()

    def test_bare_ids_unknown_size_are_not_blocked(self, invoker, geo):
        """A bare id string carries no size — we only block on emptiness we can
        SEE, never a guess, so ids still dispatch (server validates the rest)."""
        geo.correlate(["ds-a", "ds-b"], within_meters=1000, within_seconds=3600)
        invoker.invoke.assert_called_once()


class TestLegacyHelperRemoved:
    def test_to_dataset_ref_is_gone(self):
        """The hand-built {id, location, table_name, crs, title} helper is deleted."""
        assert not hasattr(geo_module, "_to_dataset_ref")

    def test_buffer_signature_has_no_crs_handling(self):
        # crs extraction belonged to _to_dataset_ref; gone.
        sig = inspect.signature(GeoNamespace.buffer)
        assert "crs" not in sig.parameters
