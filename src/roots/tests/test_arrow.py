"""Tests for shared Arrow utilities.

Tests the Arrow-based data-motion helpers used by paginated servers
(ESRI, OGC WFS) when streaming to Iceberg.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pyarrow as pa
import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.core.arrow import (
    classify_external_error,
    describe_external_error,
    geojson_features_to_arrow,
    merge_bounds,
    reconcile_schema,
    sanitize_null_columns,
    stream_pages_to_storage,
)
from fangorn.roots.core.paging import ResponseTooLargeError
from fangorn.roots.core.storage.continuation import ContinuationState

# ============================================================================
# sanitize_null_columns
# ============================================================================


class TestSanitizeNullColumns:
    """Tests for null-typed column sanitization."""

    def test_null_columns_cast_to_string(self):
        """Null-typed columns are cast to pa.string()."""
        table = pa.table({
            "name": pa.array(["a", "b"]),
            "empty": pa.array([None, None], type=pa.null()),
        })
        result = sanitize_null_columns(table)
        assert result.schema.field("empty").type == pa.string()
        assert result.column("empty").to_pylist() == [None, None]

    def test_no_null_columns_returns_same_table(self):
        """Tables without null columns pass through unchanged."""
        table = pa.table({"x": pa.array([1, 2]), "y": pa.array(["a", "b"])})
        result = sanitize_null_columns(table)
        assert result is table

    def test_multiple_null_columns(self):
        """Multiple null columns are all cast."""
        table = pa.table({
            "a": pa.array([None, None], type=pa.null()),
            "b": pa.array([1, 2]),
            "c": pa.array([None, None], type=pa.null()),
        })
        result = sanitize_null_columns(table)
        assert result.schema.field("a").type == pa.string()
        assert result.schema.field("b").type == pa.int64()
        assert result.schema.field("c").type == pa.string()

    def test_empty_table(self):
        """Empty table with null columns works."""
        table = pa.table({"x": pa.array([], type=pa.null())})
        result = sanitize_null_columns(table)
        assert result.schema.field("x").type == pa.string()
        assert len(result) == 0


# ============================================================================
# reconcile_schema
# ============================================================================


class TestReconcileSchema:
    """Tests for schema reconciliation between pages."""

    def test_matching_schemas_pass_through(self):
        """Pages with matching schemas are returned as-is."""
        schema = pa.schema([pa.field("x", pa.int64())])
        page = pa.table({"x": pa.array([1, 2])})
        result = reconcile_schema(page, schema)
        assert result is page

    def test_type_mismatch_casts_column(self):
        """Mismatched column types are cast to the table schema type."""
        table_schema = pa.schema([
            pa.field("val", pa.string()),
            pa.field("id", pa.int64()),
        ])
        page = pa.table({
            "val": pa.array([10, 20], type=pa.int64()),
            "id": pa.array([1, 2]),
        })
        result = reconcile_schema(page, table_schema)
        assert result.schema.field("val").type == pa.string()
        assert result.column("val").to_pylist() == ["10", "20"]

    def test_missing_column_filled_with_nulls(self):
        """Columns missing from the page are filled with typed nulls."""
        table_schema = pa.schema([
            pa.field("a", pa.int64()),
            pa.field("b", pa.string()),
        ])
        page = pa.table({"a": pa.array([1, 2])})
        result = reconcile_schema(page, table_schema)
        assert result.column("b").to_pylist() == [None, None]
        assert result.schema.field("b").type == pa.string()

    def test_invalid_cast_fills_nulls(self):
        """Uncastable columns are filled with typed nulls instead of crashing."""
        table_schema = pa.schema([pa.field("x", pa.int64())])
        page = pa.table({"x": pa.array(["not_a_number", "also_not"])})
        result = reconcile_schema(page, table_schema)
        assert result.schema.field("x").type == pa.int64()
        assert result.column("x").to_pylist() == [None, None]


# ============================================================================
# merge_bounds
# ============================================================================


class TestMergeBounds:
    """Tests for bounding box accumulation."""

    def test_both_none_returns_none(self):
        assert merge_bounds(None, None) is None

    def test_extent_none_returns_page_copy(self):
        page = [1.0, 2.0, 3.0, 4.0]
        result = merge_bounds(None, page)
        assert result == page
        assert result is not page  # must be a copy

    def test_page_none_returns_extent(self):
        extent = [1.0, 2.0, 3.0, 4.0]
        assert merge_bounds(extent, None) is extent

    def test_merge_expands_bounds(self):
        extent = [0.0, 0.0, 10.0, 10.0]
        page = [-5.0, -5.0, 5.0, 15.0]
        result = merge_bounds(extent, page)
        assert result == [-5.0, -5.0, 10.0, 15.0]

    def test_merge_shrinks_nothing(self):
        """Page fully inside extent doesn't change it."""
        extent = [0.0, 0.0, 10.0, 10.0]
        page = [2.0, 2.0, 8.0, 8.0]
        result = merge_bounds(extent, page)
        assert result == [0.0, 0.0, 10.0, 10.0]


# ============================================================================
# geojson_features_to_arrow
# ============================================================================


class TestGeojsonFeaturesToArrow:
    """Tests for GeoJSON feature to Arrow conversion."""

    def test_empty_features(self):
        table, bounds = geojson_features_to_arrow([])
        assert table.num_rows == 0
        assert "geometry" in table.column_names
        assert bounds is None

    def test_features_with_point_geometry(self):
        features = [
            {
                "geometry": {"type": "Point", "coordinates": [-122.4, 37.8]},
                "properties": {"name": "SF"},
            }
        ]
        table, bounds = geojson_features_to_arrow(features)
        assert table.num_rows == 1
        assert "geometry" in table.column_names
        assert "name" in table.column_names
        # WKT should contain POINT
        wkt = table.column("geometry").to_pylist()[0]
        assert "POINT" in wkt
        # Bounds should be the point itself
        assert bounds is not None
        assert bounds[0] == pytest.approx(-122.4)
        assert bounds[1] == pytest.approx(37.8)

    def test_features_without_geometry(self):
        features = [
            {"geometry": None, "properties": {"val": 42}},
        ]
        table, bounds = geojson_features_to_arrow(features)
        assert table.num_rows == 1
        assert table.column("geometry").to_pylist() == [None]
        assert bounds is None

    def test_mixed_geometry_and_null(self):
        features = [
            {
                "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
                "properties": {"id": 1},
            },
            {"geometry": None, "properties": {"id": 2}},
        ]
        table, bounds = geojson_features_to_arrow(features)
        assert table.num_rows == 2
        assert bounds is not None

    def test_null_columns_sanitized(self):
        """All-null property columns get cast to string."""
        features = [
            {
                "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
                "properties": {"real": "data", "sparse": None},
            },
            {
                "geometry": {"type": "Point", "coordinates": [1.0, 1.0]},
                "properties": {"real": "more", "sparse": None},
            },
        ]
        table, _ = geojson_features_to_arrow(features)
        # sparse column should be string (from sanitize), not null type
        assert table.schema.field("sparse").type == pa.string()


# ============================================================================
# classify_external_error
# ============================================================================


class TestClassifyExternalError:
    """Tests for error classification."""

    def test_httpx_timeout(self):
        exc = httpx.ReadTimeout("read timed out")
        assert classify_external_error(exc) == ErrorCode.TIMEOUT

    def test_response_too_large(self):
        # The URL mentions "timeout" to prove the type check wins over text.
        exc = ResponseTooLargeError("http://t/wfs?timeout=5", 9_000, 1_000)
        assert classify_external_error(exc) == ErrorCode.UPSTREAM_TOO_LARGE

    def test_httpx_connect_error(self):
        exc = httpx.ConnectError("connection refused")
        assert classify_external_error(exc) == ErrorCode.CONNECTION_ERROR

    def test_httpx_429(self):
        response = MagicMock(spec=httpx.Response)
        response.status_code = 429
        exc = httpx.HTTPStatusError(
            "rate limited", request=MagicMock(), response=response
        )
        assert classify_external_error(exc) == ErrorCode.RATE_LIMITED

    def test_httpx_503(self):
        response = MagicMock(spec=httpx.Response)
        response.status_code = 503
        exc = httpx.HTTPStatusError(
            "unavailable", request=MagicMock(), response=response
        )
        assert classify_external_error(exc) == ErrorCode.SERVICE_UNAVAILABLE

    def test_string_fallback_timeout(self):
        exc = RuntimeError("request timeout after 30s")
        assert classify_external_error(exc) == ErrorCode.TIMEOUT

    def test_string_fallback_rate_limit(self):
        exc = RuntimeError("HTTP 429 rate limit exceeded")
        assert classify_external_error(exc) == ErrorCode.RATE_LIMITED

    def test_string_fallback_connection(self):
        exc = RuntimeError("connection reset by peer")
        assert classify_external_error(exc) == ErrorCode.CONNECTION_ERROR

    def test_string_fallback_unavailable(self):
        exc = RuntimeError("503 Service Unavailable")
        assert classify_external_error(exc) == ErrorCode.SERVICE_UNAVAILABLE

    def test_generic_error(self):
        exc = RuntimeError("something went wrong")
        assert classify_external_error(exc) == ErrorCode.INVOCATION_ERROR


# ============================================================================
# describe_external_error
# ============================================================================

_SECRET_URL = "https://services.example.com/arcgis/rest/X/0/query?token=s3cret&f=json"


class TestDescribeExternalError:
    """Tool-error messages are never empty and never leak query strings."""

    def test_empty_timeout_names_type_and_endpoint(self):
        exc = httpx.ReadTimeout("", request=httpx.Request("GET", _SECRET_URL))

        message = describe_external_error(exc)

        assert message == (
            "ReadTimeout calling https://services.example.com/arcgis/rest/X/0/query"
        )

    def test_request_error_keeps_its_message(self):
        exc = httpx.ConnectError(
            "connection refused", request=httpx.Request("GET", _SECRET_URL)
        )

        message = describe_external_error(exc)

        assert message.startswith("ConnectError calling https://services.example.com/")
        assert message.endswith(": connection refused")

    def test_status_error_omits_query_secrets(self):
        request = httpx.Request("GET", _SECRET_URL)
        response = httpx.Response(503, request=request)
        exc = httpx.HTTPStatusError(
            str(_SECRET_URL), request=request, response=response
        )

        message = describe_external_error(exc)

        assert "s3cret" not in message
        assert "HTTP 503" in message
        assert "services.example.com/arcgis/rest/X/0/query" in message

    def test_httpx_error_without_request_falls_back_to_type(self):
        assert describe_external_error(httpx.ReadTimeout("")) == "ReadTimeout"

    def test_non_httpx_error_uses_its_message(self):
        assert describe_external_error(RuntimeError("boom")) == "boom"

    def test_non_httpx_error_with_empty_message_uses_type(self):
        assert describe_external_error(TimeoutError()) == "TimeoutError"


# ============================================================================
# stream_pages_to_storage
# ============================================================================


class TestStreamPagesToStorage:
    """Tests for the incremental write orchestrator."""

    @pytest.mark.asyncio
    async def test_single_page_lifecycle(self):
        """Single page: begin + finalize, no append_page calls."""
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock()
        storage.finalize_incremental = AsyncMock(return_value=["ok"])

        page = pa.table({"geometry": pa.array(["POINT(0 0)"]), "val": pa.array([1])})

        async def pages():
            yield page, [0.0, 0.0, 0.0, 0.0]

        result = await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="Test dataset",
            summary_template="Got {total_rows} rows",
        )

        storage.begin_incremental.assert_awaited_once()
        storage.append_page.assert_not_awaited()
        storage.finalize_incremental.assert_awaited_once()
        # Check summary has row count substituted
        call_kwargs = storage.finalize_incremental.call_args.kwargs
        assert call_kwargs["summary"] == "Got 1 rows"
        assert result == ["ok"]

    @pytest.mark.asyncio
    async def test_multi_page_lifecycle(self):
        """Multiple pages: begin + N-1 appends + finalize."""
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock(return_value=2)
        storage.finalize_incremental = AsyncMock(return_value=["ok"])

        page1 = pa.table({"x": pa.array([1, 2])})
        page2 = pa.table({"x": pa.array([3, 4])})

        async def pages():
            yield page1, None
            yield page2, None

        await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="{total_rows} total",
        )

        storage.begin_incremental.assert_awaited_once()
        storage.append_page.assert_awaited_once()
        call_kwargs = storage.finalize_incremental.call_args.kwargs
        assert call_kwargs["total_rows"] == 4

    @pytest.mark.asyncio
    async def test_empty_pages_returns_empty_result(self):
        """No pages yields empty result."""
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.empty_result = MagicMock(return_value=["empty"])

        async def pages():
            return
            yield  # make it an async generator

        result = await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="{total_rows}",
        )

        storage.empty_result.assert_called_once()
        assert result == ["empty"]

    @pytest.mark.asyncio
    async def test_error_triggers_rollback(self):
        """Errors after begin_incremental trigger rollback."""
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock(side_effect=RuntimeError("write failed"))
        storage.rollback_incremental = AsyncMock()

        page1 = pa.table({"x": pa.array([1])})
        page2 = pa.table({"x": pa.array([2])})

        async def pages():
            yield page1, None
            yield page2, None

        with pytest.raises(RuntimeError, match="write failed"):
            await stream_pages_to_storage(
                storage=storage,
                pages=pages(),
                ctx=MagicMock(),
                workspace_id="ws-1",
                dataset_id="ds-1",
                title="Test",
                description="desc",
                summary_template="{total_rows}",
            )

        storage.rollback_incremental.assert_awaited_once_with("ws-1", "ds-1")

    @staticmethod
    async def _stream_failing_with(storage, error, continuation=None):
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock(side_effect=error)
        storage.rollback_incremental = AsyncMock()
        storage.rollback_continuation = AsyncMock(return_value=True)

        async def pages():
            yield pa.table({"x": pa.array([1])}), None
            yield pa.table({"x": pa.array([2])}), None

        await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="{total_rows}",
            continuation=continuation,
        )

    @pytest.mark.asyncio
    async def test_a_cancelled_write_is_rolled_back(self):
        """A timeout or disconnect cancels the call; its partial table must
        not be left behind."""
        storage = AsyncMock()

        with pytest.raises(asyncio.CancelledError):
            await self._stream_failing_with(storage, asyncio.CancelledError())

        storage.rollback_incremental.assert_awaited_once_with("ws-1", "ds-1")

    @pytest.mark.asyncio
    async def test_a_cancelled_continuation_rolls_back_its_own_appends(self):
        storage = AsyncMock()
        start = ContinuationState(rows=5, bytes=100, snapshot_id=42)

        with pytest.raises(asyncio.CancelledError):
            await self._stream_failing_with(
                storage, asyncio.CancelledError(), continuation=start
            )

        args = storage.rollback_continuation.await_args.args
        assert args[:3] == ("ws-1", "ds-1", 42)
        writer = storage.append_page.await_args.kwargs["writer"]
        assert writer and args[3] == writer, (
            "the rollback must name the writer the appends were tagged with"
        )
        storage.rollback_incremental.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_bounds_accumulated_across_pages(self):
        """Extent is the union of all page bounds."""
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock(return_value=1)
        storage.finalize_incremental = AsyncMock(return_value=["ok"])

        page1 = pa.table({"x": pa.array([1])})
        page2 = pa.table({"x": pa.array([2])})

        async def pages():
            yield page1, [0.0, 0.0, 5.0, 5.0]
            yield page2, [-1.0, -1.0, 3.0, 10.0]

        await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="{total_rows}",
        )

        call_kwargs = storage.finalize_incremental.call_args.kwargs
        assert call_kwargs["extent"] == [-1.0, -1.0, 5.0, 10.0]

    @pytest.mark.asyncio
    async def test_parquet_fallback_collects_and_persists(self):
        """Non-incremental storage collects pages into persist_and_respond."""
        storage = AsyncMock()
        storage.supports_incremental = False
        storage.persist_and_respond = AsyncMock(return_value=["ok"])

        page1 = pa.table({
            "geometry": pa.array(["POINT(0 0)"]),
            "val": pa.array([1]),
        })
        page2 = pa.table({
            "geometry": pa.array(["POINT(1 1)"]),
            "val": pa.array([2]),
        })

        async def pages():
            yield page1, [0.0, 0.0, 0.0, 0.0]
            yield page2, [1.0, 1.0, 1.0, 1.0]

        result = await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="Got {total_rows} rows",
        )

        # Should NOT call incremental methods
        storage.begin_incremental.assert_not_awaited()
        storage.append_page.assert_not_awaited()
        # Should call persist_and_respond with a GeoDataFrame
        storage.persist_and_respond.assert_awaited_once()
        call_kwargs = storage.persist_and_respond.call_args.kwargs
        assert call_kwargs["summary"] == "Got 2 rows"
        assert len(call_kwargs["gdf"]) == 2
        assert result == ["ok"]

    @pytest.mark.asyncio
    async def test_parquet_fallback_empty_pages(self):
        """Non-incremental storage returns empty_result for no pages."""
        storage = AsyncMock()
        storage.supports_incremental = False
        storage.empty_result = MagicMock(return_value=["empty"])

        async def pages():
            return
            yield  # make it an async generator

        result = await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="{total_rows}",
        )

        storage.empty_result.assert_called_once()
        assert result == ["empty"]

    @pytest.mark.asyncio
    async def test_the_row_cap_reaches_the_streaming_write(self):
        """The cap has to survive the plumbing, or storage cannot declare it.

        Storage is where the notice is appended (``test_truncation.py`` covers
        that); what this boundary owes is handing the cap over, on both paths.
        """
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock()
        storage.finalize_incremental = AsyncMock(return_value=["ok"])

        page = pa.table({"x": pa.array(list(range(5)))})

        async def pages():
            yield page, None

        await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="Got {total_rows} rows",
            row_cap=5,
        )

        kwargs = storage.finalize_incremental.call_args.kwargs
        assert kwargs["row_cap"] == 5
        # The notice is storage's to add, so this boundary must not pre-empt it.
        assert kwargs["summary"] == "Got 5 rows"

    @pytest.mark.asyncio
    async def test_the_row_cap_reaches_the_collect_write(self):
        storage = AsyncMock()
        storage.supports_incremental = False
        storage.persist_and_respond = AsyncMock(return_value=["ok"])

        page = pa.table({"val": pa.array([1, 2, 3])})

        async def pages():
            yield page, None

        await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="Got {total_rows} rows",
            row_cap=3,
        )

        kwargs = storage.persist_and_respond.call_args.kwargs
        assert kwargs["row_cap"] == 3
        assert kwargs["summary"] == "Got 3 rows"

    @pytest.mark.asyncio
    async def test_a_caller_with_no_cap_hands_over_none(self):
        """Most producers have no cap; they must not acquire a phantom one."""
        storage = AsyncMock()
        storage.supports_incremental = True
        storage.begin_incremental = AsyncMock()
        storage.append_page = AsyncMock()
        storage.finalize_incremental = AsyncMock(return_value=["ok"])

        async def pages():
            yield pa.table({"x": pa.array([1, 2])}), None

        await stream_pages_to_storage(
            storage=storage,
            pages=pages(),
            ctx=MagicMock(),
            workspace_id="ws-1",
            dataset_id="ds-1",
            title="Test",
            description="desc",
            summary_template="Got {total_rows} rows",
        )

        assert storage.finalize_incremental.call_args.kwargs["row_cap"] is None
