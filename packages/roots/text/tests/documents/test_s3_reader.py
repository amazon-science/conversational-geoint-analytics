"""Tests for the streaming S3 object reader used by synchronous analysis."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from fangorn.roots.text.documents.clients.s3 import (
    ObjectTooLargeError,
    read_object_bytes,
)


def _mock_body(chunks: list[bytes]):
    """Build a get_object Body whose iter_chunks yields the given chunks."""

    async def iter_chunks(_size):
        for chunk in chunks:
            yield chunk

    body = AsyncMock()
    body.iter_chunks = iter_chunks
    return body


def _patch_s3(get_object_response: dict):
    s3 = AsyncMock()
    s3.get_object = AsyncMock(return_value=get_object_response)

    @asynccontextmanager
    async def _fake_aws_client(service, **kwargs):
        assert service == "s3"
        yield s3

    return patch(
        "fangorn.heartwood.aws.workspace_credentials.aws_client", _fake_aws_client
    ), s3


class TestReadObjectBytes:
    async def test_streams_chunks_to_bytes(self):
        patcher, s3 = _patch_s3({
            "ContentLength": 10,
            "Body": _mock_body([b"hello", b"world"]),
        })
        with patcher:
            data = await read_object_bytes(
                "us-east-1",
                "bucket",
                "key.pdf",
                workspace_id="ws-0123456789ab",
                max_bytes=100,
                chunk_bytes=1024,
            )

        assert data == b"helloworld"
        s3.get_object.assert_awaited_once_with(Bucket="bucket", Key="key.pdf")

    async def test_content_length_over_cap_fails_before_streaming(self):
        patcher, _ = _patch_s3({"ContentLength": 101, "Body": _mock_body([b"x" * 101])})
        with patcher:
            with pytest.raises(ObjectTooLargeError):
                await read_object_bytes(
                    "us-east-1",
                    "bucket",
                    "key.pdf",
                    workspace_id="ws-0123456789ab",
                    max_bytes=100,
                    chunk_bytes=1024,
                )

    async def test_streamed_bytes_over_cap_fail(self):
        """The cap holds even when ContentLength is absent or lies."""
        patcher, _ = _patch_s3({"Body": _mock_body([b"x" * 60, b"x" * 60])})
        with patcher:
            with pytest.raises(ObjectTooLargeError):
                await read_object_bytes(
                    "us-east-1",
                    "bucket",
                    "key.pdf",
                    workspace_id="ws-0123456789ab",
                    max_bytes=100,
                    chunk_bytes=1024,
                )

    async def test_chunk_size_is_the_caller_s(self):
        """chunk_bytes reaches iter_chunks verbatim.

        It is config-driven (ROOTS_TEXT_ANALYSIS_READ_CHUNK_BYTES), so a
        default silently substituted here would make that setting inert.
        """
        seen: list[int] = []

        async def iter_chunks(size):
            seen.append(size)
            yield b"abcd"

        body = AsyncMock()
        body.iter_chunks = iter_chunks
        patcher, _ = _patch_s3({"ContentLength": 4, "Body": body})

        with patcher:
            data = await read_object_bytes(
                "us-east-1",
                "bucket",
                "key.pdf",
                workspace_id="ws-0123456789ab",
                max_bytes=100,
                chunk_bytes=4096,
            )

        assert data == b"abcd"
        assert seen == [4096]
