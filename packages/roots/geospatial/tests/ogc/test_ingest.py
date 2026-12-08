"""Hard limits on connector ingest, and a cursor that grants nothing.

A cursor makes "fetch the rest" easy, so these pin that it cannot be used to
import past the dataset limits, into another workspace, or at an offset the
dataset does not hold — and that a written result says which of complete,
partial or limit_reached it is.
"""

import json

import pyarrow as pa
import pytest
from mcp.types import TextContent

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.iceberg import IcebergCatalogConfig
from fangorn.heartwood.models import IngestCursor
from fangorn.roots.core.storage import IcebergStorage
from fangorn.roots.geospatial.ogc.ingest import (
    IngestLimits,
    IngestRefusedError,
    decide_status,
    open_cursor,
    row_budget,
)
from fangorn.roots.geospatial.ogc.ingest_status import IngestStatus

LIMITS = IngestLimits(dataset_max_rows=100, dataset_max_bytes=10_000_000)
SNAPSHOT = "2026-11-03T07:16:10Z"


@pytest.fixture
def storage(tmp_path):
    yield IcebergStorage(
        config=IcebergCatalogConfig(
            catalog_uri=f"sqlite:///{tmp_path}/catalog.db",
            warehouse=str(tmp_path / "warehouse"),
        ),
        source_name="roots-geospatial-ogc",
    )


def _cursor(**overrides) -> IngestCursor:
    fields = {
        "server": "roots-geospatial-ogc",
        "layer": "ns:hazards",
        "offset": 3,
        "workspace_id": "ws-1",
        "dataset_id": "tc-1",
        "snapshot_at": SNAPSHOT,
        **overrides,
    }
    return IngestCursor(**fields)


async def _dataset(storage, rows: int = 3) -> None:
    await storage.begin_incremental("ws-1", "tc-1", pa.table({"n": list(range(rows))}))


async def _open(storage, cursor: IngestCursor, **kwargs):
    args = {
        "server": "roots-geospatial-ogc",
        "layer": "ns:hazards",
        "workspace_id": "ws-1",
        "storage": storage,
        "limits": LIMITS,
        **kwargs,
    }
    return await open_cursor(cursor.encode(), **args)


class TestACursorIsCheckedAgainstTheStoredDataset:
    @pytest.mark.asyncio
    async def test_a_matching_cursor_opens_with_the_stored_totals(self, storage):
        await _dataset(storage)

        cursor, state = await _open(storage, _cursor())

        assert cursor.dataset_id == "tc-1"
        assert state.rows == 3
        assert state.bytes > 0
        assert state.snapshot_id is not None

    @pytest.mark.asyncio
    async def test_garbage_is_a_validation_error(self, storage):
        with pytest.raises(IngestRefusedError) as exc:
            await open_cursor(
                "garbage",
                server="roots-geospatial-ogc",
                layer="ns:hazards",
                workspace_id="ws-1",
                storage=storage,
                limits=LIMITS,
            )

        assert exc.value.error_code == ErrorCode.VALIDATION_ERROR

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides", [{"server": "roots-geospatial-esri"}, {"layer": "ns:other"}]
    )
    async def test_another_tools_cursor_is_refused(self, storage, overrides):
        await _dataset(storage)

        with pytest.raises(IngestRefusedError, match="different tool"):
            await _open(storage, _cursor(**overrides))

    @pytest.mark.asyncio
    async def test_another_workspaces_cursor_is_denied(self, storage):
        await _dataset(storage)

        with pytest.raises(IngestRefusedError) as exc:
            await _open(storage, _cursor(workspace_id="ws-other"))

        assert exc.value.error_code == ErrorCode.PERMISSION_DENIED
        assert "ws-other" not in exc.value.message

    @pytest.mark.asyncio
    async def test_a_missing_dataset_is_not_found(self, storage):
        with pytest.raises(IngestRefusedError) as exc:
            await _open(storage, _cursor())

        assert exc.value.error_code == ErrorCode.DATASET_NOT_FOUND

    @pytest.mark.asyncio
    @pytest.mark.parametrize("offset", [0, 2, 4])
    async def test_an_offset_the_dataset_does_not_hold_is_stale(self, storage, offset):
        """An edited or superseded cursor would skip or repeat rows."""
        await _dataset(storage)

        with pytest.raises(IngestRefusedError, match="stale"):
            await _open(storage, _cursor(offset=offset))

    @pytest.mark.asyncio
    async def test_a_full_dataset_cannot_be_continued(self, storage):
        await _dataset(storage, rows=3)
        full = IngestLimits(dataset_max_rows=3, dataset_max_bytes=10_000_000)

        with pytest.raises(IngestRefusedError) as exc:
            await _open(storage, _cursor(), limits=full)

        assert exc.value.error_code == ErrorCode.UPSTREAM_TOO_LARGE


class TestAQueryOverTheDatasetLimitIsContinuedNotCutOff:
    """No cliff: a query matching more than a dataset may hold gets a cursor
    like any other, and is stopped by the dataset limit, not by its count."""

    def test_a_count_over_the_limit_is_still_partial_with_a_cursor(self):
        status = _status(matched=43_000)

        assert status.status == "partial"
        assert status.cursor is not None
        assert status.dataset_max_rows == LIMITS.dataset_max_rows

    def test_the_hint_says_the_cursor_cannot_reach_every_match(self):
        hint = _status(matched=43_000).hint()

        assert "25 of 43,000" in hint
        assert "at most 100" in hint
        assert "narrow the query" in hint

    @pytest.mark.parametrize("matched", [None, 60, 100])
    def test_a_count_within_the_limit_carries_no_limit(self, matched):
        assert _status(matched=matched).dataset_max_rows is None

    def test_it_ends_at_the_dataset_limit_as_limit_reached(self):
        status = _status(added=75, held_before=25, budget=75, matched=43_000)

        assert status.status == "limit_reached"
        assert status.reason == "dataset_rows"
        assert status.cursor is None
        assert "100 of 43,000" in status.hint()
        assert "not a representative sample" in status.hint()


class TestTheRowBudget:
    @pytest.mark.parametrize(
        "max_features, held, expected",
        [(25, 0, 25), (25, 90, 10), (500, 0, 100), (25, 99, 1)],
    )
    def test_a_call_fetches_its_cap_within_what_the_dataset_has_left(
        self, max_features, held, expected
    ):
        assert row_budget(max_features, held, LIMITS) == expected


def _status(**overrides):
    args = {
        "added": 25,
        "held_before": 0,
        "budget": 25,
        "matched": 60,
        "stored_bytes": 1_000,
        "limits": LIMITS,
        "next_cursor": _cursor(offset=25),
        "snapshot_at": SNAPSHOT,
        **overrides,
    }
    return decide_status(**args)


class TestTheStatusSaysHowCompleteTheResultIs:
    def test_counted_rows_left_over_is_partial_with_a_cursor(self):
        status = _status()

        assert status.status == "partial"
        assert status.reason == "row_cap"
        assert IngestCursor.decode(status.cursor).offset == 25
        assert status.matched == 60

    def test_every_counted_row_held_is_complete(self):
        status = _status(added=10, held_before=50, matched=60)

        assert status.status == "complete"
        assert status.cursor is None
        assert status.total_rows == 60

    @pytest.mark.parametrize("added, expected", [(25, "partial"), (24, "complete")])
    def test_uncounted_a_full_budget_means_more(self, added, expected):
        assert _status(added=added, matched=None).status == expected

    def test_the_row_limit_ends_continuation(self):
        status = _status(added=10, held_before=90, budget=10, matched=500)

        assert status.status == "limit_reached"
        assert status.reason == "dataset_rows"
        assert status.cursor is None

    def test_the_byte_limit_ends_continuation(self):
        status = _status(stored_bytes=10_000_000)

        assert status.status == "limit_reached"
        assert status.reason == "dataset_bytes"
        assert status.cursor is None

    def test_without_a_continuable_backend_partial_has_no_cursor(self):
        status = _status(next_cursor=None)

        assert status.status == "partial"
        assert status.cursor is None

    def test_an_unsorted_cursor_is_flagged_best_effort(self):
        status = _status(next_cursor=_cursor(offset=25, sort_by=None))

        assert status.ordering == "best_effort"


class TestTheStatusLineRendersOnThePreview:
    def test_render_is_a_labelled_json_line_without_nulls(self):
        status = IngestStatus(
            status="complete", rows=12, total_rows=12, snapshot_at=SNAPSHOT
        )

        line = status.render()

        assert line.startswith("Ingest status: ")
        assert json.loads(line.removeprefix("Ingest status: ")) == {
            "status": "complete",
            "rows": 12,
            "total_rows": 12,
            "snapshot_at": SNAPSHOT,
        }

    def test_a_partial_result_tells_the_agent_to_pass_the_cursor(self):
        response = [TextContent(type="text", text="preview")]

        _status().append_to(response)

        preview = response[0].text.splitlines()
        assert preview[0] == "preview"
        assert "ingest_cursor" in preview[1]
        assert preview[2].startswith("Ingest status: ")

    def test_a_complete_result_adds_only_the_status(self):
        response = [TextContent(type="text", text="preview")]

        _status(added=60, matched=60).append_to(response)

        assert len(response[0].text.splitlines()) == 2


class TestARollbackUndoesOnlyItsOwnAppends:
    """Replicas don't share the continuation lock: two pods can append to one
    dataset at once, and one pod's rollback must not delete the other's rows."""

    @staticmethod
    async def _rows(storage) -> int:
        return (await storage.open_continuation("ws-1", "tc-1")).rows

    @pytest.mark.asyncio
    async def test_its_own_appends_are_rolled_back(self, storage):
        await _dataset(storage, rows=3)
        start = await storage.open_continuation("ws-1", "tc-1")
        page = pa.table({"n": [10, 11]})
        await storage.append_page("ws-1", "tc-1", page, writer="mine")
        await storage.append_page("ws-1", "tc-1", page, writer="mine")

        undone = await storage.rollback_continuation(
            "ws-1", "tc-1", start.snapshot_id, "mine"
        )

        assert undone is True
        assert await self._rows(storage) == 3

    @pytest.mark.asyncio
    async def test_another_replicas_append_leaves_the_table_alone(self, storage):
        await _dataset(storage, rows=3)
        start = await storage.open_continuation("ws-1", "tc-1")
        page = pa.table({"n": [10, 11]})
        await storage.append_page("ws-1", "tc-1", page, writer="mine")
        await storage.append_page("ws-1", "tc-1", page, writer="other-pod")

        undone = await storage.rollback_continuation(
            "ws-1", "tc-1", start.snapshot_id, "mine"
        )

        assert undone is False
        assert await self._rows(storage) == 7, (
            "a rollback deleted rows another replica committed"
        )

    @pytest.mark.asyncio
    async def test_the_extra_rows_make_the_cursor_stale(self, storage):
        await _dataset(storage, rows=3)
        start = await storage.open_continuation("ws-1", "tc-1")
        await storage.append_page(
            "ws-1", "tc-1", pa.table({"n": [10]}), writer="other-pod"
        )
        await storage.rollback_continuation("ws-1", "tc-1", start.snapshot_id, "mine")

        with pytest.raises(IngestRefusedError, match="stale"):
            await _open(storage, _cursor(offset=3))


class TestAShortServerIsNotReportedComplete:
    def test_a_counted_query_that_gets_no_more_rows_is_partial(self):
        """Count 60, 25 held, and the server returns nothing at offset 25."""
        status = _status(added=0, held_before=25, matched=60)

        assert status.status == "partial"
        assert status.reason == "source_ended"
        assert status.cursor is None
        assert "25 of 60" in status.hint()

    def test_an_uncounted_query_that_gets_no_rows_is_complete(self):
        assert _status(added=0, matched=None).status == "complete"


class TestAChangedSourceIsNotContinued:
    """Paging stopped because the source changed ahead of the offset: a cursor
    would resume over a different order, so none is issued."""

    @pytest.mark.parametrize("added", [0, 10])
    def test_it_is_partial_with_no_cursor(self, added):
        status = _status(added=added, held_before=25, source_changed=True)

        assert (status.status, status.reason) == ("partial", "source_changed")
        assert status.cursor is None
        assert "skip or repeat" in status.hint()

    def test_it_wins_over_a_count_that_looks_complete(self):
        """The count was taken before the change, so it proves nothing."""
        status = _status(added=35, held_before=25, source_changed=True)

        assert status.reason == "source_changed"
