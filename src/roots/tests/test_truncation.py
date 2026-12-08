"""The row-cap truncation contract.

``cap_notice`` is the one place the platform states what a result sitting on its
cap means. Storage appends it, at both of its write boundaries —
``persist_and_respond`` for a single-shot write and ``finalize_incremental`` for
a streamed one — so the tests here cover the helper and the fact that a backend
actually appends it at each. The plumbing that carries a cap down to storage is
covered in ``test_arrow.py`` and in each producer's own tests.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pytest
from shapely.geometry import Point

from fangorn.heartwood.enums import DatasetStatus, TableFormat
from fangorn.heartwood.iceberg import IcebergCatalogConfig
from fangorn.roots.core import truncation
from fangorn.roots.core.storage.iceberg import IcebergStorage
from fangorn.roots.core.storage.parquet import DatasetStorage
from fangorn.roots.core.truncation import cap_notice


class TestCapNotice:
    """A result that lands exactly on the producer's row cap must say so.

    Paging stops at ``max_features`` without surfacing it, so a capped result is
    otherwise indistinguishable from a complete one and a caller can wrongly
    conclude it holds the whole layer.
    """

    def _notice(self, total_rows, row_cap):
        return cap_notice(total_rows, row_cap, workspace_id="ws", dataset_id="ds")

    def test_a_result_on_the_cap_is_reported_as_truncated(self):
        notice = self._notice(1000, 1000)

        assert "TRUNCATED" in notice
        assert "1000" in notice
        assert "Narrow the query" in notice

    def test_a_result_under_the_cap_says_nothing(self):
        assert self._notice(59, 1000) == ""

    def test_no_cap_declared_says_nothing(self):
        """Producers without a ceiling must be unaffected."""
        assert self._notice(5000, None) == ""

    def test_over_the_cap_is_also_reported(self):
        """Defensive: a producer that overshoots is still truncated."""
        assert "TRUNCATED" in self._notice(1001, 1000)

    def test_it_names_the_re_run_trap(self):
        """The agent's instinct is to re-call; the notice must pre-empt it."""
        assert "same first page" in self._notice(1000, 1000)

    def test_the_warning_attributes_the_cap_hit(self, monkeypatch):
        """A cap-hit grep is only actionable if it names what hit the cap."""
        bound = {}
        monkeypatch.setattr(
            truncation.logger, "warning", lambda _msg, **kwargs: bound.update(kwargs)
        )

        cap_notice(1000, 1000, workspace_id="ws-7", dataset_id="ds-3")

        assert bound["workspace_id"] == "ws-7"
        assert bound["dataset_id"] == "ds-3"
        assert bound["row_cap"] == 1000
        assert bound["rows"] == 1000


class TestPersistAndRespondDeclaresTruncation:
    """The single-shot boundary applies the same notice the paged one does.

    A Location, OpenSearch or STAC search returning exactly ``max_results`` rows
    is as truncated as a capped WFS fetch, and reads as complete without this.
    """

    def _storage(self) -> DatasetStorage:
        return DatasetStorage(bucket="test-bucket", prefix="x", source_name="t")

    def _gdf(self, rows: int) -> gpd.GeoDataFrame:
        return gpd.GeoDataFrame(
            {"name": [f"r{i}" for i in range(rows)]},
            geometry=[Point(i, i) for i in range(rows)],
            crs="EPSG:4326",
        )

    async def _summary(
        self, rows: int, row_cap: int | None, built: dict | None = None
    ) -> str:
        storage = self._storage()
        captured: dict = {}

        def _capture(summary):
            captured["summary"] = summary
            return ["response"]

        with (
            patch.object(DatasetStorage, "write_parquet", AsyncMock()),
            patch.object(DatasetStorage, "_build_object", MagicMock()) as build_object,
        ):
            build_object.return_value.to_mcp_response = _capture
            build_object.side_effect = lambda **kw: (
                (built.update(kw) if built is not None else None)
                or build_object.return_value
            )
            await storage.persist_and_respond(
                ctx=AsyncMock(),
                gdf=self._gdf(rows),
                workspace_id="ws-1",
                tool_call_id="call-1",
                title="t",
                description="d",
                summary=f"Found {rows} records",
                row_cap=row_cap,
            )
        return captured["summary"]

    @pytest.mark.asyncio
    async def test_a_result_on_the_cap_is_declared_truncated(self):
        summary = await self._summary(5, 5)

        assert summary.startswith("Found 5 records")
        assert "TRUNCATED" in summary
        assert "cap of 5 rows" in summary

    @pytest.mark.asyncio
    async def test_a_result_on_the_cap_marks_the_dataset_truncated(self):
        built: dict = {}
        await self._summary(5, 5, built)

        assert built["row_cap"] == 5

    @pytest.mark.asyncio
    async def test_a_result_under_the_cap_is_not_marked(self):
        built: dict = {}
        await self._summary(3, 5, built)

        assert built["row_cap"] is None

    def test_the_built_object_carries_the_cap(self):
        obj = DatasetStorage._build_object(
            id="ds",
            workspace_id="ws",
            title="t",
            description="d",
            location="s3://b/k",
            size=5,
            status=DatasetStatus.COMPLETE,
            columns=None,
            geometry_column=None,
            crs="EPSG:4326",
            extent=None,
            source="s",
            query_extent=None,
            query_time_window=None,
            query_timestamp=None,
            table_format=TableFormat.PARQUET,
            row_cap=5,
        )

        assert obj.truncated is True
        assert obj.ref.row_cap == 5

    @pytest.mark.asyncio
    async def test_a_result_under_the_cap_is_left_alone(self):
        assert await self._summary(3, 5) == "Found 3 records"

    @pytest.mark.asyncio
    async def test_an_empty_result_under_a_cap_says_nothing(self):
        assert "TRUNCATED" not in await self._summary(0, 25)

    @pytest.mark.asyncio
    async def test_a_caller_with_no_cap_is_unaffected(self):
        assert await self._summary(0, None) == "Found 0 records"


class TestFinalizeIncrementalDeclaresTruncation:
    """The streamed write is the other boundary, and must behave identically.

    A paged fetch that stops at its cap is the original case this exists for, so
    it cannot be the path that forgets — and the notice must be appended here
    rather than by the caller, or two callers will word it two ways.
    """

    def _storage(self) -> IcebergStorage:
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri="sqlite:///:memory:",
                warehouse="/tmp/warehouse",
            ),
            source_name="roots-test",
        )

    async def _summary(
        self, total_rows: int, row_cap: int | None, built: dict | None = None
    ) -> str:
        storage = self._storage()
        captured: dict = {}

        def _capture(summary):
            captured["summary"] = summary
            return ["response"]

        with (
            patch.object(
                IcebergStorage, "_finalize_table_sync", MagicMock(return_value="s3://x")
            ),
            patch.object(DatasetStorage, "_build_object", MagicMock()) as build_object,
        ):
            build_object.return_value.to_mcp_response = _capture
            build_object.side_effect = lambda **kw: (
                (built.update(kw) if built is not None else None)
                or build_object.return_value
            )
            await storage.finalize_incremental(
                ctx=AsyncMock(),
                workspace_id="ws-1",
                dataset_id="ds-1",
                title="t",
                description="d",
                summary=f"Retrieved {total_rows} features",
                total_rows=total_rows,
                row_cap=row_cap,
            )
        return captured["summary"]

    @pytest.mark.asyncio
    async def test_a_result_on_the_cap_is_declared_truncated(self):
        summary = await self._summary(1000, 1000)

        assert summary.startswith("Retrieved 1000 features")
        assert "TRUNCATED" in summary
        assert "cap of 1000 rows" in summary

    @pytest.mark.asyncio
    async def test_a_result_under_the_cap_is_left_alone(self):
        assert await self._summary(12, 1000) == "Retrieved 12 features"

    @pytest.mark.asyncio
    async def test_a_caller_with_no_cap_is_unaffected(self):
        assert await self._summary(1000, None) == "Retrieved 1000 features"

    @pytest.mark.asyncio
    async def test_the_cap_is_passed_to_the_built_object_only_when_hit(self):
        hit: dict = {}
        under: dict = {}
        await self._summary(5, 5, hit)
        await self._summary(3, 5, under)

        assert hit["row_cap"] == 5
        assert under["row_cap"] is None


class TestIcebergPersistAndRespondDeclaresTruncation:
    """The Iceberg single-shot write is the fourth boundary, and the easiest to
    miss: Location, OpenSearch and STAC all take it whenever a catalogue is
    configured, which is every real deployment."""

    def _storage(self) -> IcebergStorage:
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri="sqlite:///:memory:",
                warehouse="/tmp/warehouse",
            ),
            source_name="roots-test",
        )

    def _gdf(self, rows: int) -> gpd.GeoDataFrame:
        return gpd.GeoDataFrame(
            {"name": [f"r{i}" for i in range(rows)]},
            geometry=[Point(i, i) for i in range(rows)],
            crs="EPSG:4326",
        )

    async def _summary(
        self, rows: int, row_cap: int | None, built: dict | None = None
    ) -> str:
        storage = self._storage()
        captured: dict = {}

        def _capture(summary):
            captured["summary"] = summary
            return ["response"]

        with (
            patch.object(
                IcebergStorage, "_write_single", MagicMock(return_value="s3://x")
            ),
            patch.object(DatasetStorage, "_build_object", MagicMock()) as build_object,
        ):
            build_object.return_value.to_mcp_response = _capture
            build_object.side_effect = lambda **kw: (
                (built.update(kw) if built is not None else None)
                or build_object.return_value
            )
            await storage.persist_and_respond(
                ctx=AsyncMock(),
                gdf=self._gdf(rows),
                workspace_id="ws-1",
                tool_call_id="call-1",
                title="t",
                description="d",
                summary=f"Found {rows} records",
                row_cap=row_cap,
            )
        return captured["summary"]

    @pytest.mark.asyncio
    async def test_a_result_on_the_cap_is_declared_truncated(self):
        summary = await self._summary(5, 5)

        assert summary.startswith("Found 5 records")
        assert "TRUNCATED" in summary

    @pytest.mark.asyncio
    async def test_a_result_under_the_cap_is_left_alone(self):
        assert await self._summary(3, 5) == "Found 3 records"

    @pytest.mark.asyncio
    async def test_a_caller_with_no_cap_is_unaffected(self):
        assert await self._summary(5, None) == "Found 5 records"

    @pytest.mark.asyncio
    async def test_the_cap_is_passed_to_the_built_object_only_when_hit(self):
        hit: dict = {}
        under: dict = {}
        await self._summary(5, 5, hit)
        await self._summary(3, 5, under)

        assert hit["row_cap"] == 5
        assert under["row_cap"] is None
