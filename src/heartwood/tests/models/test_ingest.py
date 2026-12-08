"""The continuation cursor round-trips, and refuses anything it did not write."""

import base64
import json

import pytest

from fangorn.heartwood.models import INGEST_CURSOR_ARG, IngestCursor, InvalidCursorError


@pytest.fixture
def cursor():
    yield IngestCursor(
        server="roots-geospatial-ogc",
        layer="ns:hazards",
        location="POLYGON((0 0, 1 0, 1 1, 0 1, 0 0))",
        filter_expression="severity = 'Severe'",
        sort_by="objectid",
        offset=412,
        matched=1312,
        workspace_id="ws-1",
        dataset_id="tc-1",
        snapshot_at="2026-11-03T07:16:10Z",
    )


class TestTheCursorRoundTrips:
    def test_decode_returns_what_was_encoded(self, cursor):
        assert IngestCursor.decode(cursor.encode()) == cursor

    def test_the_token_is_url_safe_and_unpadded(self, cursor):
        token = cursor.encode()

        assert "=" not in token
        assert "+" not in token
        assert "/" not in token

    def test_a_sorted_cursor_is_stable_and_an_unsorted_one_best_effort(self, cursor):
        assert cursor.ordering == "stable"
        unsorted = cursor.model_copy(update={"sort_by": None})
        assert unsorted.ordering == "best_effort"


def _token(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode()


class TestAForeignTokenIsRefused:
    @pytest.mark.parametrize(
        "token",
        ["", "not base64 !!", _token({"layer": "x"}), _token(["a", "list"])],
    )
    def test_garbage_is_an_invalid_cursor(self, token):
        with pytest.raises(InvalidCursorError, match="unchanged"):
            IngestCursor.decode(token)

    def test_an_unknown_field_is_refused(self, cursor):
        data = {**json.loads(cursor.model_dump_json()), "grant": "admin"}

        with pytest.raises(InvalidCursorError):
            IngestCursor.decode(_token(data))

    def test_a_negative_offset_is_refused(self, cursor):
        data = {**json.loads(cursor.model_dump_json()), "offset": -1}

        with pytest.raises(InvalidCursorError):
            IngestCursor.decode(_token(data))

    def test_another_version_is_refused(self, cursor):
        data = {**json.loads(cursor.model_dump_json()), "v": 2}

        with pytest.raises(InvalidCursorError, match="version"):
            IngestCursor.decode(_token(data))


class TestTheArgumentIsNamespaced:
    def test_it_is_not_a_generic_pagination_cursor(self):
        """The gateway checks every call carrying it, so a plain ``cursor`` on
        some other tool must not collide."""
        assert INGEST_CURSOR_ARG == "ingest_cursor"


class TestTheCursorRecordsWhereItStopped:
    def test_the_anchor_round_trips_and_is_optional(self):
        fields = {
            "server": "roots-geospatial-ogc",
            "layer": "ns:hazards",
            "offset": 25,
            "workspace_id": "ws-1",
            "dataset_id": "tc-1",
            "snapshot_at": "2026-11-19T15:40:00Z",
        }
        anchored = IngestCursor(**fields, anchor="hazards.761364664")

        assert IngestCursor.decode(anchored.encode()).anchor == "hazards.761364664"
        assert IngestCursor.decode(IngestCursor(**fields).encode()).anchor is None
