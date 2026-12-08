"""Tests for AnalyticsNamespace — ref-only signatures, no location args."""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.analytics import AnalyticsNamespace


@pytest.fixture()
def invoker():
    mock = MagicMock()
    mock.invoke = MagicMock(return_value={"status": "ok"})
    mock.coerce_ref = MagicMock(side_effect=lambda v: v)
    return mock


@pytest.fixture()
def analytics(invoker):
    return AnalyticsNamespace(invoker)


class TestAnalyticsSummarize:
    def test_summarize_passes_dataset_id_through(self, invoker, analytics):
        analytics.summarize("ds-1")
        invoker.coerce_ref.assert_called_once_with("ds-1")
        invoker.invoke.assert_called_once_with(
            "roots-platform-analytics_SummarizeDataset",
            {"dataset": "ds-1"},
        )

    def test_summarize_has_no_location_param(self):
        sig = inspect.signature(AnalyticsNamespace.summarize)
        assert "location" not in sig.parameters


def _sql_invoker(handle):
    """An invoker whose RunSQLQuery returns ``handle`` (which carries its result
    rows inline on ``handle['data']``) — models the ONE-call flow sql() performs.
    Asserts sql() never makes a second (read-back) call."""

    def invoke(name, args, **kw):
        if name == "roots-platform-analytics_RunSQLQuery":
            return handle
        raise AssertionError(f"sql() made an unexpected 2nd call: {name}")

    mock = MagicMock()
    mock.invoke = MagicMock(side_effect=invoke)
    mock.coerce_ref = MagicMock(side_effect=lambda v: v)
    return mock


def _handle(rows, **extra):
    """A RunSQLQuery result handle carrying its rows inline under ``data``."""
    h = {"id": "res-1", "location": "s3://b/x.parquet", "size": len(rows), "data": rows}
    h.update(extra)
    return h


class TestAnalyticsSQL:
    def test_sql_sends_correct_runsql_args(self):
        """The outgoing RunSQLQuery call is unchanged (datasets/query/result_name)."""
        inv = _sql_invoker(_handle([{"n": 1}]))
        AnalyticsNamespace(inv).sql(["ds-1", "ds-2"], query="SELECT 1", title="joined")
        first = inv.invoke.call_args_list[0]
        assert first.args[0] == "roots-platform-analytics_RunSQLQuery"
        assert first.args[1] == {
            "datasets": ["ds-1", "ds-2"],
            "sql_query": "SELECT 1",
            "result_name": "joined",
        }

    def test_sql_returns_full_result_in_one_call(self):
        """sql() returns the RESULT ROWS as a DataFrame you compute on, from ONE
        call (rows ride inline on the handle — no PreviewDataset read-back)."""
        import pandas as pd

        rows = [{"day": "d1", "n": 10}, {"day": "d2", "n": 20}, {"day": "d3", "n": 30}]
        inv = _sql_invoker(_handle(rows))
        df = AnalyticsNamespace(inv).sql(
            ["ds-1"], "SELECT day, count(*) n ... GROUP BY day"
        )
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 3
        assert df["n"].sum() == 60  # compute locally — the whole point
        # Exactly ONE gateway call — the rows came with the query, no read-back.
        assert inv.invoke.call_count == 1

    def test_sql_handle_on_attrs_is_stripped_of_row_data(self):
        """The persisted handle rides on df.attrs['dataset'] for chaining — but
        WITHOUT the bulky inline rows, so a later chain/save doesn't re-send the
        whole result set as a tool argument."""
        rows = [{"n": i} for i in range(5)]
        inv = _sql_invoker(_handle(rows))
        df = AnalyticsNamespace(inv).sql(["ds-1"], "SELECT n FROM t")
        handle_on_attrs = df.attrs["dataset"]
        assert handle_on_attrs["id"] == "res-1"
        assert "data" not in handle_on_attrs  # rows stripped from the handle
        assert len(df) == 5  # but the frame still has every row

    def test_sql_result_feeds_into_coerce_ref_via_attrs(self):
        """A sql() result can be passed straight into another tool: coerce_ref
        resolves it through .attrs['dataset'] (the row-stripped handle)."""
        from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker

        inv = _sql_invoker(_handle([{"n": 1}, {"n": 2}]))
        df = AnalyticsNamespace(inv).sql(["ds-1"], "SELECT 1")
        # Use a REAL invoker's coerce_ref (not the mock) to prove the resolution.
        real = SDKToolInvoker.__new__(SDKToolInvoker)
        ref = real.coerce_ref(df)
        assert ref["id"] == "res-1"
        assert "data" not in ref  # chaining never re-sends the rows

    def test_sql_result_too_large_raises_catchable_error(self):
        """When the server withholds rows (result too large to inline), sql()
        raises a clear, catchable error naming the recovery — NEVER a silent
        empty/partial frame. size>0 but no 'data' is the withheld signal."""
        # Handle reports rows but carries NO inline data (server tripped the fuse).
        handle = {"id": "res-1", "location": "s3://b/x.parquet", "size": 5_000_000}
        inv = _sql_invoker(handle)
        with pytest.raises(ValueError, match="not delivered inline") as exc:
            AnalyticsNamespace(inv).sql(["ds-1"], "SELECT * FROM huge")
        # The row count cannot prove the byte fuse tripped, so it is not claimed.
        assert "too large" not in str(exc.value)
        assert "5000000 rows" in str(exc.value)

    def test_sql_malformed_inline_rows_are_named_as_malformed(self):
        """A DATA block that arrived but is not a list of records is not 'too large'."""
        handle = {"id": "res-1", "size": 3, "data": "not-a-list"}
        inv = _sql_invoker(handle)
        with pytest.raises(ValueError, match="malformed") as exc:
            AnalyticsNamespace(inv).sql(["ds-1"], "SELECT 1")
        assert "too large" not in str(exc.value)

    def test_sql_unknown_size_is_named_as_unknown(self):
        """No row count and no rows: say the size is unknown, not that it is big."""
        handle = {"id": "res-1", "location": "s3://b/x.parquet"}
        inv = _sql_invoker(handle)
        with pytest.raises(ValueError, match="size is unknown") as exc:
            AnalyticsNamespace(inv).sql(["ds-1"], "SELECT 1")
        assert "too large" not in str(exc.value)

    def test_sql_empty_result_returns_empty_frame(self):
        """An empty result (size==0) returns an empty frame carrying the handle —
        count/sum on it are correctly 0/empty, and it still chains."""
        import pandas as pd

        handle = {"id": "res-1", "size": 0, "location": "", "data": []}
        inv = _sql_invoker(handle)
        df = AnalyticsNamespace(inv).sql(["ds-1"], "SELECT * WHERE 1=0")
        assert isinstance(df, pd.DataFrame)
        assert len(df) == 0
        assert df.attrs["dataset"]["id"] == "res-1"
        assert inv.invoke.call_count == 1

    def test_sql_empty_result_keeps_its_columns(self):
        """A zero-row result that recorded its schema frames with those columns,
        so a script can sum or filter a column of a result that found nothing."""
        handle = {
            "id": "res-1",
            "size": 0,
            "location": "s3://b/res-1.parquet",
            "dimensions": {"tabular": {"columns": [{"name": "mag", "type": "double"}]}},
            "data": [],
        }
        df = AnalyticsNamespace(_sql_invoker(handle)).sql(["ds-1"], "SELECT mag")
        assert list(df.columns) == ["mag"]
        assert df["mag"].sum() == 0

    def test_sql_error_dict_passes_through(self):
        """A non-dataset handle (e.g. an error/text dict) is returned unchanged so
        the real message surfaces instead of a confusing empty frame."""
        inv = _sql_invoker({"text": "query failed: no such column"})
        out = AnalyticsNamespace(inv).sql(["ds-1"], "SELECT bad")
        assert out == {"text": "query failed: no such column"}
        assert inv.invoke.call_count == 1  # no read-back attempted

    def test_sql_is_one_call_one_budget_slot(self):
        """One agent-facing sql() makes ONE gateway call and costs ONE thrash-
        budget slot — the rows arrive with the query, no read-back to exempt."""
        from unittest.mock import MagicMock

        from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker

        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock())
        handle = _handle([{"n": 1}, {"n": 2}])

        def _invoke(name, args, **kw):
            inv._guard_thrash(name, args)
            return handle

        inv.invoke = _invoke  # type: ignore[method-assign]

        AnalyticsNamespace(inv).sql(["ds-1"], "SELECT day, count(*) n GROUP BY day")

        assert inv._total_calls == 1

    def test_sql_result_survives_pandas_ops_with_bound_handle_on_attrs(self):
        """A sql() result whose .attrs['dataset'] is a real invoker-bound handle
        must survive ordinary pandas ops.

        Regression for a nasty bug: pandas deep-copies df.attrs inside
        __finalize__ on to_string()/iterrows()/slicing, which deep-copied the
        bound WorkspaceObject → its invoker → the event loop's RLock →
        'TypeError: cannot pickle _thread.RLock'. That crashed EVERY cell after
        sql(), turning the fix into a thrash. The handle's __deepcopy__ shares the
        invoker by reference; this proves the whole path is copy-safe end to end.
        """
        import threading

        import pandas as pd

        from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import (
            WorkspaceObject,
        )

        class _LoopBoundInvoker:
            # Mimics the real invoker: holds an RLock (like the event loop) that
            # cannot be pickled/deep-copied.
            def __init__(self) -> None:
                self._lock = threading.RLock()

            def coerce_ref(self, v):  # noqa: ANN001, ANN201
                return v

        inv = _LoopBoundInvoker()
        handle = WorkspaceObject.from_result(
            {
                "id": "res-1",
                "title": "r",
                "structure": "structured",
                "mime_type": "application/parquet",
                "table_name": "r",
                "location": "s3://b/r.parquet",
                "size": 2,
                "columns": [],
            },
            inv,  # type: ignore[arg-type]
        )
        df = pd.DataFrame([{"n": 1}, {"n": 2}])
        df.attrs["dataset"] = handle

        # None of these may raise (all deep-copy attrs under the hood).
        assert "n" in df.to_string()
        assert [int(r["n"]) for _, r in df.iterrows()] == [1, 2]
        sliced = df[["n"]]
        assert df["n"].sum() == 3
        # The handle survives on the derived frame and still shares the one invoker.
        assert sliced.attrs["dataset"]._invoker is inv
