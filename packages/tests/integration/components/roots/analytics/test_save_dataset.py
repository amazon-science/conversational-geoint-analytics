"""Integration tests for the Roots Analytics SaveDataset tool (#684).

SaveDataset is the ingest counterpart to RunSQLQuery: it takes a DataFrame the
caller built in its notebook (serialized as base64 parquet) and persists it to
S3 Iceberg via the same ``persist_and_respond`` path, returning a workspace
object with a real ``s3://`` location a training Job can read. The unit tests
mock ``tool_scope``/``persist_and_respond``; this exercises the LIVE gateway
route, the ``_meta.client.tool_call.tool_call_id`` contract, and the real S3
persistence — the round-trip the /mnt fix depends on.

The tools are reached through Xylem, the way agents reach them. The
persistence test uses Xylem's REST invoke because it is the gateway path that
forwards a caller's ``tool_call_id`` (the passthrough MCP mints its own).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/analytics/test_save_dataset.py -v
"""

import base64
import io

import httpx
import pandas as pd
import pytest
from conftest import MCP_TIMEOUT_STANDARD, DatasetTracker, create_mcp_session

from fangorn.heartwood.models.gateway import ToolInvocationResult

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


def _parquet_b64(df: pd.DataFrame) -> str:
    """Serialize a DataFrame to base64 parquet — what workspace.save sends."""
    buf = io.BytesIO()
    df.to_parquet(buf, index=False)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class TestSaveDatasetTool:
    async def test_lists_save_dataset_tool(
        self,
        require_roots_platform_analytics: None,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Roots Analytics exposes the SaveDataset tool."""
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()
            tool_names = {t.name for t in tools_result.tools}
            assert "SaveDataset" in tool_names, (
                f"SaveDataset not found. Available tools: {tool_names}"
            )

    async def test_save_dataset_persists_to_s3_iceberg(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """A base64-parquet DataFrame round-trips through SaveDataset to a real
        S3 Iceberg dataset — the gateway route + tool_call_id contract +
        persistence, unmocked. Xylem registers the tool's WorkspaceObject under
        the caller's ``tool_call_id``; the catalogue record carries the
        ``s3://`` location a training Job reads, so assert on it directly."""
        df = pd.DataFrame({
            "temperature": [10.5, 20.0, 30.2],
            "humidity": [40, 55, 70],
            "label": ["a", "b", "c"],
        })
        data_b64 = _parquet_b64(df)

        # SaveDataset persists the WorkspaceObject with id == tool_call_id
        # (persist_and_respond, both iceberg + parquet backends), so this is the
        # id of the durable dataset we must reap in the finally below — the
        # workspace_id fixture is the SHARED analyst workspace, so a leaked
        # dataset accumulates across CI runs.
        dataset_id = f"savetest_{unique_id}"

        try:
            response = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/roots-platform-analytics/SaveDataset/invoke",
                json={
                    "arguments": {
                        "data": data_b64,
                        "result_name": f"Save Test {unique_id}",
                    },
                    # SaveDataset keys the dataset id off this, like RunSQLQuery.
                    "tool_call_meta": {
                        "execution_id": f"exec-savetest-{unique_id}",
                        "workspace_id": workspace_id,
                        "tool_call_id": dataset_id,
                        "tool_name": "roots-analytics.SaveDataset",
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=60.0,
            )
            assert response.status_code == 200, (
                f"SaveDataset invoke failed: {response.status_code} {response.text}"
            )
            result = ToolInvocationResult.model_validate(response.json())
            assert not result.is_error, f"SaveDataset failed: {result.get_error_text()}"
            # The PREVIEW part carries the row/col summary.
            full = result.get_text_content()
            assert "3 rows" in full, f"Expected 3 rows in summary: {full[:300]}"
            assert result.persisted, f"SaveDataset output not persisted: {full[:500]}"
            assert result.datastore_ref == dataset_id, (
                f"Dataset must be keyed on the caller's tool_call_id {dataset_id}, "
                f"got {result.datastore_ref}"
            )

            meta = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta.status_code == 200, meta.text
            location = meta.json().get("location") or ""
            assert location.startswith("s3://"), (
                f"Saved dataset must expose an s3:// location (what ml.train "
                f"reads): {meta.json()}"
            )
        finally:
            # Reap the persisted dataset so it doesn't leak into the shared
            # analyst workspace (mirrors test_sql_query.py). Best-effort.
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_declared_coordinates_make_the_dataset_spatial(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """A frame saved with latitude_column/longitude_column is
        registered with a spatial dimension, so the map accepts it."""
        df = pd.DataFrame({
            "longitude": [115.1, 116.4],
            "latitude": [-20.6, -20.2],
            "predicted_type": ["Cargo", "Tanker"],
        })
        dataset_id = f"savecoords_{unique_id}"
        try:
            response = await authenticated_client.post(
                f"{xylem_url}/gateway/tools/roots-platform-analytics/SaveDataset/invoke",
                json={
                    "arguments": {
                        "data": _parquet_b64(df),
                        "result_name": f"Save Coords {unique_id}",
                        "latitude_column": "latitude",
                        "longitude_column": "longitude",
                    },
                    "tool_call_meta": {
                        "execution_id": f"exec-savecoords-{unique_id}",
                        "workspace_id": workspace_id,
                        "tool_call_id": dataset_id,
                        "tool_name": "roots-analytics.SaveDataset",
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=60.0,
            )
            assert response.status_code == 200, response.text
            result = ToolInvocationResult.model_validate(response.json())
            assert not result.is_error, result.get_error_text()

            meta = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta.status_code == 200, meta.text
            spatial = (meta.json().get("dimensions") or {}).get("spatial") or {}
            assert spatial.get("geometry_column") == "geometry", meta.json()
            assert spatial.get("crs") == "EPSG:4326", meta.json()
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_save_dataset_rejects_invalid_base64(
        self,
        require_roots_platform_analytics: None,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """A non-base64 ``data`` payload is a clean tool error, not a 500."""
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="SaveDataset",
                arguments={"data": "!!!not-base64-parquet!!!"},
                meta={"client": {"tool_call": {"tool_call_id": f"bad_{unique_id}"}}},
            )
            tracked_datasets.track_output(workspace_id, result)
            assert result.isError, "Invalid base64 must surface as a tool error"
