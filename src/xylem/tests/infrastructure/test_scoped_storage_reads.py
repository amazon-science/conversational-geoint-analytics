"""Storage reads outside DuckDB sign with the owning workspace's credentials.

Covers the S3 object handler's reads (``get``, ``get_raw``, ``exists``), the
MCP hive sample-file listing, and Iceberg table loads. With a credential
provider installed (scoped credentials on) each read signs with the owning
workspace's credentials; with none (off) it uses the platform role, exactly
as before. Writes, deletes and presigning stay on the platform role.
"""

from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.aws import (
    ScopedCredentials,
    reset_workspace_credential_provider,
)
from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError
from fangorn.heartwood.iceberg import IcebergCatalogConfig
from fangorn.xylem.api.mcp.server import _find_sample_file
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.infrastructure.iceberg import IcebergCatalogReader
from fangorn.xylem.infrastructure.persistence.s3_handler import S3ObjectHandler

BUCKET = "test-bucket"
OWNER = "ws-owner"
OWNER_KEY = "AKIAOWNER"


class FakeProvider:
    """Stands in for ``WorkspaceCredentialProvider``; records each request."""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.requested: list[str] = []
        self._error = error

    async def get(self, workspace_id: str) -> ScopedCredentials:
        self.requested.append(workspace_id)
        if self._error is not None:
            raise self._error
        return ScopedCredentials(
            workspace_id=workspace_id,
            access_key_id=OWNER_KEY,
            secret_access_key="owner-secret",
            session_token="owner-token",
        )


class RecordingS3:
    """Records every client the seams create, and with which kwargs."""

    def __init__(self) -> None:
        self.clients: list[tuple[str, dict[str, Any]]] = []
        self.s3 = MagicMock()
        body = AsyncMock()
        body.read = AsyncMock(return_value=b"bytes")
        self.s3.get_object = AsyncMock(return_value={"Body": body})
        self.s3.head_object = AsyncMock(return_value={"ContentLength": 5})
        self.s3.delete_object = AsyncMock()
        self.s3.list_objects_v2 = AsyncMock(
            return_value={"Contents": [{"Key": f"xylem/{OWNER}/t/y=1/a.parquet"}]}
        )

    @asynccontextmanager
    async def client(self, service: str, **kwargs: Any):
        self.clients.append((service, kwargs))
        yield self.s3

    @property
    def signed_keys(self) -> list[str | None]:
        return [kw.get("aws_access_key_id") for _, kw in self.clients]


@pytest.fixture
def scoped():
    """Scoped credentials on, via an installed provider."""
    provider = FakeProvider()
    reset_workspace_credential_provider(provider)
    yield provider
    reset_workspace_credential_provider()


@pytest.fixture
def unscoped(monkeypatch):
    """Scoped credentials off: no provider, flag unset."""
    monkeypatch.delenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", raising=False)
    reset_workspace_credential_provider()
    yield
    reset_workspace_credential_provider()


@pytest.fixture
def refusing():
    """Scoped credentials on, but STS refuses."""
    provider = FakeProvider(error=ScopedStorageUnavailableError("refused"))
    reset_workspace_credential_provider(provider)
    yield provider
    reset_workspace_credential_provider()


@pytest.fixture
def s3():
    recorder = RecordingS3()
    with (
        patch(
            "fangorn.heartwood.aws.workspace_credentials.aws_client",
            new=recorder.client,
        ),
        patch(
            "fangorn.xylem.infrastructure.persistence.s3_handler.aws_client",
            new=recorder.client,
        ),
    ):
        yield recorder


@pytest.fixture
def handler() -> S3ObjectHandler:
    return S3ObjectHandler(bucket=BUCKET, prefix="xylem")


def _blob() -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="blob-1",
        workspace_id=OWNER,
        structure=DataStructure.UNSTRUCTURED,
        source="test",
        mime_type="text/plain",
        location=f"s3://{BUCKET}/xylem/{OWNER}/test/blob-1.txt",
        tool_call={"id": "tc-1", "name": "T", "args": {}},
    )


class TestObjectHandlerReads:
    async def test_get_raw_signs_as_the_owner(self, scoped, s3, handler):
        assert await handler.get_raw(_blob()) == b"bytes"

        assert scoped.requested == [OWNER]
        assert s3.signed_keys == [OWNER_KEY]

    async def test_exists_signs_as_the_owner(self, scoped, s3, handler):
        assert await handler.exists(_blob()) is True

        assert scoped.requested == [OWNER]
        assert s3.signed_keys == [OWNER_KEY]

    async def test_get_signs_as_the_owner(self, scoped, s3, handler):
        with patch("fangorn.xylem.domain.objects.DatasetObjectFactory.read"):
            await handler.get(_blob())

        assert scoped.requested == [OWNER]
        assert s3.signed_keys == [OWNER_KEY]

    async def test_reads_use_the_platform_role_when_off(self, unscoped, s3, handler):
        await handler.get_raw(_blob())
        await handler.exists(_blob())

        assert s3.clients == [("s3", {}), ("s3", {})]

    async def test_writes_and_upload_head_stay_on_the_platform_role(
        self, scoped, s3, handler
    ):
        await handler.delete(_blob())
        await handler.content_length(_blob())

        assert scoped.requested == []
        assert s3.signed_keys == [None, None]

    async def test_refused_credentials_fail_closed(self, refusing, s3, handler):
        with pytest.raises(ScopedStorageUnavailableError):
            await handler.get_raw(_blob())

        s3.s3.get_object.assert_not_called()


class TestSampleFileListing:
    LOCATION = f"s3://{BUCKET}/xylem/{OWNER}/t/y=*/*.parquet"

    async def test_lists_as_the_owner(self, scoped, s3):
        sample = await _find_sample_file(
            self.LOCATION, expected_bucket=BUCKET, workspace_id=OWNER
        )

        assert sample == f"s3://{BUCKET}/xylem/{OWNER}/t/y=1/a.parquet"
        assert scoped.requested == [OWNER]
        assert s3.signed_keys == [OWNER_KEY]

    async def test_lists_with_the_platform_role_when_off(self, unscoped, s3):
        await _find_sample_file(
            self.LOCATION, expected_bucket=BUCKET, workspace_id=OWNER
        )

        assert s3.clients == [("s3", {})]

    async def test_refused_credentials_are_not_swallowed(self, refusing, s3):
        """Every other listing failure degrades to None; this one fails closed."""
        with pytest.raises(ScopedStorageUnavailableError):
            await _find_sample_file(
                self.LOCATION, expected_bucket=BUCKET, workspace_id=OWNER
            )

        s3.s3.list_objects_v2.assert_not_called()


def _table() -> MagicMock:
    table = MagicMock()
    table.properties = {}
    table.current_snapshot.return_value = None
    table.schema.return_value.fields = []
    table.location.return_value = "s3://bucket/warehouse/ws_owner/t"
    return table


@pytest.fixture
def catalog():
    with patch("fangorn.xylem.infrastructure.iceberg.SqlCatalog") as catalog_cls:
        shared = MagicMock()
        shared.properties = {"uri": "postgresql://host/db"}
        shared.load_table.return_value = _table()
        catalog_cls.return_value = shared
        yield shared


@pytest.fixture
def reader(catalog) -> IcebergCatalogReader:
    return IcebergCatalogReader(
        config=IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://bucket/warehouse"
        )
    )


class TestIcebergTableLoads:
    def test_credentials_load_through_a_scoped_view(self, reader, catalog):
        credentials = ScopedCredentials(
            workspace_id=OWNER,
            access_key_id=OWNER_KEY,
            secret_access_key="owner-secret",
        )
        view = MagicMock()
        view.load_table.return_value = _table()
        with patch(
            "fangorn.xylem.infrastructure.iceberg.scoped_catalog", return_value=view
        ) as scope:
            reader.load_table_info("ws_owner.t", credentials=credentials)

        scope.assert_called_once_with(catalog, credentials)
        view.load_table.assert_called_once_with("ws_owner.t")
        catalog.load_table.assert_not_called()

    def test_no_credentials_load_through_the_shared_catalog(self, reader, catalog):
        reader.load_table_info("ws_owner.t")

        catalog.load_table.assert_called_once_with("ws_owner.t")

    async def test_read_table_info_fetches_the_owner_credentials(self, scoped, reader):
        with patch.object(reader, "load_table_info") as load:
            await reader.read_table_info("ws_owner.t", workspace_id=OWNER)

        assert scoped.requested == [OWNER]
        credentials = load.call_args.kwargs["credentials"]
        assert credentials.workspace_id == OWNER
        assert credentials.access_key_id == OWNER_KEY

    async def test_read_table_info_is_unscoped_when_off(self, unscoped, reader):
        with patch.object(reader, "load_table_info") as load:
            await reader.read_table_info("ws_owner.t", workspace_id=OWNER)

        assert load.call_args.kwargs["credentials"] is None

    async def test_read_table_info_fails_closed(self, refusing, reader):
        with (
            patch.object(reader, "load_table_info") as load,
            pytest.raises(ScopedStorageUnavailableError),
        ):
            await reader.read_table_info("ws_owner.t", workspace_id=OWNER)

        load.assert_not_called()
