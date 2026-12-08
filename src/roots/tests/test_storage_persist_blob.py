"""Tests for DatasetStorage.persist_blob() streaming multipart upload."""

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.heartwood.models.provenance import ObjectProvenance
from fangorn.roots.core.storage import BlobTooLargeError, DatasetStorage


@pytest.fixture
def mock_s3():
    """A mock S3 client with multipart-upload verbs stubbed."""
    s3 = AsyncMock()
    s3.create_multipart_upload = AsyncMock(return_value={"UploadId": "upload-1"})
    # Each upload_part returns a distinct ETag based on call count.
    s3.upload_part = AsyncMock(side_effect=_etag_sequence())
    s3.complete_multipart_upload = AsyncMock(return_value={})
    s3.abort_multipart_upload = AsyncMock(return_value={})
    return s3


def _etag_sequence():
    n = 0

    def _next(*_args, **_kwargs):
        nonlocal n
        n += 1
        return {"ETag": f"etag-{n}"}

    while True:
        yield _next()


@pytest.fixture
def storage(mock_s3):
    """DatasetStorage whose session yields the mock S3 client."""
    s = DatasetStorage(
        bucket="test-bucket",
        prefix="xylem",
        source_name="roots-geospatial-stac",
    )
    client_cm = MagicMock()
    client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
    client_cm.__aexit__ = AsyncMock(return_value=False)
    with patch("fangorn.roots.core.storage.parquet.aws_client", return_value=client_cm):
        yield s


@pytest.fixture
def mock_ctx():
    ctx = MagicMock()
    ctx.report_progress = AsyncMock()
    return ctx


def _blob_object() -> WorkspaceObject:
    """A pre-built BLOB WorkspaceObject as the DownloadAsset tool would make."""
    return WorkspaceObject(
        id="tc-blob-1",
        workspace_id="ws-123",
        title="Harvested COG",
        description="Asset harvested from sentinel-2-l2a/item-1",
        structure=DataStructure.BLOB,
        mime_type="image/tiff",
        location="",
        dimensions=Dimensions(
            spatial=SpatialInfo(crs="EPSG:4326", extent=[-1.0, 50.0, 0.0, 51.0])
        ),
        provenance=ObjectProvenance(
            source="roots-geospatial-stac", parent_ids=["discovery-ds"]
        ),
    )


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for p in parts:
        yield p


class TestPersistBlob:
    @pytest.mark.asyncio
    async def test_happy_path_single_part(self, storage, mock_ctx, mock_s3):
        obj = _blob_object()
        result = await storage.persist_blob(
            mock_ctx,
            _chunks(b"tiffbytes"),
            obj,
            "Harvested asset",
            mime_type="image/tiff",
            max_bytes=1024,
        )

        # Multipart lifecycle: create → one part → complete, no abort.
        mock_s3.create_multipart_upload.assert_awaited_once()
        assert mock_s3.upload_part.await_count == 1
        mock_s3.complete_multipart_upload.assert_awaited_once()
        mock_s3.abort_multipart_upload.assert_not_awaited()

        # ContentType propagated to the created upload.
        _, kwargs = mock_s3.create_multipart_upload.call_args
        assert kwargs["ContentType"] == "image/tiff"

        # Object stamped as a completed BLOB with byte size and mime extension.
        assert obj.structure == DataStructure.BLOB
        assert obj.mime_type == "image/tiff"
        assert obj.table_format is None
        assert obj.size == len(b"tiffbytes")
        assert obj.status == DatasetStatus.COMPLETE
        assert obj.location.endswith(
            "xylem/ws-123/roots-geospatial-stac/tc-blob-1.tiff"
        )

        # Two-part MCP response.
        assert len(result) == 2
        assert result[0].text == "Harvested asset"

    @pytest.mark.asyncio
    async def test_multiple_parts_flushed_at_boundary(self, storage, mock_ctx, mock_s3):
        # Two chunks each >= the 8 MiB part size force multiple parts.
        big = b"x" * (9 * 1024 * 1024)
        obj = _blob_object()
        await storage.persist_blob(
            mock_ctx,
            _chunks(big, big),
            obj,
            "big",
            mime_type="image/tiff",
            max_bytes=64 * 1024 * 1024,
        )

        # 18 MiB in ≥8 MiB parts → at least 2 upload_part calls, then complete.
        assert mock_s3.upload_part.await_count >= 2
        mock_s3.complete_multipart_upload.assert_awaited_once()
        mock_s3.abort_multipart_upload.assert_not_awaited()
        assert obj.size == 2 * len(big)

        # complete_multipart_upload got sequential part numbers.
        _, kwargs = mock_s3.complete_multipart_upload.call_args
        part_numbers = [p["PartNumber"] for p in kwargs["MultipartUpload"]["Parts"]]
        assert part_numbers == list(range(1, len(part_numbers) + 1))

    @pytest.mark.asyncio
    async def test_content_length_over_cap_rejected_preflight(
        self, storage, mock_ctx, mock_s3
    ):
        obj = _blob_object()
        with pytest.raises(BlobTooLargeError):
            await storage.persist_blob(
                mock_ctx,
                _chunks(b"unused"),
                obj,
                "too big",
                mime_type="image/tiff",
                max_bytes=100,
                content_length=200,
            )

        # Rejected before opening the upload — no S3 calls at all.
        mock_s3.create_multipart_upload.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_streamed_bytes_over_cap_aborts(self, storage, mock_ctx, mock_s3):
        # No content_length declared; the cap is only hit mid-stream.
        obj = _blob_object()
        with pytest.raises(BlobTooLargeError):
            await storage.persist_blob(
                mock_ctx,
                _chunks(b"a" * 60, b"b" * 60),
                obj,
                "sneaky",
                mime_type="image/tiff",
                max_bytes=100,
            )

        # Upload was opened then aborted; never completed.
        mock_s3.create_multipart_upload.assert_awaited_once()
        mock_s3.abort_multipart_upload.assert_awaited_once()
        mock_s3.complete_multipart_upload.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_transport_error_aborts_upload(self, storage, mock_ctx, mock_s3):
        mock_s3.upload_part = AsyncMock(side_effect=RuntimeError("connection reset"))
        obj = _blob_object()
        with pytest.raises(RuntimeError, match="connection reset"):
            await storage.persist_blob(
                mock_ctx,
                _chunks(b"data"),
                obj,
                "fails",
                mime_type="image/tiff",
                max_bytes=1024,
            )

        mock_s3.abort_multipart_upload.assert_awaited_once()
        mock_s3.complete_multipart_upload.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_parameterized_geotiff_mime_gets_clean_extension(
        self, storage, mock_ctx, mock_s3
    ):
        obj = _blob_object()
        await storage.persist_blob(
            mock_ctx,
            _chunks(b"cog"),
            obj,
            "geotiff",
            mime_type="image/tiff; application=geotiff",
            max_bytes=1024,
        )
        # Parameterized mime normalized to .tiff (not .bin).
        assert obj.location.endswith(".tiff")
        assert obj.mime_type == "image/tiff; application=geotiff"

    @pytest.mark.asyncio
    async def test_empty_stream_writes_single_empty_part(
        self, storage, mock_ctx, mock_s3
    ):
        obj = _blob_object()
        await storage.persist_blob(
            mock_ctx,
            _chunks(),
            obj,
            "empty",
            mime_type="application/octet-stream",
            max_bytes=1024,
        )
        # A zero-byte asset still completes with exactly one (empty) part.
        assert mock_s3.upload_part.await_count == 1
        mock_s3.complete_multipart_upload.assert_awaited_once()
        assert obj.size == 0
        assert mock_s3.upload_part.call_args == call(
            Bucket="test-bucket",
            Key="xylem/ws-123/roots-geospatial-stac/tc-blob-1.bin",
            PartNumber=1,
            UploadId="upload-1",
            Body=b"",
        )


class TestIcebergPersistBlobDelegation:
    """A blob is opaque bytes on S3, never an Iceberg table, so IcebergStorage
    always hands persist_blob to its Parquet fallback."""

    def _iceberg(self, parquet_fallback):
        from fangorn.heartwood.iceberg import IcebergCatalogConfig
        from fangorn.roots.core.storage import IcebergStorage

        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri="sqlite:///:memory:",
                warehouse="/tmp/warehouse",
            ),
            source_name="roots-geospatial-stac",
            parquet_fallback=parquet_fallback,
        )

    @pytest.mark.asyncio
    async def test_delegates_to_parquet_fallback(self, mock_ctx):
        fallback = MagicMock()
        fallback.persist_blob = AsyncMock(return_value=["delegated"])
        obj = _blob_object()

        result = await self._iceberg(fallback).persist_blob(
            mock_ctx,
            _chunks(b"bytes"),
            obj,
            "summary",
            mime_type="image/tiff",
            max_bytes=1024,
        )

        assert result == ["delegated"]
        fallback.persist_blob.assert_awaited_once()
        kwargs = fallback.persist_blob.await_args.kwargs
        assert kwargs["mime_type"] == "image/tiff"
        assert kwargs["max_bytes"] == 1024

    @pytest.mark.asyncio
    async def test_no_fallback_raises_value_error(self, mock_ctx):
        """Without a fallback there is nowhere to put the bytes. Fail loudly
        rather than silently dropping the harvest or attempting an Iceberg
        write that cannot represent opaque binary."""
        with pytest.raises(ValueError, match="no Parquet fallback"):
            await self._iceberg(None).persist_blob(
                mock_ctx,
                _chunks(b"bytes"),
                _blob_object(),
                "summary",
                mime_type="image/tiff",
                max_bytes=1024,
            )
