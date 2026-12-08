"""Handler-level unit tests for the DownloadAsset tool.

Exercises href resolution, mime propagation, extent inheritance, explicit
lineage, and the error branches — missing asset, absent href, item not found,
oversized blob, and transport failure — by mocking the tool context
(StacClient, storage, config).

The oversized and transport cases assert the handler's *error mapping*
(``BlobTooLargeError`` → ``INVOCATION_ERROR``, ``httpx.HTTPError`` →
``SERVER_UNREACHABLE``), which the storage-level tests in
``tests/common/test_storage_persist_blob.py`` do not cover.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp.errors import raise_tool_error
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core.storage import BlobTooLargeError

_STAC_TEST_ENVS = {
    "ROOTS_STAC_S3_BUCKET": "test-bucket",
    "ROOTS_STAC_WARDEN_URL": "http://test-warden",
    "ROOTS_STAC_CATALOG_URL": "http://test-catalog",
}
for k, v in _STAC_TEST_ENVS.items():
    os.environ.setdefault(k, v)

from fangorn.roots.geospatial.stac.tools.download import register_download_tool  # noqa: E402


def _get_handler():
    """Register DownloadAsset on the app and return its handler function."""
    from fangorn.roots.geospatial.stac.app import app

    register_download_tool(app)
    for tool in app._tool_manager._tools.values():
        if tool.name == "DownloadAsset":
            return tool.fn
    raise RuntimeError("DownloadAsset not found after registration")


def _sample_item(assets: dict, bbox=None):
    return {
        "id": "item-1",
        "collection": "sentinel-2-l2a",
        "bbox": bbox if bbox is not None else [-1.0, 50.0, 0.0, 51.0],
        "assets": assets,
    }


class _FakeContext:
    """Stand-in for StacToolContext with the surface the handler touches."""

    def __init__(self, stac, storage, max_download_bytes=1024):
        self.stac = stac
        self.storage = storage
        self.config = MagicMock(max_download_bytes=max_download_bytes)
        self.workspace_id = "ws-123"
        self.tool_call_id = "tc-blob-1"

    def log_context(self):
        return {}

    def raise_error(self, message, error_code):
        raise_tool_error(message, error_code)


def _patch_tool_scope(tc):
    """Patch fangorn.roots.geospatial.stac.app.tool_scope to yield the given fake context."""

    @asynccontextmanager
    async def _scope(_ctx):
        yield tc

    return patch("fangorn.roots.geospatial.stac.app.tool_scope", _scope)


def _stream_asset_cm(chunks, mime, length):
    """Build a fake stream_asset async context manager."""

    async def _iter():
        for c in chunks:
            yield c

    @asynccontextmanager
    async def _cm(_href, **_kwargs):
        yield (_iter(), mime, length)

    return _cm


class TestDownloadAsset:
    @pytest.mark.asyncio
    async def test_happy_path_persists_blob_with_extent_and_lineage(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "visual": {"href": "https://s3/scene/visual.tif", "type": "image/tiff"}
            })
        )
        stac.stream_asset = _stream_asset_cm([b"abc", b"def"], "image/tiff", 6)

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        # persist_blob echoes back the object it was handed so we can assert on it.
        captured = {}

        async def _persist_blob(ctx, chunks, obj, summary, **kwargs):
            captured["obj"] = obj
            captured["kwargs"] = kwargs
            return obj.to_mcp_response(summary)

        storage.persist_blob = AsyncMock(side_effect=_persist_blob)

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc):
            result = await handler(
                MagicMock(),
                collection_id="sentinel-2-l2a",
                item_id="item-1",
                asset_key="visual",
                output_title="Harvested visual",
                dataset_id="discovery-ds",
            )

        obj: WorkspaceObject = captured["obj"]
        assert obj.structure == DataStructure.BLOB
        assert obj.mime_type == "image/tiff"
        assert obj.dimensions.spatial.crs == "EPSG:4326"
        assert obj.dimensions.spatial.extent == [-1.0, 50.0, 0.0, 51.0]
        # Explicit lineage — the tool sets parent_ids itself rather than relying
        # on the gateway's extract_parent_ids.
        assert obj.provenance.parent_ids == ["discovery-ds"]
        assert captured["kwargs"]["mime_type"] == "image/tiff"
        assert captured["kwargs"]["max_bytes"] == 1024
        assert captured["kwargs"]["content_length"] == 6
        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_asset_mime_preferred_over_stream_mime(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "data": {"href": "https://s3/x.tif", "type": "image/tiff"}
            })
        )
        # Stream reports a different content-type; the asset's declared type wins.
        stac.stream_asset = _stream_asset_cm([b"x"], "application/octet-stream", 1)

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        captured = {}

        async def _persist_blob(ctx, chunks, obj, summary, **kwargs):
            captured["kwargs"] = kwargs
            return obj.to_mcp_response(summary)

        storage.persist_blob = AsyncMock(side_effect=_persist_blob)

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc):
            await handler(
                MagicMock(),
                collection_id="sentinel-2-l2a",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )
        assert captured["kwargs"]["mime_type"] == "image/tiff"

    @pytest.mark.asyncio
    async def test_stream_mime_fallback_when_asset_untyped(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({"data": {"href": "https://s3/x.bin"}})
        )
        stac.stream_asset = _stream_asset_cm([b"x"], "image/png", 1)

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        captured = {}

        async def _persist_blob(ctx, chunks, obj, summary, **kwargs):
            captured["kwargs"] = kwargs
            return obj.to_mcp_response(summary)

        storage.persist_blob = AsyncMock(side_effect=_persist_blob)

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )
        assert captured["kwargs"]["mime_type"] == "image/png"

    @pytest.mark.asyncio
    async def test_no_lineage_when_dataset_omitted(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "t": {"href": "https://s3/x", "type": "image/tiff"}
            })
        )
        stac.stream_asset = _stream_asset_cm([b"x"], "image/tiff", 1)

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        captured = {}

        async def _persist_blob(ctx, chunks, obj, summary, **kwargs):
            captured["obj"] = obj
            return obj.to_mcp_response(summary)

        storage.persist_blob = AsyncMock(side_effect=_persist_blob)

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="t",
                output_title="t",
                dataset_id=None,
            )
        assert captured["obj"].provenance.parent_ids == []

    @pytest.mark.asyncio
    async def test_missing_asset_key_errors(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({"visual": {"href": "https://s3/x"}})
        )
        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock()

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError, match="not found"):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="nope",
                output_title="t",
                dataset_id=None,
            )
        storage.persist_blob.assert_not_called()

    @pytest.mark.asyncio
    async def test_asset_without_href_errors(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({"visual": {"type": "image/tiff"}})
        )
        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock()

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError, match="no href"):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="visual",
                output_title="t",
                dataset_id=None,
            )

    @pytest.mark.asyncio
    async def test_item_not_found_errors(self):
        handler = _get_handler()
        stac = AsyncMock()
        request = httpx.Request("GET", "http://x")
        response = httpx.Response(404, request=request)
        stac.get_item = AsyncMock(
            side_effect=httpx.HTTPStatusError("404", request=request, response=response)
        )
        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="missing",
                asset_key="visual",
                output_title="t",
                dataset_id=None,
            )

    @pytest.mark.asyncio
    async def test_oversized_blob_maps_to_invocation_error(self):
        """The cap is this tool's safety feature, so the handler must translate
        storage's BlobTooLargeError into an agent-legible INVOCATION_ERROR
        rather than letting a raw storage exception escape as a 500-equivalent.
        """
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "big": {"href": "https://s3/big.tif", "type": "image/tiff"}
            })
        )
        stac.stream_asset = _stream_asset_cm([b"x"], "image/tiff", 999_999)

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock(
            side_effect=BlobTooLargeError(
                "Blob 999999 bytes exceeds the maximum download size of 1024 bytes."
            )
        )

        tc = _FakeContext(stac, storage, max_download_bytes=1024)
        with _patch_tool_scope(tc), pytest.raises(McpError) as exc:
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="big",
                output_title="t",
                dataset_id=None,
            )
        # The cap numbers must survive into the message the agent sees.
        assert "999999" in str(exc.value)
        assert "1024" in str(exc.value)
        assert ErrorCode.INVOCATION_ERROR.value in str(exc.value)

    @pytest.mark.asyncio
    async def test_transport_failure_maps_to_server_unreachable(self):
        """A mid-stream transport failure is an upstream problem, not a bad
        request — it must map to SERVER_UNREACHABLE and name the asset's host
        and path so the agent can tell "the catalog is down" from "you asked
        for the wrong thing"."""
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "data": {"href": "https://s3/x.tif", "type": "image/tiff"}
            })
        )

        @asynccontextmanager
        async def _failing_stream(_href, **_kwargs):
            raise httpx.ConnectError("connection reset")
            yield  # pragma: no cover - unreachable, satisfies the generator form

        stac.stream_asset = _failing_stream

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock()

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError) as exc:
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )
        assert ErrorCode.SERVER_UNREACHABLE.value in str(exc.value)
        assert "https://s3/x.tif" in str(exc.value)
        storage.persist_blob.assert_not_called()

    @pytest.mark.asyncio
    async def test_malformed_bbox_yields_no_dimensions(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item(
                {"t": {"href": "https://s3/x", "type": "image/tiff"}}, bbox=[1.0, 2.0]
            )
        )
        stac.stream_asset = _stream_asset_cm([b"x"], "image/tiff", 1)
        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        captured = {}

        async def _persist_blob(ctx, chunks, obj, summary, **kwargs):
            captured["obj"] = obj
            return obj.to_mcp_response(summary)

        storage.persist_blob = AsyncMock(side_effect=_persist_blob)

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="t",
                output_title="t",
                dataset_id=None,
            )
        assert captured["obj"].dimensions is None


class TestErrorMessageSanitization:
    """Tool errors reach the model transcript and the UI, so they must not
    carry credentials. STAC asset hrefs can be presigned — an expired one
    returns 403, which is exactly the case that produces an error message.
    """

    _PRESIGNED = (
        "https://bucket.s3.amazonaws.com/scene/B04.tif"
        "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
        "&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20240601%2Fus-east-1%2Fs3"
        "&X-Amz-Signature=deadbeefcafebabesecretsignaturevalue"
    )

    @pytest.mark.asyncio
    async def test_presigned_query_stripped_from_stream_error(self):
        """A 403 on a presigned asset must not leak the signature."""
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "data": {"href": self._PRESIGNED, "type": "image/tiff"}
            })
        )

        @asynccontextmanager
        async def _forbidden(_href, **_kwargs):
            request = httpx.Request("GET", self._PRESIGNED)
            raise httpx.HTTPStatusError(
                "forbidden",
                request=request,
                response=httpx.Response(403, request=request),
            )
            yield  # pragma: no cover - unreachable, satisfies generator form

        stac.stream_asset = _forbidden

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock()

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError) as exc:
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )

        message = str(exc.value)
        # The secrets must be absent...
        assert "X-Amz-Signature" not in message
        assert "deadbeefcafebabesecretsignaturevalue" not in message
        assert "X-Amz-Credential" not in message
        assert "AKIAIOSFODNN7EXAMPLE" not in message
        assert "?" not in message
        # ...but the message must still be diagnosable.
        assert "bucket.s3.amazonaws.com" in message
        assert "/scene/B04.tif" in message
        assert "403" in message
        assert ErrorCode.SERVER_UNREACHABLE.value in message

    @pytest.mark.asyncio
    async def test_userinfo_stripped_from_stream_error(self):
        """Credentials in the URL's userinfo are dropped too."""
        handler = _get_handler()
        href = "https://alice:s3cr3t@assets.example.com/x.tif"
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({"data": {"href": href, "type": "image/tiff"}})
        )

        @asynccontextmanager
        async def _failing(_href, **_kwargs):
            raise httpx.ConnectError("connection reset")
            yield  # pragma: no cover - unreachable, satisfies generator form

        stac.stream_asset = _failing

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock()

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError) as exc:
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )

        message = str(exc.value)
        assert "s3cr3t" not in message
        assert "alice" not in message
        assert "assets.example.com" in message

    @pytest.mark.asyncio
    async def test_get_item_error_does_not_echo_catalog_url(self):
        """The get_item 404 path is sanitized on the same rule."""
        handler = _get_handler()
        url = "https://stac.example.com/v1/collections/c/items/item-1?token=sk-secret"
        request = httpx.Request("GET", url)
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            side_effect=httpx.HTTPStatusError(
                "not found",
                request=request,
                response=httpx.Response(404, request=request),
            )
        )

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError) as exc:
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )

        message = str(exc.value)
        assert "sk-secret" not in message
        assert "404" in message
        assert ErrorCode.DATA_UNAVAILABLE.value in message

    @pytest.mark.asyncio
    async def test_blocked_asset_url_maps_to_invocation_error(self):
        """A refused asset URL is a validation failure, not a transport one."""
        from fangorn.roots.geospatial.stac.clients.stac import AssetUrlNotAllowed

        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "data": {"href": "http://169.254.169.254/latest/", "type": "image/tiff"}
            })
        )

        @asynccontextmanager
        async def _blocked(_href, **_kwargs):
            raise AssetUrlNotAllowed(
                "Asset URL host '169.254.169.254' resolves to a non-public or "
                "unresolvable address and will not be fetched."
            )
            yield  # pragma: no cover - unreachable, satisfies generator form

        stac.stream_asset = _blocked

        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        storage.persist_blob = AsyncMock()

        tc = _FakeContext(stac, storage)
        with _patch_tool_scope(tc), pytest.raises(McpError) as exc:
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="data",
                output_title="t",
                dataset_id=None,
            )

        message = str(exc.value)
        assert ErrorCode.INVOCATION_ERROR.value in message
        assert "non-public" in message
        storage.persist_blob.assert_not_called()


class TestDownloadAssetDefaults:
    @pytest.mark.asyncio
    async def test_output_title_defaults_to_item_and_asset(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_sample_item({
                "B04": {"href": "https://s3/b.tif", "type": "image/tiff"}
            })
        )
        stac.stream_asset = _stream_asset_cm([b"x"], "image/tiff", 1)
        storage = MagicMock()
        storage.source_name = "roots-geospatial-stac"
        captured = {}

        async def _persist_blob(ctx, chunks, obj, summary, **kwargs):
            captured["obj"] = obj
            return obj.to_mcp_response(summary)

        storage.persist_blob = AsyncMock(side_effect=_persist_blob)
        with _patch_tool_scope(_FakeContext(stac, storage)):
            await handler(
                MagicMock(),
                collection_id="c",
                item_id="item-1",
                asset_key="B04",
                output_title=None,
                dataset_id=None,
            )
        assert captured["obj"].title == "item-1 (B04)"
