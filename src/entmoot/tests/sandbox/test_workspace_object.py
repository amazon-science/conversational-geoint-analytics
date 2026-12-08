"""Tests for the chainable WorkspaceObject SDK handle and invoker wrapping."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import WorkspaceObject


def _dataset_dict(**overrides: Any) -> dict[str, Any]:
    """A full WorkspaceRef-shaped result dict (what the gateway returns)."""
    base: dict[str, Any] = {
        "id": "ds-123",
        "title": "Storm Reports",
        # Gateway serialises the DataStructure enum to its lowercase value.
        "structure": "structured",
        "mime_type": "application/parquet",
        "table_name": "storm_reports",
        "location": "s3://bucket/ds-123.parquet",
        "size": 4200,
        "dimensions": {
            "tabular": {
                "columns": [
                    {"name": "lat", "type": "double"},
                    {"name": "lon", "type": "double"},
                ],
                "identity_column": "lat",
            },
            "spatial": {"kind": "point"},
        },
    }
    base.update(overrides)
    return base


class TestWorkspaceIdBackfill:
    """A handle must carry workspace_id so it round-trips to a tool whose arg is
    a full WorkspaceObject (else: "workspace_id Field required"). The projection
    tools return omits it; from_result backfills it from the session invoker."""

    def test_backfills_workspace_id_from_invoker(self):
        inv = MagicMock(spec=SDKToolInvoker)
        inv.workspace_id = "ws-abc123"
        # result dict (gateway projection) has NO workspace_id
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj.workspace_id == "ws-abc123"
        # and it survives the coerce_ref round-trip a tool call uses
        assert inv.coerce_ref  # sanity
        dumped = obj.model_dump(exclude_none=True)
        assert dumped["workspace_id"] == "ws-abc123"

    def test_result_workspace_id_wins_over_invoker(self):
        inv = MagicMock(spec=SDKToolInvoker)
        inv.workspace_id = "ws-session"
        obj = WorkspaceObject.from_result(
            _dataset_dict(workspace_id="ws-explicit"), inv
        )
        assert obj.workspace_id == "ws-explicit"

    def test_no_invoker_workspace_id_leaves_it_unset(self):
        inv = MagicMock(spec=SDKToolInvoker)
        inv.workspace_id = None
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert getattr(obj, "workspace_id", None) is None


class TestWorkspaceObjectModel:
    def test_validates_from_full_dataset_dict(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj.id == "ds-123"
        assert obj.title == "Storm Reports"
        assert obj.table_name == "storm_reports"
        assert obj.column_names == ["lat", "lon"]
        assert obj.is_spatial is True
        assert obj.is_temporal is False

    def test_location_is_familiar_string(self):
        """location stays a real, familiar string — no missing field/accessor."""
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj.location == "s3://bucket/ds-123.parquet"
        assert str(obj.location) == "s3://bucket/ds-123.parquet"
        assert obj.location.startswith("s3://")
        assert obj.location.split("/")[-1] == "ds-123.parquet"

    def test_read_parquet_on_location_raises_before_io(self):
        """The reflexive pd.read_parquet(ds.location) fails instructively.

        pandas/pyarrow call __fspath__ before any I/O, so this trips before a
        byte is read — a clear, catchable error naming obj.sql(), not a fatal
        OOM. This is the specific fatal path we protect (reading the dataset).
        """
        pd = pytest.importorskip("pandas")
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        with pytest.raises(ValueError, match="obj.sql"):
            pd.read_parquet(obj.location)

    def test_fspath_dunder_trips_guard(self):
        """The path-protocol hook raises — the interception point for readers."""
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        with pytest.raises(ValueError, match="server-side"):
            obj.location.__fspath__()

    def test_subscript_and_get_access_fields(self):
        """Dict-habit access self-heals to the typed field."""
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj["id"] == "ds-123"
        assert obj.get("title") == "Storm Reports"
        assert obj.get("missing", "default") == "default"
        assert "id" in obj
        with pytest.raises(KeyError):
            _ = obj["nonexistent"]

    def test_head_is_sugar_for_select_star_limit(self):
        """head()/preview() are convenience for SELECT * LIMIT n — a peek is just
        a query, so it flows through the SAME one-call sql() path (RunSQLQuery
        with rows inline) and returns a real DataFrame. There is ONE way data
        enters the notebook: a query result. No PreviewDataset read-back."""
        pd = pytest.importorskip("pandas")
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), wrap_objects=True)
        handle = _dataset_dict(id="peek", title="t", size=1, table_name="storms")
        handle["data"] = [{"a": 1}]
        calls: list = []

        def _invoke(name: str, args: dict, **kw: Any) -> Any:
            calls.append((name, args))
            if name == "roots-platform-analytics_RunSQLQuery":
                return inv._maybe_wrap(handle)
            raise AssertionError(f"unexpected 2nd call: {name}")

        inv.invoke = _invoke  # type: ignore[method-assign]
        obj = WorkspaceObject.from_result(_dataset_dict(table_name="storms"), inv)

        df = obj.head(5)
        assert isinstance(df, pd.DataFrame)
        assert len(calls) == 1  # ONE call — the peek is a query, rows inline
        name, args = calls[0]
        assert name == "roots-platform-analytics_RunSQLQuery"
        assert args["sql_query"] == "SELECT * FROM storms LIMIT 5"

    @pytest.mark.parametrize(
        ("table_name", "title", "expected_from"),
        [
            # The injection shape the nosec B608 on head() is asserting is safe:
            # everything outside [a-z0-9] collapses to "_", so the statement
            # terminator and the second command cannot survive into the SQL.
            ("foo; DROP TABLE x", "t", "foo_drop_table_x"),
            ("data; --", "t", "data"),
            ('a" OR "1"="1', "t", "a_or_1_1"),
            # Ordinary-but-unsafe identifiers: spaces, case, punctuation.
            ("My Table!", "t", "my_table"),
            ("Storm-Reports 2024", "t", "storm_reports_2024"),
            # An EMPTY table_name is falsy, so it falls back to the title.
            ("", "Quake Feed", "quake_feed"),
            # All-punctuation is truthy, so it is taken and sanitized — which
            # leaves nothing, so the final ``or "data"`` catches it. Either way
            # never an empty identifier, which would be a SQL syntax error.
            ("!!!", "t", "data"),
            ("", "", "data"),
        ],
    )
    def test_head_sanitizes_the_table_identifier(
        self, table_name, title, expected_from
    ):
        """The SQL identifier is always reduced to [a-z0-9_] before interpolation.

        ``head()`` builds ``SELECT * FROM {table} LIMIT {int(limit)}`` under a
        ``# nosec B608``, so the sanitizer IS the security control — this pins it
        against a future regression that weakened or dropped it. Asserts on the
        emitted ``sql_query``, and covers the rewrite branch plus the
        title/``"data"`` fallbacks that a clean name like "storms" never reaches.
        """
        pytest.importorskip("pandas")
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), wrap_objects=True)
        handle = _dataset_dict(id="peek", title=title, size=1, table_name=table_name)
        handle["data"] = [{"a": 1}]
        calls: list = []

        def _invoke(name: str, args: dict, **kw: Any) -> Any:
            calls.append((name, args))
            return inv._maybe_wrap(handle)

        inv.invoke = _invoke  # type: ignore[method-assign]
        obj = WorkspaceObject.from_result(
            _dataset_dict(title=title, table_name=table_name), inv
        )

        obj.head(10)
        emitted = calls[0][1]["sql_query"]
        assert emitted == f"SELECT * FROM {expected_from} LIMIT 10"
        # No SQL metacharacter survives into the statement.
        for bad in (";", "--", '"', "'", "!"):
            assert bad not in emitted

    def test_head_limit_is_int_coerced(self):
        """``limit`` is ``int()``-coerced, so a string can't smuggle SQL either."""
        pytest.importorskip("pandas")
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), wrap_objects=True)
        handle = _dataset_dict(id="peek", size=1, table_name="storms")
        handle["data"] = [{"a": 1}]
        calls: list = []

        def _invoke(name: str, args: dict, **kw: Any) -> Any:
            calls.append((name, args))
            return inv._maybe_wrap(handle)

        inv.invoke = _invoke  # type: ignore[method-assign]
        obj = WorkspaceObject.from_result(_dataset_dict(table_name="storms"), inv)

        obj.head("7")  # a str the agent might pass
        assert calls[0][1]["sql_query"] == "SELECT * FROM storms LIMIT 7"

        with pytest.raises(ValueError):
            obj.head("5; DROP TABLE x")

    def test_preview_returns_dataframe_via_sql(self):
        """preview() hands back a real DataFrame (the agent's df reflex works
        first try) — routed through the same one-call sql() path as head()."""
        pd = pytest.importorskip("pandas")
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), wrap_objects=True)
        handle = _dataset_dict(id="p", title="t", size=2, table_name="quakes")
        handle["data"] = [
            {"eventTime": "t1", "mag": 4.2, "place": "A"},
            {"eventTime": "t2", "mag": 5.1, "place": "B"},
        ]
        inv.invoke = lambda name, args, **kw: inv._maybe_wrap(handle)  # type: ignore[method-assign]
        obj = WorkspaceObject.from_result(_dataset_dict(table_name="quakes"), inv)
        df = obj.preview(2)
        assert isinstance(df, pd.DataFrame)
        # The agent's reflexes work: column access + selection.
        assert list(df.columns) == ["eventTime", "mag", "place"]
        assert df[["eventTime", "mag"]].iloc[1]["mag"] == 5.1

    def test_row_count_is_size_not_a_hardcoded_alias(self):
        """The canonical row count is ``size``; there is no ``.rows`` alias.

        Rather than hand-add a property for every field name the model
        hallucinates (``.rows``/``.row_count``/… — the #585 reflex), the handle
        exposes the one real field and lets a wrong guess self-heal via the
        general ``__getattr__`` hint below. This keeps the class surface flat
        (Michael's bloat concern on !403) instead of growing an alias per miss.
        """
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj.size == 4200
        for guessed in ("rows", "row_count"):
            assert not hasattr(obj, guessed)

    def test_unknown_field_guess_self_heals_to_real_field(self):
        """A wrong field guess raises a guiding error, not a bare AttributeError.

        This is the general replacement for per-field aliases: any miss names
        the real fields and, when close, the field it likely meant — so the
        agent recovers in one turn. ``.rows``/``.row_count`` point at ``size``;
        a near-miss on a real field is suggested directly."""
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        for row_guess in ("rows", "row_count", "n_rows"):
            with pytest.raises(AttributeError, match="Did you mean: size"):
                getattr(obj, row_guess)
        with pytest.raises(AttributeError, match="Did you mean: columns"):
            _ = obj.columns_list
        # Even with no close match, the real fields are listed to steer the fix.
        with pytest.raises(AttributeError, match="Available fields:.*table_name"):
            _ = obj.completely_unrelated_xyz

    def test_getattr_does_not_break_private_or_extra_access(self):
        """The forgiving ``__getattr__`` must not shadow real resolution paths.

        Chaining depends on the private ``_invoker`` (a PrivateAttr resolved
        through ``__getattr__``); ``location`` is an ``extra`` field. Both must
        still resolve, and dunder misses must stay bare (no hint) so copy/pickle
        /IPython protocol probes aren't corrupted."""
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj._invoker is inv  # private attr still reachable → chaining works
        assert str(obj.location) == "s3://bucket/ds-123.parquet"  # extra field
        with pytest.raises(AttributeError) as exc:
            _ = obj.__nonexistent_dunder__
        assert "Available fields" not in str(exc.value)

    def test_repr_shows_schema(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        r = repr(obj)
        assert "ds-123" in r
        assert "Storm Reports" in r
        # Label is the real accessor (``size``) with the unit beside it; a
        # ``rows=`` label makes the agent call ``.rows``, which doesn't exist.
        assert "size=4200 (rows)" in r
        assert "rows=" not in r
        assert "lat" in r and "lon" in r

    def test_capped_handle_exposes_and_prints_the_cap(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(
            _dataset_dict(truncated=True, row_cap=2000), inv
        )
        assert obj.truncated is True
        assert obj.row_cap == 2000
        lines = repr(obj).splitlines()
        assert "per-query cap of 2000 rows" in lines[1]
        assert "TRUNCATED" in lines[1]
        assert str(obj) == repr(obj)

    def test_capped_handle_labels_its_size_as_a_slice(self):
        """The handle line itself says the row count is a slice, not the source."""
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(
            _dataset_dict(truncated=True, row_cap=4200), inv
        )
        assert (
            "size=4200 (rows, CAPPED slice: the source likely has more)"
            in repr(obj).splitlines()[0]
        )

    def test_a_capped_artifact_round_trips_to_the_handle(self):
        """Writer to reader: a capped ref, serialized as the gateway does."""
        from fangorn.heartwood.enums import DataStructure
        from fangorn.heartwood.models import WorkspaceRef

        ref = WorkspaceRef(
            id="ds-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_name="t",
            truncated=True,
            row_cap=2000,
        )
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(ref.model_dump(mode="json"), inv)
        assert obj.truncated is True
        assert obj.row_cap == 2000

    def test_uncapped_handle_is_unchanged(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj.truncated is False
        assert obj.row_cap is None
        assert "\n" not in repr(obj)

    def test_print_is_compact_not_pydantic_dump(self):
        """print()/str() must give the compact handle, not Pydantic's field dump.

        A big-schema dataset's str() must be small (names only, no type dicts)
        and identical to repr() — otherwise every print re-floods context.
        """
        inv = MagicMock(spec=SDKToolInvoker)
        big = _dataset_dict(
            dimensions={
                "tabular": {
                    "columns": [
                        {"name": f"col_{i}", "type": "int64"} for i in range(60)
                    ],
                    "identity_column": "col_0",
                },
            }
        )
        obj = WorkspaceObject.from_result(big, inv)
        s = str(obj)
        assert s == repr(obj)
        # names present, but NOT the verbose {'name':..,'type':..} dict form
        assert "col_0" in s
        assert "'type'" not in s and "int64" not in s
        # trimmed with a count when very wide
        assert "cols(60)=" in s and "more)" in s
        # compact overall — nowhere near the ~2KB full-field dump
        assert len(s) < 700

    def test_stale_top_level_columns_dict_reads_as_unknown_schema(self):
        """A handle rehydrated from a pre-TabularInfo session dict (top-level
        ``columns``) exposes no schema — the accessor reads dimensions.tabular
        only. Documented behavior: stale pre-GA sessions degrade, not error.
        """
        inv = MagicMock(spec=SDKToolInvoker)
        legacy = _dataset_dict(dimensions=None)
        legacy["columns"] = [{"name": "lat", "type": "double"}]
        obj = WorkspaceObject.from_result(legacy, inv)
        assert obj.columns is None
        assert obj.column_names == []

    def test_identity_column_accessor(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert obj.identity_column == "lat"

    def test_looks_like_object_heuristic(self):
        assert WorkspaceObject.looks_like_object(_dataset_dict()) is True
        assert WorkspaceObject.looks_like_object({"id": "x", "table_name": "t"}) is True
        # Read-only results: no locator → not an object.
        assert WorkspaceObject.looks_like_object({"rows": [1, 2, 3]}) is False
        assert WorkspaceObject.looks_like_object({"id": "x"}) is False
        assert WorkspaceObject.looks_like_object("just text") is False

    def test_unbound_handle_raises_on_chain(self):
        obj = WorkspaceObject(
            id="x", structure="structured", mime_type="m", table_name="t"
        )
        with pytest.raises(RuntimeError, match="not bound"):
            obj.summarize()


class TestChaining:
    """Chaining methods delegate to the SDK namespaces via a stubbed invoker.

    Using a real ``invoke`` stub (not a MagicMock spec) exercises the actual
    delegation path: handle method → namespace → invoker.invoke, and the
    invoker's own ``_maybe_wrap`` turns dataset-shaped results back into a
    handle. ``coerce_ref`` is the real implementation.
    """

    def _stub_invoker(self, invoke_return: Any) -> SDKToolInvoker:
        """An invoker whose gateway is stubbed at the ``invoke`` boundary.

        We stub ``invoke`` to return the raw tool dict, then route it through
        the real ``_maybe_wrap`` so the test exercises the actual wrap decision
        rather than trusting the stub. ``coerce_ref`` stays real.
        """
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), wrap_objects=True)
        raw = MagicMock(return_value=invoke_return)

        def _invoke(qualified_name: str, arguments: dict, **kwargs: Any) -> Any:
            return inv._maybe_wrap(raw(qualified_name, arguments, **kwargs))

        inv.invoke = _invoke  # type: ignore[method-assign]
        inv._raw = raw  # type: ignore[attr-defined]  # for call assertions
        return inv

    def test_summarize_delegates_to_invoker(self):
        inv = self._stub_invoker({"stats": {}})
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        obj.summarize()
        assert inv._raw.call_args.args[0] == "roots-platform-analytics_SummarizeDataset"
        # coerce_ref turns the handle into its id-bearing dict.
        assert inv._raw.call_args.args[1]["dataset"]["id"] == "ds-123"

    def test_sql_returns_result_dataframe_with_handle_on_attrs(self):
        """obj.sql() returns the result ROWS as a DataFrame (compute on it), with
        the persisted result handle on df.attrs['dataset'] for chaining/training.

        sql() makes ONE gateway call: RunSQLQuery returns the persisted handle
        with the result rows attached inline (``data``). The SDK frames those
        rows directly — no PreviewDataset read-back — and strips ``data`` off the
        handle before it rides on df.attrs so chaining never re-sends the rows.
        """
        import pandas as pd

        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock(), wrap_objects=True)
        # The gateway carries the result rows on the response under ``data``.
        result_handle = _dataset_dict(id="ds-out", title="Filtered", size=2)
        result_handle["data"] = [{"lat": 41.0}, {"lat": 42.0}]

        calls: list = []

        def _invoke(name: str, args: dict, **kw: Any) -> Any:
            calls.append((name, args))
            if name == "roots-platform-analytics_RunSQLQuery":
                return inv._maybe_wrap(result_handle)  # wrapped WorkspaceObject
            raise AssertionError(f"sql() made an unexpected 2nd call: {name}")

        inv.invoke = _invoke  # type: ignore[method-assign]
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)

        df = obj.sql("SELECT * FROM storm_reports WHERE lat > 40", title="Filtered")

        assert isinstance(df, pd.DataFrame)
        assert list(df["lat"]) == [41.0, 42.0]  # the actual result rows
        assert len(calls) == 1  # ONE call — rows came inline, no read-back
        # The persisted result handle rides along for chaining/training…
        assert isinstance(df.attrs["dataset"], WorkspaceObject)
        assert df.attrs["dataset"].id == "ds-out"
        # …stripped of the bulky inline rows so a chain doesn't re-send them.
        extra = getattr(df.attrs["dataset"], "__pydantic_extra__", {}) or {}
        assert "data" not in extra
        # RunSQLQuery got the right query/title.
        run = next(c for c in calls if c[0] == "roots-platform-analytics_RunSQLQuery")
        assert run[1]["sql_query"].startswith("SELECT")
        assert run[1]["result_name"] == "Filtered"

    def test_buffer_returns_result_handle(self):
        inv = self._stub_invoker(_dataset_dict(id="ds-buf"))
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        out = obj.buffer(500.0, title="Buffered")
        assert isinstance(out, WorkspaceObject)
        call = inv._raw.call_args
        assert call.args[0] == "roots-geospatial-geoprocessing_Buffer"
        assert call.args[1]["distance_meters"] == 500.0
        assert call.args[1]["output_title"] == "Buffered"

    def test_distance_to_coerces_other_handle(self):
        inv = self._stub_invoker({"rows": []})
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        other = WorkspaceObject.from_result(_dataset_dict(id="ds-other"), inv)
        obj.distance_to(other)
        args = inv._raw.call_args.args[1]
        assert args["dataset_a"]["id"] == "ds-123"
        assert args["dataset_b"]["id"] == "ds-other"


class TestInvokerWrapping:
    """The invoker returns handles only when wrap_objects is on."""

    def _invoker(self, wrap: bool) -> SDKToolInvoker:
        return SDKToolInvoker(
            gateway=MagicMock(),
            loop=MagicMock(),
            wrap_objects=wrap,
        )

    def test_wrap_disabled_returns_dict(self):
        inv = self._invoker(wrap=False)
        out = inv._maybe_wrap(_dataset_dict())
        assert isinstance(out, dict)
        assert not isinstance(out, WorkspaceObject)

    def test_wrap_enabled_wraps_dataset(self):
        inv = self._invoker(wrap=True)
        out = inv._maybe_wrap(_dataset_dict())
        assert isinstance(out, WorkspaceObject)
        assert out.id == "ds-123"

    def test_wrap_enabled_passes_through_non_dataset(self):
        inv = self._invoker(wrap=True)
        out = inv._maybe_wrap({"predictions": [0.1, 0.9]})
        assert isinstance(out, dict)
        assert not isinstance(out, WorkspaceObject)


class TestCoerceRefRoundTrip:
    def test_workspace_object_coerces_to_dict_with_id(self):
        """coerce_ref serialises a handle via the BaseModel path — no special-case."""
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock())
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        coerced = inv.coerce_ref(obj)
        assert isinstance(coerced, dict)
        assert coerced["id"] == "ds-123"
        # The private invoker ref must NOT leak into the serialised payload.
        assert "_invoker" not in coerced


class TestNoticesAndStructure:
    def test_notice_extras_print_on_a_second_line(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(
            _dataset_dict(
                note="Returned from memory.", truncated=True, warnings=["w1"]
            ),
            inv,
        )
        first, *rest = repr(obj).splitlines()
        assert first.startswith("<WorkspaceObject")
        joined = "\n".join(rest)
        assert "Returned from memory." in joined
        # truncated is a declared field since #1231; it surfaces as the cap note.
        assert "per-query cap" in joined
        assert "w1" in joined
        assert str(obj) == repr(obj)

    def test_no_notice_means_single_line(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        assert "\n" not in repr(obj)

    def test_blob_is_labelled_bytes_and_hint_says_no_rows(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(
            _dataset_dict(structure="blob", size=900), inv
        )
        assert "size=900 (bytes)" in repr(obj)
        assert "rows=" not in repr(obj)
        assert "bytes=" not in repr(obj)
        with pytest.raises(AttributeError) as exc:
            _ = obj.rows
        assert "byte size" in str(exc.value)
        assert "row count is 'size'" not in str(exc.value)

    def test_structured_hint_keeps_row_count_advice(self):
        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        with pytest.raises(AttributeError) as exc:
            _ = obj.rows
        assert "row count is 'size'" in str(exc.value)

    def test_attach_notice_then_repr_shows_it(self):
        from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import _attach_notice

        inv = MagicMock(spec=SDKToolInvoker)
        obj = WorkspaceObject.from_result(_dataset_dict(), inv)
        _attach_notice(obj, "Identical call replayed.")
        assert "Identical call replayed." in repr(obj).splitlines()[1]
