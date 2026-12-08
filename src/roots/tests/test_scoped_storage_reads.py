"""Roots reads workspace data with the caller's workspace credentials.

With ``FANGORN_STORAGE_SCOPED_CREDENTIALS`` on (a provider installed), every
read signs with the owning workspace's read-only credentials; with it off the
reads are exactly what they were (the platform role). Writes are untouched.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from fangorn.heartwood.aws import (
    ScopedCredentials,
    reset_workspace_credential_provider,
)
from fangorn.heartwood.duckdb.storage_secret import STORAGE_SECRET_NAME
from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.roots.core.storage import DatasetStorage

WS = "ws-0123456789ab"
LOCATION = f"s3://test-bucket/xylem/{WS}/roots-geospatial-geoprocessing/d-1.parquet"
GLOB = f"s3://test-bucket/xylem/{WS}/roots-geospatial-geoprocessing/d-1/*.parquet"


class FakeProvider:
    """Issues fixed credentials and records which workspaces asked."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[str] = []
        self.fail = fail

    async def get(self, workspace_id: str) -> ScopedCredentials:
        self.calls.append(workspace_id)
        if self.fail:
            raise ScopedStorageUnavailableError("sts said no: role arn xyz")
        return ScopedCredentials(
            workspace_id=workspace_id,
            access_key_id="AKIAWORKSPACE",
            secret_access_key="ws-secret",
            session_token="ws-token",
        )


@pytest.fixture
def provider():
    fake = FakeProvider()
    reset_workspace_credential_provider(fake)  # type: ignore[arg-type]
    yield fake
    reset_workspace_credential_provider()


@pytest.fixture
def failing_provider():
    fake = FakeProvider(fail=True)
    reset_workspace_credential_provider(fake)  # type: ignore[arg-type]
    yield fake
    reset_workspace_credential_provider()


@pytest.fixture
def flag_off(monkeypatch):
    monkeypatch.delenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", raising=False)
    reset_workspace_credential_provider()
    yield
    reset_workspace_credential_provider()


def _parquet_bytes() -> bytes:
    buf = BytesIO()
    pq.write_table(pa.table({"a": [1, 2, 3]}), buf)
    return buf.getvalue()


@pytest.fixture
def s3_client():
    """Patch the S3 client heartwood builds; record each client's kwargs."""
    body = AsyncMock()
    body.read = AsyncMock(return_value=_parquet_bytes())
    s3 = AsyncMock()
    s3.get_object = AsyncMock(return_value={"Body": body})
    calls: list[dict] = []

    @asynccontextmanager
    async def _client(service, **kwargs):
        assert service == "s3"
        calls.append(kwargs)
        yield s3

    with patch("fangorn.heartwood.aws.workspace_credentials.aws_client", _client):
        yield calls, s3


@pytest.fixture
def storage() -> DatasetStorage:
    return DatasetStorage(
        bucket="test-bucket",
        prefix="xylem",
        source_name="roots-geospatial-geoprocessing",
    )


class _RecordingConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: str) -> MagicMock:
        self.statements.append(sql)
        result = MagicMock()
        result.fetchdf.return_value = pd.DataFrame({"a": [1]})
        return result

    def close(self) -> None:
        pass


@pytest.fixture
def duckdb_connect():
    con = _RecordingConnection()
    with patch(
        "fangorn.roots.core.storage.parquet.duckdb.connect", return_value=con
    ) as m:
        yield m, con


class TestParquetGetWithScopedCredentials:
    async def test_read_arrow_signs_with_the_workspace_credentials(
        self, provider, s3_client, storage
    ):
        calls, s3 = s3_client
        table = await storage.read_arrow(LOCATION, workspace_id=WS)
        assert table.num_rows == 3
        assert provider.calls == [WS]
        assert calls == [
            {
                "aws_access_key_id": "AKIAWORKSPACE",
                "aws_secret_access_key": "ws-secret",
                "aws_session_token": "ws-token",
            }
        ]

    async def test_read_dataset_signs_with_the_workspace_credentials(
        self, provider, s3_client, storage
    ):
        calls, _ = s3_client
        gdf = await storage.read_dataset(LOCATION, workspace_id=WS)
        assert len(gdf) == 3
        assert calls[0]["aws_access_key_id"] == "AKIAWORKSPACE"

    async def test_no_workspace_fails_closed_without_a_request(
        self, provider, s3_client, storage
    ):
        calls, s3 = s3_client
        with pytest.raises(ScopedStorageUnavailableError):
            await storage.read_arrow(LOCATION, workspace_id=None)
        assert calls == []
        s3.get_object.assert_not_called()

    async def test_issue_failure_is_service_unavailable_without_details(
        self, failing_provider, s3_client, storage
    ):
        calls, _ = s3_client
        with pytest.raises(ScopedStorageUnavailableError) as exc:
            await storage.read_dataset(LOCATION, workspace_id=WS)
        assert exc.value.error_code is ErrorCode.SERVICE_UNAVAILABLE
        assert "arn" not in str(exc.value)
        assert exc.value.__cause__ is None
        assert calls == []


class TestParquetGlobWithScopedCredentials:
    async def test_glob_loads_the_workspace_secret(
        self, provider, duckdb_connect, storage
    ):
        connect, con = duckdb_connect
        await storage.read_dataset(GLOB, workspace_id=WS)
        assert connect.call_args.kwargs["config"]["allow_persistent_secrets"] is False
        joined = "\n".join(con.statements)
        assert "load_aws_credentials" not in joined
        assert "SET s3_access_key_id=''" in con.statements
        secrets = [s for s in con.statements if STORAGE_SECRET_NAME in s]
        # Denied first by the shared scoped setup, then the workspace's.
        assert "fangorn-storage-denied.invalid" in secrets[0]
        secret = secrets[-1]
        assert "KEY_ID 'AKIAWORKSPACE'" in secret
        assert "SESSION_TOKEN 'ws-token'" in secret
        # The secret is loaded before the read runs.
        assert con.statements.index(secret) < len(con.statements) - 1
        assert con.statements[-1].startswith("SELECT * FROM")


class TestFlagOffIsUnchanged:
    async def test_get_uses_the_platform_client(self, flag_off, s3_client, storage):
        calls, s3 = s3_client
        await storage.read_arrow(LOCATION, workspace_id=WS)
        await storage.read_dataset(LOCATION, workspace_id=None)
        assert calls == [{}, {}]
        assert s3.get_object.await_count == 2

    async def test_glob_loads_the_process_credentials(
        self, flag_off, duckdb_connect, storage
    ):
        connect, con = duckdb_connect
        await storage.read_dataset(GLOB, workspace_id=WS)
        assert "allow_persistent_secrets" not in connect.call_args.kwargs["config"]
        assert con.statements[:2] == [
            "LOAD httpfs; LOAD aws;",
            "CALL load_aws_credentials();",
        ]
        assert not any(STORAGE_SECRET_NAME in s for s in con.statements)

    async def test_write_still_uses_the_platform_role(self, provider, storage):
        s3 = AsyncMock()

        @asynccontextmanager
        async def _client(service, **kwargs):
            assert kwargs == {}
            yield s3

        with patch("fangorn.roots.core.storage.parquet.aws_client", _client):
            await storage.write_parquet(gpd.GeoDataFrame({"a": [1]}), LOCATION)
        s3.put_object.assert_awaited_once()
        assert provider.calls == []


class TestIcebergReadsUseAScopedCatalog:
    async def test_read_arrow_scans_through_the_scoped_view(self, provider):
        from fangorn.roots.core.storage.iceberg import IcebergStorage

        storage = IcebergStorage.__new__(IcebergStorage)
        storage.warehouse = "s3://test-bucket/xylem/iceberg"
        storage._catalog = MagicMock()
        storage._catalog.properties = {"s3.region": "us-east-1"}
        storage._parquet_fallback = None
        view = MagicMock()
        view.load_table.return_value.scan.return_value.to_arrow.return_value = pa.table({
            "a": [1]
        })

        def _scoped(catalog, creds):
            assert catalog is storage._catalog
            assert creds.access_key_id == "AKIAWORKSPACE"
            return view

        with patch("fangorn.roots.core.storage.iceberg.scoped_catalog", _scoped):
            table = await storage.read_arrow(
                "s3://test-bucket/xylem/iceberg/ws_ns/roots_t", workspace_id=WS
            )

        assert table.num_rows == 1
        view.load_table.assert_called_once_with("ws_ns.roots_t")
        storage._catalog.load_table.assert_not_called()


class TestToolLayerErrorCode:
    async def test_unavailable_credentials_surface_as_data_unavailable(
        self, failing_provider, storage
    ):
        import json

        from mcp.shared.exceptions import McpError

        from fangorn.heartwood.mcp import BaseToolContext, create_tool_scope
        from fangorn.heartwood.mcp.worker_context import WorkerContext

        def _build(ctx, worker):
            return BaseToolContext(ctx=ctx, worker=worker)

        scope = create_tool_scope(_build)
        worker = WorkerContext(workspace_id=WS, tool_call_id="tc-1")
        with (
            patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker),
            pytest.raises(McpError) as exc,
        ):
            async with scope(MagicMock()) as tc:
                await storage.read_dataset(LOCATION, workspace_id=tc.workspace_id)

        body = json.loads(exc.value.error.message)
        assert body["error_code"] == ErrorCode.SERVICE_UNAVAILABLE.value
        assert "arn" not in body["message"]
