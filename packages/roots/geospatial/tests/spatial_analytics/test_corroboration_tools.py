"""Tool-body tests for ``spatial_analytics.tools.corroboration``.

``test_corroboration.py`` covers the models and path conventions around the
SpaceTimeCorroboration tool; these tests invoke the handler itself, in-process
against a mocked ``CorrelationService``, storage, and worker context — the
harness pattern documented in ``test_tool_invocation.py``.

What the handler owns, and therefore what is asserted here, is the contract
around the correlation call: the guards it applies before doing any work
(dataset count, ``min_sources`` ceiling, CRS presence and agreement), the
arguments it forwards, how it reports an empty correlation, and how it
classifies failures.

Two harness rules carried over from ``test_tool_invocation.py``:

1. **Pass every parameter explicitly.** Calling an ``@app.tool``-decorated
   function directly does not resolve its ``Field`` defaults, so an omitted
   ``within_meters`` arrives as a ``FieldInfo`` rather than ``1000``.
2. **Patch ``get_worker_context`` where it is used** — in ``tools._helpers``
   — not at its definition in ``fangorn.heartwood.mcp``.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Polygon

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from mcp.shared.exceptions import McpError  # noqa: E402
from mcp.types import ErrorData  # noqa: E402

from fangorn.heartwood.enums import DataStructure  # noqa: E402
from fangorn.heartwood.exceptions import ErrorCode  # noqa: E402
from fangorn.heartwood.mcp import WorkerContextError  # noqa: E402
from fangorn.heartwood.models import (  # noqa: E402
    Dimensions,
    SpatialInfo,
    TabularInfo,
    WorkspaceObject,
)
from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.config import (  # noqa: E402
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.tools.corroboration import (  # noqa: E402
    space_time_corroboration_tool,
)

from ._state import restore_app_state  # noqa: F401

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)


def _dataset(
    name: str, *, crs: str | None = "EPSG:4326", title: str | None = None
) -> WorkspaceObject:
    """A structured workspace object, spatial unless ``crs`` is None.

    ``crs=None`` produces a dataset with no spatial dimension at all, which is
    what ``is_spatial`` keys off — the case the handler must reject.
    """
    return WorkspaceObject(
        id=name,
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=f"s3://bucket/{name}.parquet",
        title=title if title is not None else name.upper(),
        dimensions=Dimensions(spatial=SpatialInfo(crs=crs) if crs else None),
    )


def _coordinate_only_dataset(name: str, *, title: str | None = None) -> WorkspaceObject:
    """A spatial dataset whose coordinates are plain columns, not a geometry.

    The shape a ``SELECT latitude, longitude`` result is stored as: ``is_spatial``
    is true, and there is no geometry for the correlation SQL to bin.
    """
    return WorkspaceObject(
        id=name,
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=f"s3://bucket/{name}.parquet",
        title=title if title is not None else name.upper(),
        dimensions=Dimensions(
            tabular=TabularInfo(
                columns=[
                    {"name": "mmsi", "type": "BIGINT"},
                    {"name": "latitude", "type": "DOUBLE"},
                    {"name": "longitude", "type": "DOUBLE"},
                ],
                identity_column="mmsi",
            ),
            spatial=SpatialInfo(
                latitude_column="latitude", longitude_column="longitude"
            ),
        ),
    )


def _correlation_cells(n: int = 3, *, unique_sources: bool = True) -> gpd.GeoDataFrame:
    """A CorrelationService-shaped result: one row per H3 cell."""
    frame = {
        "h3_cell": [f"87283472{i}ffffff" for i in range(n)],
        "record_count": [10 + i for i in range(n)],
        "first_seen": pd.to_datetime(["2024-01-01"] * n),
        "last_seen": pd.to_datetime(["2024-01-02"] * n),
    }
    if unique_sources:
        frame["unique_sources"] = [2, 3, 2][:n]
    geometry = [
        Polygon([
            (-77.0 + i * 0.01, 38.9),
            (-77.0 + i * 0.01, 38.91),
            (-76.99 + i * 0.01, 38.91),
            (-76.99 + i * 0.01, 38.9),
        ])
        for i in range(n)
    ]
    return gpd.GeoDataFrame(frame, geometry=geometry, crs="EPSG:4326")


def _harness(
    correlate_result: gpd.GeoDataFrame | None = None,
    *,
    correlate_error: Exception | None = None,
) -> tuple[MagicMock, MagicMock, AsyncMock]:
    """Wire ``app.state`` with a mocked storage and correlation service.

    Returns ``(worker_ctx, storage, correlate)``. ``storage`` and ``correlate``
    are the assertion surfaces: the handler reports through
    ``persist_and_respond``/``empty_result`` and delegates the work to
    ``correlate``.
    """
    worker_ctx = MagicMock()
    worker_ctx.workspace_id = "ws-test"
    worker_ctx.tool_call_id = "tc-test"
    worker_ctx.log_context.return_value = {}

    storage = MagicMock()
    storage.persist_and_respond = AsyncMock(return_value=["persisted"])
    storage.empty_result = MagicMock(return_value=["empty"])
    storage.get_output_location = MagicMock(return_value="s3://bucket/out.parquet")
    storage.workspace_prefix = MagicMock(return_value="s3://bucket/")
    app.state.storage = storage
    app.state.config = SpatialAnalyticsWorkerConfig(
        s3_bucket="test-bucket", warden_url="http://warden:8010"
    )

    correlate = AsyncMock(
        side_effect=correlate_error if correlate_error else None,
        return_value=correlate_result,
    )
    correlation_service = MagicMock()
    correlation_service.correlate = correlate
    app.state.correlation_service = correlation_service

    return worker_ctx, storage, correlate


@contextmanager
def _worker_context(worker_ctx: MagicMock, *, missing: bool = False):
    """Patch ``get_worker_context`` at its use site in ``tools._helpers``."""
    kwargs = (
        {"side_effect": WorkerContextError("no workspace in request")}
        if missing
        else {"return_value": worker_ctx}
    )
    with patch(_PATCH_CTX, **kwargs):
        yield


def _payload(exc: McpError) -> dict:
    """Decode the structured JSON body ``raise_tool_error`` encodes."""
    return json.loads(exc.error.message)


def _call(
    datasets: list[WorkspaceObject],
    *,
    within_meters: int = 1000,
    within_seconds: int = 3600,
    min_sources: int = 2,
    output_title: str = "Corroborated Cells",
    correlate_result: gpd.GeoDataFrame | None = None,
    correlate_error: Exception | None = None,
    missing_context: bool = False,
) -> tuple[list, MagicMock, AsyncMock]:
    worker_ctx, storage, correlate = _harness(
        correlate_result, correlate_error=correlate_error
    )
    with _worker_context(worker_ctx, missing=missing_context):
        result = asyncio.run(
            space_time_corroboration_tool(
                ctx=MagicMock(),
                datasets=datasets,
                within_meters=within_meters,
                within_seconds=within_seconds,
                min_sources=min_sources,
                output_title=output_title,
            )
        )
    return result, storage, correlate


class TestInputGuards:
    """Guards that reject a call before any correlation work is attempted."""

    def test_single_dataset_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call([_dataset("a")])
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "At least 2 datasets are required" in payload["message"]

    def test_empty_dataset_list_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call([])
        assert "At least 2 datasets are required" in _payload(exc.value)["message"]

    def test_rejected_input_never_reaches_the_correlation_service(self):
        """The guards must short-circuit, not merely annotate a later failure."""
        worker_ctx, _, correlate = _harness(_correlation_cells())
        with _worker_context(worker_ctx), pytest.raises(McpError):
            asyncio.run(
                space_time_corroboration_tool(
                    ctx=MagicMock(),
                    datasets=[_dataset("a")],
                    within_meters=1000,
                    within_seconds=3600,
                    min_sources=2,
                    output_title="Corroborated Cells",
                )
            )
        assert correlate.await_count == 0

    def test_min_sources_above_the_dataset_count_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _dataset("b")], min_sources=3)
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "min_sources (3)" in payload["message"]
        assert "number of datasets (2)" in payload["message"]

    @pytest.mark.parametrize("min_sources", [1, 0, -1])
    def test_min_sources_below_two_raises_a_query_error(self, min_sources: int):
        """A user-input error, not the service's ValueError as INVOCATION_ERROR."""
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _dataset("b")], min_sources=min_sources)
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert f"min_sources ({min_sources}) must be at least 2" in payload["message"]

    def test_min_sources_floor_is_advertised_in_the_tool_schema(self):
        from fangorn.roots.geospatial.spatial_analytics.app import app

        tool = app._tool_manager.get_tool("SpaceTimeCorroboration")
        assert tool.parameters["properties"]["min_sources"]["minimum"] == 2

    def test_min_sources_equal_to_the_dataset_count_is_accepted(self):
        """Requiring every dataset to contribute is a legitimate request."""
        _, _, correlate = _call(
            [_dataset("a"), _dataset("b")],
            min_sources=2,
            correlate_result=_correlation_cells(),
        )
        assert correlate.await_args.kwargs["min_sources"] == 2

    def test_dataset_without_spatial_metadata_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _dataset("b", crs=None, title="Sensor B")])
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "Sensor B" in payload["message"], "the error must name the dataset"
        assert "no CRS metadata" in payload["message"]

    def test_dataset_with_only_coordinate_columns_raises_a_query_error(self):
        """Coordinate columns pass ``is_spatial`` but the SQL reads geometry.

        Left to run, this dies inside DuckDB on ``CAST("geometry" AS GEOMETRY)``
        and reaches the agent as a binder error it cannot act on.
        """
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _coordinate_only_dataset("b", title="AIS B")])
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "AIS B" in payload["message"], "the error must name the dataset"
        assert "'latitude'/'longitude'" in payload["message"], (
            "the error must say what the dataset carries instead of geometry"
        )
        assert "ST_Point" in payload["message"], "the error must be actionable"

    def test_a_coordinate_only_dataset_never_reaches_the_correlation_service(self):
        worker_ctx, _, correlate = _harness(_correlation_cells())
        with _worker_context(worker_ctx), pytest.raises(McpError):
            asyncio.run(
                space_time_corroboration_tool(
                    ctx=MagicMock(),
                    datasets=[_dataset("a"), _coordinate_only_dataset("b")],
                    within_meters=1000,
                    within_seconds=3600,
                    min_sources=2,
                    output_title="Corroborated Cells",
                )
            )
        assert correlate.await_count == 0

    def test_a_columns_but_no_geometry_dataset_says_so(self):
        """The third refusal: a schema is known and none of it locates a row.

        Distinct from the coordinate-only case above — there is nothing to build
        a point FROM either, so the message must not claim columns it lacks.
        """
        no_geometry = _dataset("b")
        no_geometry.dimensions.tabular = TabularInfo(
            columns=[
                {"name": "vessel_name", "type": "VARCHAR"},
                {"name": "gap_count", "type": "BIGINT"},
            ],
            identity_column="vessel_name",
        )
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), no_geometry])
        payload = _payload(exc.value)
        assert "carries no geometry column" in payload["message"], payload
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value, payload

    def test_an_undeclared_geometry_column_is_still_accepted(self):
        """An intermediate result carries geometry nothing declared.

        The gate must key off the geometry the data has, not only what the
        metadata says, or an agent's ``ST_Centroid`` output is turned away.
        """
        undeclared = _dataset("b")
        undeclared.dimensions.tabular = TabularInfo(
            columns=[
                {"name": "mmsi", "type": "BIGINT"},
                {"name": "geometry", "type": "GEOMETRY"},
            ],
            identity_column="mmsi",
        )
        _, _, correlate = _call(
            [_dataset("a"), undeclared], correlate_result=_correlation_cells()
        )
        assert correlate.await_count == 1

    def test_untitled_dataset_without_spatial_metadata_is_named_by_id(self):
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _dataset("b", crs=None, title="")])
        assert "'b'" in _payload(exc.value)["message"]

    def test_mismatched_crs_raises_a_query_error_naming_both_systems(self):
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _dataset("b", crs="EPSG:3857")])
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "EPSG:3857" in payload["message"]
        assert "expected EPSG:4326" in payload["message"]

    def test_matching_non_default_crs_across_datasets_is_accepted(self):
        """Agreement is what matters, not being WGS84."""
        _, storage, _ = _call(
            [_dataset("a", crs="EPSG:3857"), _dataset("b", crs="EPSG:3857")],
            correlate_result=_correlation_cells(),
        )
        assert storage.persist_and_respond.await_args.kwargs["crs"] == "EPSG:3857"


class TestCorrelationDelegation:
    """Thresholds reach the correlation service unchanged."""

    def test_thresholds_and_datasets_are_forwarded_verbatim(self):
        datasets = [_dataset("a"), _dataset("b"), _dataset("c")]
        _, _, correlate = _call(
            datasets,
            within_meters=250,
            within_seconds=900,
            min_sources=3,
            correlate_result=_correlation_cells(),
        )
        assert correlate.await_count == 1
        kwargs = correlate.await_args.kwargs
        assert kwargs["within_meters"] == 250
        assert kwargs["within_seconds"] == 900
        assert kwargs["min_sources"] == 3
        assert kwargs["datasets"] == datasets


class TestSuccessfulCorrelation:
    """What the handler persists and reports when cells are found."""

    def test_correlation_result_is_persisted_unchanged(self):
        cells = _correlation_cells(3)
        _, storage, _ = _call([_dataset("a"), _dataset("b")], correlate_result=cells)
        kwargs = storage.persist_and_respond.await_args.kwargs
        assert kwargs["gdf"] is cells
        assert kwargs["title"] == "Corroborated Cells"
        assert storage.empty_result.call_count == 0

    def test_summary_reports_cell_count_and_peak_source_count(self):
        _, storage, _ = _call(
            [_dataset("a"), _dataset("b"), _dataset("c")],
            min_sources=2,
            correlate_result=_correlation_cells(3),
        )
        summary = storage.persist_and_respond.await_args.kwargs["summary"]
        assert "Found 3 H3 cells" in summary
        assert "up to 3 sources" in summary, "the peak of unique_sources, not the floor"
        assert "'Corroborated Cells'" in summary

    def test_summary_falls_back_to_min_sources_without_a_unique_sources_column(self):
        """A result lacking the column still reports a defensible source count."""
        _, storage, _ = _call(
            [_dataset("a"), _dataset("b")],
            min_sources=2,
            correlate_result=_correlation_cells(2, unique_sources=False),
        )
        summary = storage.persist_and_respond.await_args.kwargs["summary"]
        assert "Found 2 H3 cells" in summary
        assert "up to 2 sources" in summary

    def test_description_records_the_inputs_and_thresholds(self):
        _, storage, _ = _call(
            [_dataset("a", title="Radar"), _dataset("b", title="AIS")],
            within_meters=500,
            within_seconds=1800,
            correlate_result=_correlation_cells(1),
        )
        description = storage.persist_and_respond.await_args.kwargs["description"]
        assert "Radar" in description and "AIS" in description
        assert "within 500m and 1800s" in description

    def test_output_crs_is_taken_from_the_input_datasets(self):
        _, storage, _ = _call(
            [_dataset("a"), _dataset("b")], correlate_result=_correlation_cells(1)
        )
        assert storage.persist_and_respond.await_args.kwargs["crs"] == "EPSG:4326"


class TestNoCorrelationFound:
    """Both no-result shapes the service can return."""

    @pytest.mark.parametrize(
        "result",
        [None, _correlation_cells(1).iloc[0:0]],
        ids=["none", "empty_frame"],
    )
    def test_absent_correlations_report_an_empty_result(self, result):
        _, storage, _ = _call([_dataset("a"), _dataset("b")], correlate_result=result)
        assert storage.persist_and_respond.await_count == 0
        assert storage.empty_result.call_count == 1

    def test_empty_result_summary_names_the_datasets_and_thresholds(self):
        _, storage, _ = _call(
            [_dataset("a", title="Radar"), _dataset("b", title="AIS")],
            within_meters=750,
            within_seconds=120,
            correlate_result=None,
        )
        kwargs = storage.empty_result.call_args.kwargs
        assert "No correlations found" in kwargs["summary"]
        assert "Radar" in kwargs["summary"] and "AIS" in kwargs["summary"]
        assert "750m and 120 seconds" in kwargs["summary"]
        assert kwargs["title"] == "Corroborated Cells"
        assert kwargs["workspace_id"] == "ws-test"


class TestFailureClassification:
    """How service failures surface to the caller."""

    def test_service_failure_raises_an_invocation_error(self):
        with pytest.raises(McpError) as exc:
            _call(
                [_dataset("a"), _dataset("b")],
                correlate_error=RuntimeError("duckdb spatial extension missing"),
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "Correlation operation failed" in payload["message"]
        assert "duckdb spatial extension missing" in payload["message"]

    def test_service_validation_error_raises_an_invocation_error(self):
        """``correlate`` validates independently and raises ``ValueError``."""
        with pytest.raises(McpError) as exc:
            _call(
                [_dataset("a"), _dataset("b")],
                correlate_error=ValueError("datasets cannot be None or empty"),
            )
        assert "datasets cannot be None or empty" in _payload(exc.value)["message"]

    def test_mcp_error_from_the_service_propagates_with_its_own_payload(self):
        """An already-structured error must not be re-wrapped and reclassified."""
        original = McpError(
            ErrorData(
                code=-1,
                message=json.dumps({
                    "error_code": ErrorCode.AUTH_REQUIRED.value,
                    "message": "workspace token expired",
                }),
                data={"error_code": ErrorCode.AUTH_REQUIRED.value},
            )
        )
        with pytest.raises(McpError) as exc:
            _call([_dataset("a"), _dataset("b")], correlate_error=original)
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.AUTH_REQUIRED.value
        assert payload["message"] == "workspace token expired"
        assert "Correlation operation failed" not in payload["message"]

    def test_missing_workspace_context_raises_an_auth_error(self):
        with pytest.raises(McpError) as exc:
            _call(
                [_dataset("a"), _dataset("b")],
                correlate_result=_correlation_cells(),
                missing_context=True,
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.AUTH_REQUIRED.value
        assert "no workspace in request" in payload["message"]

    def test_missing_workspace_context_never_reaches_the_correlation_service(self):
        worker_ctx, _, correlate = _harness(_correlation_cells())
        with _worker_context(worker_ctx, missing=True), pytest.raises(McpError):
            asyncio.run(
                space_time_corroboration_tool(
                    ctx=MagicMock(),
                    datasets=[_dataset("a"), _dataset("b")],
                    within_meters=1000,
                    within_seconds=3600,
                    min_sources=2,
                    output_title="Corroborated Cells",
                )
            )
        assert correlate.await_count == 0
