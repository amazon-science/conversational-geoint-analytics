"""Tests for WorkspaceNamespace — find/datasets/schema and save(df) (#684).

``save`` is the persist affordance that kills the /mnt/ training-data thrash:
it serializes an in-memory DataFrame to parquet and routes it through the
analytics SaveDataset tool, which writes S3 Iceberg and returns a handle with a
real s3:// location. These tests pin the serialization + tool wiring at the SDK
boundary (the round-trip through storage is covered on the roots side).
"""

from __future__ import annotations

import base64
import inspect
import io
from unittest.mock import MagicMock

import pandas as pd
import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolInvoker
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace import WorkspaceNamespace
from fangorn.heartwood.enums import SCHEMA_TABLE_NAME_LABEL


@pytest.fixture()
def invoker():
    mock = MagicMock()
    mock.invoke = MagicMock(
        return_value={
            "id": "cedar-abc123",
            "title": "Synthetic weather events",
            "location": "s3://bucket/ws-1/roots-platform-analytics/cedar-abc123/",
            "table_name": "synthetic_weather_events",
        }
    )
    return mock


@pytest.fixture()
def workspace(invoker):
    return WorkspaceNamespace(invoker)


_TABLE_NAME = "AISVesselPositionsPilbaraCoast"

# Mirrors xylem's presenter output, but builds the table-name line FROM the shared
# heartwood constant instead of hand-copying the label. The two services may not
# import each other (enforced import-linter contract), so this fixture would
# otherwise duplicate a format it can't see change — exactly the drift that makes
# ``table_name`` silently None. xylem pins the renderer side against the same
# constant in test_presenter.py::test_table_name_line_renders_from_the_shared_label.
_RENDERED_SCHEMA = f"""Dataset: AIS Vessel Positions - Pilbara Coast
            Dataset ID: ais-pilbara-replay
            {SCHEMA_TABLE_NAME_LABEL} {_TABLE_NAME}
            Status: collecting
            Records: unknown

            Schema:
                        column_name               column_type
0             timestamp  TIMESTAMP WITH TIME ZONE
1                  mmsi                   VARCHAR

For roots-platform-analytics_RunSQLQuery, use table_name "{_TABLE_NAME}" in your SQL FROM clause."""


class TestWorkspaceSchema:
    """``schema()`` must return a REF, not just prose.

    The agent's reflex is ``s = workspace.schema(id)`` then
    ``analytics.sql([s], ...)``. That raised "Dataset dict is missing required
    'id' key", and the fallback of deriving a table name from the id is a
    guaranteed DuckDB catalog error. Both are pinned here.
    """

    def test_schema_result_carries_id_and_table_name(self, invoker, workspace):
        invoker.invoke = MagicMock(return_value={"items": [_RENDERED_SCHEMA]})

        result = workspace.schema("ais-pilbara-replay")

        assert result["id"] == "ais-pilbara-replay"
        assert result["table_name"] == "AISVesselPositionsPilbaraCoast"
        assert "column_name" in result["text"]

    def test_schema_result_is_accepted_by_coerce_ref(self, invoker, workspace):
        """The end-to-end contract: schema() output feeds a query directly."""
        invoker.invoke = MagicMock(return_value={"items": [_RENDERED_SCHEMA]})
        result = workspace.schema("ais-pilbara-replay")

        # Real coercion, not the mock — this is the call that used to raise.
        coerced = SDKToolInvoker.coerce_ref(MagicMock(), result)

        assert coerced["id"] == "ais-pilbara-replay"

    def test_schema_handles_text_payload(self, invoker, workspace):
        """A ``{"text": ...}`` payload flattens the same way as ``items``."""
        invoker.invoke = MagicMock(return_value={"text": _RENDERED_SCHEMA})

        result = workspace.schema("ais-pilbara-replay")

        assert result["table_name"] == "AISVesselPositionsPilbaraCoast"

    def test_schema_table_name_is_none_when_absent(self, invoker, workspace):
        """An error/metadata-only payload yields no table name, but still a ref."""
        invoker.invoke = MagicMock(
            return_value={"text": "Error: Failed to retrieve dataset 'ds-1'"}
        )

        result = workspace.schema("ds-1")

        assert result["id"] == "ds-1"
        assert result["table_name"] is None


class TestWorkspaceSave:
    def test_save_invokes_save_dataset_tool(self, invoker, workspace):
        df = pd.DataFrame({"wind": [10, 20], "severity": ["minor", "severe"]})
        workspace.save(df, name="Synthetic weather events")

        invoker.invoke.assert_called_once()
        tool_name, arguments = invoker.invoke.call_args[0]
        assert tool_name == "roots-platform-analytics_SaveDataset"
        assert arguments["result_name"] == "Synthetic weather events"
        assert isinstance(arguments["data"], str)

    def test_save_payload_is_dtype_faithful_parquet(self, invoker, workspace):
        """The wire payload must round-trip the frame exactly — same rows, same
        dtypes. Parquet (not JSON records) is what makes a synthesized training
        frame trainable without silent int→float / string coercions."""
        df = pd.DataFrame({
            "wind": [10, 20, 30],
            "precip": [1.5, 2.5, 3.5],
            "label": ["a", "b", "c"],
            "flag": [True, False, True],
        })
        workspace.save(df, name="ds")

        encoded = invoker.invoke.call_args[0][1]["data"]
        raw = base64.b64decode(encoded, validate=True)
        restored = pd.read_parquet(io.BytesIO(raw))
        pd.testing.assert_frame_equal(restored, df)

    def test_save_drops_default_range_index(self, invoker, workspace):
        """A default RangeIndex (0,1,2,… row counter) is noise — it must NOT
        become a column that pollutes the saved schema and the model's features.
        """
        df = pd.DataFrame({"x": [1, 2]})  # implicit RangeIndex
        workspace.save(df, name="ds")

        raw = base64.b64decode(invoker.invoke.call_args[0][1]["data"], validate=True)
        restored = pd.read_parquet(io.BytesIO(raw))
        assert list(restored.columns) == ["x"]

    def test_save_preserves_meaningful_index(self, invoker, workspace):
        """F7: a MEANINGFUL index — a named index, or the category key of a
        value_counts/groupby result — carries data the agent built and must
        survive the save as a column, not be silently dropped by index=False."""
        # A value_counts()-shaped frame: the categories live in a named index.
        counts = pd.Series(
            [3, 1], index=pd.Index(["storm", "calm"], name="weather")
        ).to_frame("n")
        workspace.save(counts, name="counts")

        raw = base64.b64decode(invoker.invoke.call_args[0][1]["data"], validate=True)
        restored = pd.read_parquet(io.BytesIO(raw))
        assert "weather" in restored.columns
        assert set(restored["weather"]) == {"storm", "calm"}
        assert list(restored["n"]) == [3, 1]

    def test_save_preserves_multiindex(self, invoker, workspace):
        """A MultiIndex (e.g. a groupby on two keys) is entirely data — every
        level must be reset into columns."""
        idx = pd.MultiIndex.from_tuples([("a", 1), ("b", 2)], names=["grp", "sub"])
        df = pd.DataFrame({"val": [10, 20]}, index=idx)
        workspace.save(df, name="grouped")

        raw = base64.b64decode(invoker.invoke.call_args[0][1]["data"], validate=True)
        restored = pd.read_parquet(io.BytesIO(raw))
        assert {"grp", "sub", "val"} <= set(restored.columns)

    def test_save_returns_invoker_result_handle(self, invoker, workspace):
        """save() hands back whatever the invoker returns — the persisted
        dataset handle (id + s3:// location) the agent passes to ml.train()."""
        result = workspace.save(pd.DataFrame({"x": [1]}), name="ds")
        assert result["id"] == "cedar-abc123"
        assert result["location"].startswith("s3://")

    def test_save_signature_is_df_name_and_optional_coordinates(self):
        sig = inspect.signature(WorkspaceNamespace.save)
        params = list(sig.parameters)
        assert params == [
            "self",
            "df",
            "name",
            "latitude_column",
            "longitude_column",
            "crs",
        ]
        # The coordinate declaration is keyword-only and optional, so every
        # existing save(df, name) call is unchanged.
        for declared in ("latitude_column", "longitude_column", "crs"):
            assert sig.parameters[declared].kind is inspect.Parameter.KEYWORD_ONLY
            assert sig.parameters[declared].default is None

    def test_undeclared_save_sends_only_data_and_name(self, invoker, workspace):
        """The payload of a plain save is exactly what it always was."""
        workspace.save(pd.DataFrame({"lat": [1.0], "lon": [2.0]}), name="ds")

        arguments = invoker.invoke.call_args[0][1]
        assert set(arguments) == {"data", "result_name"}

    def test_declared_coordinates_are_forwarded(self, invoker, workspace):
        """The declaration rides to SaveDataset, which validates it."""
        df = pd.DataFrame({"y": [-20.0], "x": [115.0]})
        workspace.save(
            df, name="ds", latitude_column="y", longitude_column="x", crs="EPSG:4326"
        )

        arguments = invoker.invoke.call_args[0][1]
        assert arguments["latitude_column"] == "y"
        assert arguments["longitude_column"] == "x"
        assert arguments["crs"] == "EPSG:4326"

    def test_geodataframe_payload_keeps_its_geometry(self, invoker, workspace):
        """A GeoDataFrame is sent as GeoParquet, so the server can keep
        its geometry and CRS instead of flattening it."""
        import geopandas as gpd

        gdf = gpd.GeoDataFrame(
            {"name": ["a"]}, geometry=gpd.points_from_xy([10.0], [50.0]), crs=4326
        )
        workspace.save(gdf, name="ds")

        raw = base64.b64decode(invoker.invoke.call_args[0][1]["data"], validate=True)
        restored = gpd.read_parquet(io.BytesIO(raw))
        assert restored.geometry.iloc[0].x == 10.0
        assert restored.crs.to_epsg() == 4326

    def test_oversize_frame_fails_fast_before_transport(self, invoker, workspace):
        """A frame too big to transport must raise in the notebook BEFORE the
        base64 + round-trip — the agent gets an immediate, actionable error and
        the invoker is never called with a giant payload."""
        from fangorn.entmoot.infrastructure.sandbox.sdk import workspace as ws_mod

        # Shrink the cap so the test doesn't have to build 64 MiB of parquet.
        original = ws_mod._MAX_SAVE_PARQUET_BYTES
        ws_mod._MAX_SAVE_PARQUET_BYTES = 1024
        try:
            big = pd.DataFrame({
                "x": range(5000),
                "y": [f"row-{i}" for i in range(5000)],
            })
            with pytest.raises(ValueError, match="over the"):
                workspace.save(big, name="too big")
            invoker.invoke.assert_not_called()
        finally:
            ws_mod._MAX_SAVE_PARQUET_BYTES = original

    def test_save_sql_result_frame_with_handle_on_attrs(self, invoker, workspace):
        """Saving a ``sql()`` result frame must work — the natural
        ``workspace.save(analytics.sql(...))`` chain.

        Regression: a sql() result carries its persisted-dataset handle (a
        WorkspaceObject) on ``df.attrs['dataset']``. pandas writes ``.attrs`` into
        parquet metadata as JSON, so ``to_parquet`` raised "Object of type
        WorkspaceObject is not JSON serializable" and broke save. The attrs are
        SDK metadata (never dataset content), so save drops them before
        serializing — and must NOT mutate the caller's original frame.
        """
        import threading

        from fangorn.entmoot.infrastructure.sandbox.sdk.workspace_object import (
            WorkspaceObject,
        )

        class _LoopBoundInvoker:  # holds an unpicklable RLock, like the real one
            def __init__(self) -> None:
                self._lock = threading.RLock()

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
            _LoopBoundInvoker(),  # type: ignore[arg-type]
        )
        df = pd.DataFrame({"day": ["d1", "d2"], "n": [10, 20]})
        df.attrs["dataset"] = handle  # what analytics.sql() returns

        result = workspace.save(df, name="from sql")  # must not raise
        assert result["id"] == "cedar-abc123"
        # The wire payload round-trips the DATA (attrs stripped, not persisted).
        encoded = invoker.invoke.call_args[0][1]["data"]
        restored = pd.read_parquet(io.BytesIO(base64.b64decode(encoded)))
        pd.testing.assert_frame_equal(restored, df)
        # The caller's original frame keeps its handle — save didn't mutate it.
        assert df.attrs.get("dataset") is handle


class TestFindSurfacesFailures:
    """``find`` returns [] only for a real miss, never for a failed search."""

    def test_failed_search_raises_instead_of_returning_empty(self):
        from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import SDKToolError

        mock = MagicMock()
        mock.invoke = MagicMock(
            side_effect=SDKToolError(
                "SDK tool error (xylem-workspace_SearchDatasets) "
                "[SERVICE_UNAVAILABLE, retryable]: db down",
                error_code="SERVICE_UNAVAILABLE",
            )
        )

        with pytest.raises(SDKToolError, match="retryable"):
            WorkspaceNamespace(mock).find("ais")

    def test_genuine_miss_is_an_empty_list(self):
        mock = MagicMock()
        mock.invoke = MagicMock(return_value={"datasets": [], "total": 0})

        assert WorkspaceNamespace(mock).find("nope") == []
