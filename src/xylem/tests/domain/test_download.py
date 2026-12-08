"""Tests for the presigned-download domain service.

The service is the only thing in Xylem that mints a credential, so its refusals
carry as much weight as its success path: each one either prevents a URL for the
wrong object or prevents one being minted for an object that cannot be served.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.enums import DataStructure, TableFormat
from fangorn.xylem.domain.exceptions import (
    ObjectExpiredException,
    ObjectLocationDeniedException,
    ObjectNotDownloadableException,
    ObjectNotFoundException,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.download import DownloadUrlService

SIGNED = "https://s3.amazonaws.com/b/k?X-Amz-Signature=deadbeef"


@pytest.fixture
def handler():
    handler = MagicMock()
    handler.bucket = "fangorn-datastore"
    handler.prefix = "xylem"
    handler.exists = AsyncMock(return_value=True)
    handler.generate_presigned_get_url = AsyncMock(
        return_value=(SIGNED, "Harvested_COG.tiff")
    )
    return handler


@pytest.fixture
def blob_meta():
    return WorkspaceObjectMeta(
        id="cog-1",
        workspace_id="ws-workspace-1",
        structure=DataStructure.BLOB,
        source="roots-geospatial-stac",
        title="Harvested COG",
        location="s3://fangorn-datastore/xylem/ws-workspace-1/roots-geospatial-stac/cog-1.tiff",
        mime_type="image/tiff",
        size=4096,
    )


class TestMint:
    @pytest.mark.asyncio
    async def test_signs_and_reports_its_own_expiry(self, handler, blob_meta):
        service = DownloadUrlService(handler=handler, ttl_seconds=120)

        minted = await service.mint("cog-1", blob_meta)

        assert minted.url == SIGNED
        assert minted.filename == "Harvested_COG.tiff"
        assert minted.expires_in == 120
        _, kwargs = handler.generate_presigned_get_url.call_args
        assert kwargs["expires_in"] == 120

    @pytest.mark.asyncio
    async def test_configured_ttl_reaches_the_signature(self, handler, blob_meta):
        """The TTL is a config value, so a non-default one must not be silently
        replaced by the storage layer's own default."""
        service = DownloadUrlService(handler=handler, ttl_seconds=60)

        await service.mint("cog-1", blob_meta)

        _, kwargs = handler.generate_presigned_get_url.call_args
        assert kwargs["expires_in"] == 60

    @pytest.mark.asyncio
    async def test_per_call_override_wins_over_the_configured_ttl(
        self, handler, blob_meta
    ):
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        minted = await service.mint("cog-1", blob_meta, expires_in=30)

        assert minted.expires_in == 30

    @pytest.mark.asyncio
    async def test_filename_offers_title_plus_stored_extension(
        self, handler, blob_meta
    ):
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        await service.mint("cog-1", blob_meta)

        _, kwargs = handler.generate_presigned_get_url.call_args
        assert kwargs["filename"] == "Harvested COG.tiff"

    @pytest.mark.asyncio
    async def test_title_already_carrying_the_extension_is_not_doubled(
        self, handler, blob_meta
    ):
        blob_meta.title = "cog-1.tiff"
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        await service.mint("cog-1", blob_meta)

        _, kwargs = handler.generate_presigned_get_url.call_args
        assert kwargs["filename"] == "cog-1.tiff"

    @pytest.mark.asyncio
    async def test_untitled_object_defers_to_the_storage_layer(
        self, handler, blob_meta
    ):
        """None, not "", so the handler falls back to the key's basename."""
        blob_meta.title = "   "
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        await service.mint("cog-1", blob_meta)

        _, kwargs = handler.generate_presigned_get_url.call_args
        assert kwargs["filename"] is None


class TestRefusals:
    @pytest.mark.asyncio
    async def test_iceberg_table_is_refused(self, handler, blob_meta):
        blob_meta.structure = DataStructure.STRUCTURED
        blob_meta.table_format = TableFormat.ICEBERG
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        with pytest.raises(ObjectNotDownloadableException, match="Iceberg"):
            await service.mint("cog-1", blob_meta)
        handler.generate_presigned_get_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_blob_inheriting_the_iceberg_format_default_is_still_signed(
        self, handler, blob_meta
    ):
        """``table_format`` defaults to ICEBERG on the shared metadata model, so
        a BLOB that never had it cleared claims to be a table. Refusing on the
        format alone would block every such blob — which is most of them."""
        assert blob_meta.table_format is TableFormat.ICEBERG, (
            "fixture no longer exercises the inherited default"
        )
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        minted = await service.mint("cog-1", blob_meta)

        assert minted.url == SIGNED

    @pytest.mark.asyncio
    async def test_single_parquet_is_signed(self, handler, blob_meta):
        """The refusal is keyed on storage layout, not on structure: a single
        parquet has one object to sign, so there is no reason to refuse it."""
        blob_meta.structure = DataStructure.STRUCTURED
        blob_meta.table_format = TableFormat.PARQUET
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        minted = await service.mint("cog-1", blob_meta)

        assert minted.url == SIGNED

    @pytest.mark.asyncio
    async def test_expired_data_is_refused(self, handler, blob_meta):
        blob_meta.data_expired = True
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        with pytest.raises(ObjectExpiredException):
            await service.mint("cog-1", blob_meta)
        handler.generate_presigned_get_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_object_without_location_is_refused(self, handler, blob_meta):
        blob_meta.location = None
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        with pytest.raises(ObjectNotFoundException):
            await service.mint("cog-1", blob_meta)
        handler.generate_presigned_get_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_catalogued_but_absent_bytes_are_refused(self, handler, blob_meta):
        """A signed URL for a missing key would fail as S3 XML in the browser."""
        handler.exists = AsyncMock(return_value=False)
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        with pytest.raises(ObjectNotFoundException, match="not in storage"):
            await service.mint("cog-1", blob_meta)
        handler.generate_presigned_get_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_location_outside_owning_workspace_is_refused(
        self, handler, blob_meta
    ):
        """Defense-in-depth: this is the step that mints a credential, so a
        location that escapes its workspace is refused even though the caller's
        access decision already passed."""
        blob_meta.location = "s3://fangorn-datastore/xylem/other-ws/x/cog-1.tiff"
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        with pytest.raises(ObjectLocationDeniedException):
            await service.mint("cog-1", blob_meta)
        handler.generate_presigned_get_url.assert_not_called()

    @pytest.mark.asyncio
    async def test_wrong_bucket_is_refused(self, handler, blob_meta):
        blob_meta.location = "s3://someone-elses-bucket/ws-workspace-1/x/cog-1.tiff"
        service = DownloadUrlService(handler=handler, ttl_seconds=900)

        with pytest.raises(ObjectLocationDeniedException):
            await service.mint("cog-1", blob_meta)
        handler.generate_presigned_get_url.assert_not_called()
