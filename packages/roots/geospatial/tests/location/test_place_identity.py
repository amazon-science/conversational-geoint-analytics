"""Row identity for the Amazon Location place tools.

The four place-producing tools emit a ``place_id`` column carrying Amazon
Location's ``PlaceId``. That is a real key when the provider returns it, but
``PlaceId`` is absent from some response shapes and a single query can return
the same place twice — so the tools guard the declaration with
``place_identity_column`` rather than asserting it unconditionally. A declared
identity that is blank or duplicated is worse than no declaration: downstream
consumers trust it.

``GeocodeResult.place_id`` / ``PlaceResult.place_id`` therefore default to
None, never ``""``. A blank sentinel would satisfy a naive presence check
while identifying nothing.

The same harness pins the other producer-declared fact on that persist call:
each tool hands storage the ``max_results`` it fetched under, so a result
landing on it is reported as truncated instead of reading as complete.
"""

from __future__ import annotations

import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("ROOTS_LOCATION_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_LOCATION_WARDEN_URL", "http://warden:8010")
os.environ.setdefault("ROOTS_LOCATION_AWS_REGION", "us-east-1")

from fangorn.roots.geospatial.location.models import (  # noqa: E402
    GeocodeResult,
    PlaceResult,
    place_identity_column,
)
from fangorn.roots.geospatial.location.tools.geocode import geocode_tool  # noqa: E402
from fangorn.roots.geospatial.location.tools.reverse_geocode import (  # noqa: E402
    reverse_geocode_tool,
)
from fangorn.roots.geospatial.location.tools.search_nearby import search_nearby_tool  # noqa: E402
from fangorn.roots.geospatial.location.tools.search_places import search_places_tool  # noqa: E402


def _item(place_id: str | None, lon: float = -74.0, lat: float = 40.7) -> dict:
    """One ResultItem, with PlaceId omitted entirely when None."""
    item: dict = {
        "Position": [lon, lat],
        "Address": {"Label": "Somewhere"},
        "Relevance": 0.9,
        "Title": "Somewhere",
    }
    if place_id is not None:
        item["PlaceId"] = place_id
    return item


class TestPlaceIdIsNoneNotBlank:
    def test_geocode_result_omits_place_id_as_none(self):
        assert GeocodeResult.from_api_item(_item(None)).place_id is None

    def test_geocode_result_treats_blank_as_absent(self):
        """A provider-sent empty string is absence, not an identity."""
        assert GeocodeResult.from_api_item(_item("")).place_id is None

    def test_place_result_omits_place_id_as_none(self):
        assert PlaceResult.from_api_item(_item(None)).place_id is None

    def test_default_is_none(self):
        """Nothing constructs a blank place_id, not even the field default."""
        assert GeocodeResult.model_fields["place_id"].default is None
        assert PlaceResult.model_fields["place_id"].default is None


class TestPlaceIdentityColumn:
    def test_declares_when_every_row_has_a_distinct_id(self):
        results = [
            GeocodeResult.from_api_item(_item("p1")),
            GeocodeResult.from_api_item(_item("p2")),
        ]
        assert place_identity_column(results) == "place_id"

    def test_withholds_when_any_row_lacks_an_id(self):
        results = [
            GeocodeResult.from_api_item(_item("p1")),
            GeocodeResult.from_api_item(_item(None)),
        ]
        assert place_identity_column(results) is None

    def test_withholds_when_ids_repeat(self):
        results = [
            PlaceResult.from_api_item(_item("p1")),
            PlaceResult.from_api_item(_item("p1")),
        ]
        assert place_identity_column(results) is None

    def test_withholds_for_no_rows(self):
        assert place_identity_column([]) is None


def _tc() -> tuple[AsyncMock, MagicMock]:
    """A mocked Location tool context and a patchable ``tool_scope``."""
    tc = AsyncMock()
    tc.workspace_id = "ws-test"
    tc.tool_call_id = "call-1"
    # Sync on the real context; an AsyncMock would hand logger.contextualize a
    # coroutine and the handler's broad except would swallow the TypeError.
    tc.log_context = MagicMock(return_value={})
    tc.storage.persist_and_respond = AsyncMock(return_value=[])
    tc.storage.empty_result = MagicMock(return_value=[])
    scope = MagicMock()
    scope.return_value.__aenter__ = AsyncMock(return_value=tc)
    scope.return_value.__aexit__ = AsyncMock(return_value=False)
    return tc, scope


def _declared(tc: AsyncMock) -> str | None:
    tc.storage.persist_and_respond.assert_awaited_once()
    return tc.storage.persist_and_respond.await_args.kwargs.get("identity_column")


def _row_cap(tc: AsyncMock) -> int | None:
    tc.storage.persist_and_respond.assert_awaited_once()
    return tc.storage.persist_and_respond.await_args.kwargs.get("row_cap")


async def _run_geocode(tc: AsyncMock, scope: MagicMock, items: list[dict]) -> None:
    tc.location.geocode = AsyncMock(return_value={"ResultItems": items})
    with patch("fangorn.roots.geospatial.location.tools.geocode.tool_scope", scope):
        await geocode_tool(
            MagicMock(),
            query_text="somewhere",
            output_title="out",
            bias_position=None,
            max_results=5,
        )


async def _run_reverse_geocode(
    tc: AsyncMock, scope: MagicMock, items: list[dict]
) -> None:
    tc.location.reverse_geocode = AsyncMock(return_value={"ResultItems": items})
    with patch(
        "fangorn.roots.geospatial.location.tools.reverse_geocode.tool_scope", scope
    ):
        await reverse_geocode_tool(
            MagicMock(),
            longitude=-74.0,
            latitude=40.7,
            output_title="out",
            max_results=5,
        )


async def _run_search_places(
    tc: AsyncMock, scope: MagicMock, items: list[dict]
) -> None:
    tc.location.search_text = AsyncMock(return_value={"ResultItems": items})
    with patch(
        "fangorn.roots.geospatial.location.tools.search_places.tool_scope", scope
    ):
        await search_places_tool(
            MagicMock(),
            query_text="coffee",
            output_title="out",
            bias_position=[-74.0, 40.7],
            filter_bounding_box=None,
            max_results=5,
        )


async def _run_search_nearby(
    tc: AsyncMock, scope: MagicMock, items: list[dict]
) -> None:
    tc.location.search_nearby = AsyncMock(return_value={"ResultItems": items})
    with patch(
        "fangorn.roots.geospatial.location.tools.search_nearby.tool_scope", scope
    ):
        await search_nearby_tool(
            MagicMock(),
            longitude=-74.0,
            latitude=40.7,
            output_title="out",
            radius_meters=500,
            max_results=5,
        )


_RUNNERS = {
    "geocode": _run_geocode,
    "reverse_geocode": _run_reverse_geocode,
    "search_places": _run_search_places,
    "search_nearby": _run_search_nearby,
}


class TestToolsGuardTheDeclaration:
    @pytest.mark.parametrize("tool", sorted(_RUNNERS))
    @pytest.mark.asyncio
    async def test_declares_when_all_rows_have_distinct_ids(self, tool: str):
        tc, scope = _tc()
        await _RUNNERS[tool](
            tc, scope, [_item("p1", -74.0, 40.7), _item("p2", -73.9, 40.8)]
        )
        assert _declared(tc) == "place_id"

    @pytest.mark.parametrize("tool", sorted(_RUNNERS))
    @pytest.mark.asyncio
    async def test_withholds_when_a_row_lacks_a_place_id(self, tool: str):
        tc, scope = _tc()
        await _RUNNERS[tool](
            tc, scope, [_item("p1", -74.0, 40.7), _item(None, -73.9, 40.8)]
        )
        assert _declared(tc) is None


class TestToolsHandTheirCapToStorage:
    """A search bounded by ``max_results`` can return exactly that many rows.

    Storage appends the truncation notice, but only for a caller that names the
    bound it fetched under — so the wiring is what has to be pinned, not just
    the notice helper.
    """

    @pytest.mark.parametrize("tool", sorted(_RUNNERS))
    @pytest.mark.asyncio
    async def test_the_fetched_cap_reaches_storage(self, tool: str):
        tc, scope = _tc()

        await _RUNNERS[tool](
            tc, scope, [_item("p1", -74.0, 40.7), _item("p2", -73.9, 40.8)]
        )

        # Every runner calls its tool with max_results=5.
        assert _row_cap(tc) == 5
