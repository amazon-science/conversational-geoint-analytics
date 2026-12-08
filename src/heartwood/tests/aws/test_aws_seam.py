"""Tests for fangorn.heartwood.aws (async AWS client seam and S3 transfer helpers)."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.aws import (
    aws_client,
    download_to_path,
    get_aws_session,
    multipart_upload_bytes,
)
from fangorn.heartwood.aws import client as client_module


@pytest.fixture
def fresh_session():
    """Reset the cached process-wide session around each test."""
    client_module._session = None
    yield
    client_module._session = None


@pytest.fixture
def mock_s3():
    """An async S3 client with multipart verbs stubbed."""
    s3 = AsyncMock()
    s3.create_multipart_upload = AsyncMock(return_value={"UploadId": "upload-1"})
    etags = iter(f"etag-{n}" for n in range(1, 100))
    s3.upload_part = AsyncMock(side_effect=lambda **_kw: {"ETag": next(etags)})
    s3.complete_multipart_upload = AsyncMock(return_value={})
    s3.abort_multipart_upload = AsyncMock(return_value={})
    return s3


class TestClientFactory:
    def test_session_is_cached_process_wide(self, fresh_session):
        assert get_aws_session() is get_aws_session()

    def test_aws_client_forwards_service_and_kwargs(self, fresh_session):
        session = MagicMock()
        with patch.object(client_module, "get_session", return_value=session):
            aws_client("bedrock-runtime", region_name="us-east-1")
        session.create_client.assert_called_once_with(
            "bedrock-runtime", region_name="us-east-1"
        )


class TestMultipartUploadBytes:
    async def test_splits_body_into_parts_and_completes(self, mock_s3):
        body = b"a" * 10 + b"b" * 10 + b"c" * 5
        await multipart_upload_bytes(
            mock_s3, bucket="bkt", key="k", body=body, part_bytes=10
        )

        sent = [c.kwargs for c in mock_s3.upload_part.call_args_list]
        assert [p["PartNumber"] for p in sent] == [1, 2, 3]
        assert [p["Body"] for p in sent] == [b"a" * 10, b"b" * 10, b"c" * 5]
        mock_s3.complete_multipart_upload.assert_awaited_once_with(
            Bucket="bkt",
            Key="k",
            UploadId="upload-1",
            MultipartUpload={
                "Parts": [
                    {"ETag": "etag-1", "PartNumber": 1},
                    {"ETag": "etag-2", "PartNumber": 2},
                    {"ETag": "etag-3", "PartNumber": 3},
                ]
            },
        )
        mock_s3.abort_multipart_upload.assert_not_called()

    async def test_content_type_and_metadata_reach_create(self, mock_s3):
        await multipart_upload_bytes(
            mock_s3,
            bucket="bkt",
            key="k",
            body=b"x",
            content_type="application/vnd.apache.parquet",
            metadata={"xylem-id": "ds-1"},
        )
        mock_s3.create_multipart_upload.assert_awaited_once_with(
            Bucket="bkt",
            Key="k",
            ContentType="application/vnd.apache.parquet",
            Metadata={"xylem-id": "ds-1"},
        )

    async def test_empty_body_uploads_single_empty_part(self, mock_s3):
        await multipart_upload_bytes(mock_s3, bucket="bkt", key="k", body=b"")
        mock_s3.upload_part.assert_awaited_once()
        assert mock_s3.upload_part.call_args.kwargs["Body"] == b""
        mock_s3.complete_multipart_upload.assert_awaited_once()

    async def test_failure_aborts_upload_and_reraises(self, mock_s3):
        mock_s3.upload_part = AsyncMock(side_effect=RuntimeError("boom"))
        with pytest.raises(RuntimeError, match="boom"):
            await multipart_upload_bytes(mock_s3, bucket="bkt", key="k", body=b"x")
        mock_s3.abort_multipart_upload.assert_awaited_once_with(
            Bucket="bkt", Key="k", UploadId="upload-1"
        )
        mock_s3.complete_multipart_upload.assert_not_called()

    async def test_cancellation_aborts_upload(self, mock_s3):
        """BaseException (cancellation), not just Exception, must abort —
        a cancelled request would otherwise orphan billable parts."""
        mock_s3.upload_part = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await multipart_upload_bytes(mock_s3, bucket="bkt", key="k", body=b"x")
        mock_s3.abort_multipart_upload.assert_awaited_once()

    async def test_abort_failure_does_not_mask_original_error(self, mock_s3):
        mock_s3.upload_part = AsyncMock(side_effect=RuntimeError("original"))
        mock_s3.abort_multipart_upload = AsyncMock(side_effect=OSError("abort down"))
        with pytest.raises(RuntimeError, match="original"):
            await multipart_upload_bytes(mock_s3, bucket="bkt", key="k", body=b"x")


class TestDownloadToPath:
    async def test_streams_chunks_to_file(self, tmp_path):
        chunks = [b"hello ", b"world", b""]
        stream = AsyncMock()
        stream.read = AsyncMock(side_effect=chunks)
        s3 = AsyncMock()
        s3.get_object = AsyncMock(return_value={"Body": stream})

        dest = tmp_path / "model.pkl"
        await download_to_path(s3, bucket="bkt", key="k", path=str(dest))

        assert dest.read_bytes() == b"hello world"
        s3.get_object.assert_awaited_once_with(Bucket="bkt", Key="k")

    async def test_empty_object_writes_empty_file(self, tmp_path):
        stream = AsyncMock()
        stream.read = AsyncMock(side_effect=[b""])
        s3 = AsyncMock()
        s3.get_object = AsyncMock(return_value={"Body": stream})

        dest = tmp_path / "empty.bin"
        await download_to_path(s3, bucket="bkt", key="k", path=str(dest))
        assert dest.read_bytes() == b""
