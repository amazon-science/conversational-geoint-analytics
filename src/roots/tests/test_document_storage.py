"""Tests for the shared DocumentStorage service."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from fangorn.heartwood.models import Dimensions, SpatialInfo
from fangorn.roots.core.storage import DocumentStorage
from fangorn.roots.core.storage.document import _extension_for_mime


class TestExtensionForMime:
    """Test MIME type to extension mapping."""

    def test_markdown(self):
        assert _extension_for_mime("text/markdown") == ".md"

    def test_html(self):
        assert _extension_for_mime("text/html") == ".html"

    def test_plain_text(self):
        assert _extension_for_mime("text/plain") == ".txt"

    def test_svg(self):
        assert _extension_for_mime("image/svg+xml") == ".svg"

    def test_unknown_returns_bin(self):
        assert _extension_for_mime("application/x-unknown") == ".bin"


class TestDocumentStorageLocation:
    """Test S3 URI generation."""

    def test_output_location(self):
        storage = DocumentStorage(bucket="my-bucket", prefix="xylem")
        loc = storage.get_output_location("ws-1", "art-1", "text/markdown")
        assert loc == "s3://my-bucket/xylem/ws-1/roots-platform-artifacts/art-1.md"

    def test_output_location_html(self):
        storage = DocumentStorage(bucket="my-bucket", prefix="data")
        loc = storage.get_output_location("ws-2", "art-2", "text/html")
        assert loc == "s3://my-bucket/data/ws-2/roots-platform-artifacts/art-2.html"

    def test_custom_source_name(self):
        storage = DocumentStorage(bucket="b", prefix="p", source_name="custom")
        loc = storage.get_output_location("ws-a", "id", "text/plain")
        assert "custom" in loc

    def test_parse_s3_uri(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        bucket, key = storage._parse_s3_uri("s3://my-bucket/some/key.md")
        assert bucket == "my-bucket"
        assert key == "some/key.md"

    def test_parse_invalid_uri_raises(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        with pytest.raises(ValueError, match="Invalid S3 URI"):
            storage._parse_s3_uri("http://not-s3/key")


class TestDocumentStorageIO:
    """Test S3 read/write/delete operations."""

    @pytest.mark.asyncio
    async def test_write_content(self):
        storage = DocumentStorage(bucket="b", prefix="p")

        mock_s3 = AsyncMock()
        mock_client_cm = AsyncMock()
        mock_client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
        mock_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.core.storage.document.aws_client",
            return_value=mock_client_cm,
        ):
            size = await storage.write_content(
                "hello world",
                "s3://b/p/ws-a/roots-platform-artifacts/test.md",
                "text/markdown",
                "ws-a",
            )

        assert size == len("hello world".encode("utf-8"))
        mock_s3.put_object.assert_called_once()
        call_kwargs = mock_s3.put_object.call_args[1]
        assert call_kwargs["ContentType"] == "text/markdown"

    @pytest.mark.asyncio
    async def test_read_content(self):
        storage = DocumentStorage(bucket="b", prefix="p")

        mock_body = AsyncMock()
        mock_body.read = AsyncMock(return_value=b"hello world")
        mock_s3 = AsyncMock()
        mock_s3.get_object = AsyncMock(return_value={"Body": mock_body})
        mock_client_cm = AsyncMock()
        mock_client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
        mock_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.heartwood.aws.workspace_credentials.aws_client",
            return_value=mock_client_cm,
        ):
            content = await storage.read_content(
                "s3://b/p/ws-a/roots-platform-artifacts/test.md", "ws-a"
            )

        assert content == "hello world"

    @pytest.mark.asyncio
    async def test_delete_content(self):
        storage = DocumentStorage(bucket="b", prefix="p")

        mock_s3 = AsyncMock()
        mock_client_cm = AsyncMock()
        mock_client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
        mock_client_cm.__aexit__ = AsyncMock(return_value=False)

        with patch(
            "fangorn.roots.core.storage.document.aws_client",
            return_value=mock_client_cm,
        ):
            await storage.delete_content(
                "s3://b/p/ws-a/roots-platform-artifacts/test.md", "ws-a"
            )

        mock_s3.delete_object.assert_called_once()


class TestDocumentStorageWorkspacePrefix:
    """Reads, writes and deletes stay under the workspace's own prefix."""

    @pytest.mark.parametrize(
        "location",
        [
            # another workspace
            "s3://b/p/ws-other/roots-platform-artifacts/a.md",
            # another server's documents in the same workspace
            "s3://b/p/ws-a/roots-geospatial-geoprocessing/a.svg",
            # a dataset outside the documents tree
            "s3://b/p/ws-a/roots-platform-analytics/tc-1.parquet",
            # another bucket
            "s3://other/p/ws-a/roots-platform-artifacts/a.md",
            # a workspace whose id merely starts with the caller's
            "s3://b/p/ws2/roots-platform-artifacts/a.md",
            # the prefix itself, and a dot-segment escape
            "s3://b/p/ws-a/roots-platform-artifacts/",
            "s3://b/p/ws-a/roots-platform-artifacts/../../ws-other/roots-platform-artifacts/a.md",
            "",
        ],
    )
    @pytest.mark.parametrize("op", ["read", "write", "delete"])
    @pytest.mark.asyncio
    async def test_refuses_outside_prefix(self, location, op):
        storage = DocumentStorage(bucket="b", prefix="p")
        mock_s3 = AsyncMock()
        mock_client_cm = AsyncMock()
        mock_client_cm.__aenter__ = AsyncMock(return_value=mock_s3)
        mock_client_cm.__aexit__ = AsyncMock(return_value=False)

        with (
            patch(
                "fangorn.roots.core.storage.document.aws_client",
                return_value=mock_client_cm,
            ),
            pytest.raises(ValueError, match="outside workspace"),
        ):
            if op == "read":
                await storage.read_content(location, "ws-a")
            elif op == "write":
                await storage.write_content("x", location, "text/markdown", "ws-a")
            else:
                await storage.delete_content(location, "ws-a")

        assert mock_s3.method_calls == []

    def test_generated_location_is_inside_prefix(self):
        storage = DocumentStorage(bucket="b", prefix="p")
        loc = storage.get_output_location("ws-a", "art-1", "text/markdown")
        assert storage.is_workspace_location(loc, "ws-a")
        assert not storage.is_workspace_location(loc, "ws-other")

    @pytest.mark.parametrize("workspace_id", ["", "ws/roots-platform-artifacts"])
    def test_rejects_malformed_workspace_id(self, workspace_id):
        storage = DocumentStorage(bucket="b", prefix="p")
        assert not storage.is_workspace_location(
            "s3://b/p/ws-a/roots-platform-artifacts/roots-platform-artifacts/a.md",
            workspace_id,
        )


class TestDocumentStoragePersistAndRespond:
    """Test the persist_and_respond method."""

    @pytest.mark.asyncio
    async def test_returns_mcp_response(self):
        storage = DocumentStorage(bucket="b", prefix="p")

        with patch.object(
            storage, "write_content", new_callable=AsyncMock, return_value=42
        ):
            result = await storage.persist_and_respond(
                workspace_id="ws-1",
                artifact_id="art-1",
                title="Test Report",
                content="# Hello",
                description="A test artifact",
                summary="Created test report",
                mime_type="text/markdown",
                language=None,
            )

        assert len(result) == 2
        # First element: summary for assistant
        assert result[0].text == "Created test report"
        # Second element: JSON metadata with dataset label
        assert "art-1" in result[1].text
        assert "unstructured" in result[1].text

    @pytest.mark.asyncio
    async def test_carries_dimensions_onto_the_workspace_object(self):
        """A rendered map declares its spatial coverage like any other object.

        Without this, an image workspace object would be catalogued with no
        geographic extent and could not be correlated on the spatial axis.
        """
        storage = DocumentStorage(
            bucket="b", prefix="p", source_name="roots-geospatial-geoprocessing"
        )
        dimensions = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:4326",
                extent=[-1.0, 50.0, 1.0, 52.0],
            )
        )

        with patch.object(
            storage, "write_content", new_callable=AsyncMock, return_value=42
        ):
            result = await storage.persist_and_respond(
                workspace_id="ws-1",
                artifact_id="map-1",
                title="Boundaries",
                content="<svg xmlns='http://www.w3.org/2000/svg'/>",
                description="Rendered boundary imagery",
                summary="Rendered an SVG",
                mime_type="image/svg+xml",
                dimensions=dimensions,
            )

        metadata = json.loads(result[1].text)
        assert metadata["mime_type"] == "image/svg+xml"
        assert metadata["dimensions"]["spatial"]["crs"] == "EPSG:4326"
        assert metadata["dimensions"]["spatial"]["extent"] == [-1.0, 50.0, 1.0, 52.0]
