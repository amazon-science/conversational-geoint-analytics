"""Tests for the presigned-upload domain service.

The mirror of ``test_download.py``, over the WorkspaceObject lifecycle: presign
opens a PENDING object, complete closes it. The refusals carry the weight — each
one stops a client overwriting a catalogued object's metadata, or closing an
object that is not a pending upload.

Driven through a **real** ``ObjectCatalogueService`` over a mocked metadata
port, because the object lifecycle is the catalogue's and the point of these
tests is that upload uses it rather than reaching around it. The port's
``atomic_update`` honours the real contract: the mutator sees a copy of the
locked row, and if it raises the stored row is left exactly as it was. Without
that the race and refusal tests would pass against a store that never rolls
anything back.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.models import WorkspaceRef
from fangorn.xylem.domain.exceptions import (
    ObjectNotFoundException,
    UploadNotCompletableException,
    UploadNotReceivedException,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService
from fangorn.xylem.domain.services.upload import (
    USER_UPLOAD_SOURCE,
    PresignedUpload,
    UploadService,
)

SIGNED = "https://s3.amazonaws.com/b/k?X-Amz-Signature=deadbeef"
BUCKET = "fangorn-datastore"
WS = "workspace-1"
TTL = 3600
GRACE = 900


def _key_for(meta) -> str:
    return f"xylem/{meta.workspace_id}/{meta.source}/{meta.id}.tiff"


@pytest.fixture
def rows() -> dict:
    """The store's contents, keyed ``(workspace_id, dataset_id)``."""
    return {}


@pytest.fixture
def handler():
    handler = MagicMock()
    handler.bucket = BUCKET
    handler.get_location = MagicMock(
        side_effect=lambda meta: f"s3://{BUCKET}/{_key_for(meta)}"
    )
    handler.generate_presigned_put_url = AsyncMock(
        side_effect=lambda dataset, **_: (SIGNED, _key_for(dataset))
    )
    handler.content_length = AsyncMock(return_value=4096)
    return handler


@pytest.fixture
def metadata(rows):
    async def put(workspace_id, meta):
        rows[(workspace_id, meta.id)] = meta.model_copy(deep=True)

    async def get(workspace_id, dataset_id):
        row = rows.get((workspace_id, dataset_id))
        return row.model_copy(deep=True) if row else None

    async def atomic(workspace_id, dataset_id, mutate):
        row = rows.get((workspace_id, dataset_id))
        if row is None:
            return None
        updated = await mutate(row.model_copy(deep=True))
        rows[(workspace_id, dataset_id)] = updated
        return updated

    store = MagicMock()
    store.put_dataset = AsyncMock(side_effect=put)
    store.get_dataset = AsyncMock(side_effect=get)
    store.atomic_update = AsyncMock(side_effect=atomic)
    return store


@pytest.fixture
def catalogue(handler, metadata):
    return ObjectCatalogueService(handler=handler, metadata_store=metadata)


@pytest.fixture
def service(handler, catalogue):
    return UploadService(
        handler=handler, catalogue=catalogue, ttl_seconds=TTL, grace_seconds=GRACE
    )


async def _presign(service, **overrides) -> PresignedUpload:
    kwargs = {
        "workspace_id": WS,
        "title": "Scene",
        "mime_type": "image/tiff",
        "structure": DataStructure.BLOB,
    }
    kwargs.update(overrides)
    return await service.presign(**kwargs)


def _stored(rows, object_id: str, workspace_id: str = WS) -> WorkspaceObjectMeta:
    return rows[(workspace_id, object_id)]


def _catalogued(rows, **fields) -> WorkspaceObjectMeta:
    """Put a row straight into the store, as another writer would have."""
    meta = WorkspaceObjectMeta(
        workspace_id=WS,
        structure=DataStructure.BLOB,
        mime_type="image/tiff",
        location=f"s3://{BUCKET}/xylem/{WS}/x.tiff",
        **fields,
    )
    rows[(WS, meta.id)] = meta
    return meta


class TestPresign:
    @pytest.mark.asyncio
    async def test_creates_a_pending_upload_row(self, service, rows):
        minted = await _presign(service)

        row = _stored(rows, minted.ref.id)
        assert row.status == DatasetStatus.PENDING
        assert row.workspace_id == WS
        assert row.title == "Scene"
        assert row.mime_type == "image/tiff"
        assert row.size == 0

    @pytest.mark.asyncio
    async def test_provenance_is_fixed_server_side(self, service, rows):
        """``source`` is a key segment and the marker complete trusts, so it is
        never a caller's choice — presign does not even accept it."""
        minted = await _presign(service)

        assert _stored(rows, minted.ref.id).source == USER_UPLOAD_SOURCE

    @pytest.mark.asyncio
    async def test_stores_the_location_it_signs(self, service, handler, rows):
        """One derivation: the key the bytes land under is the key the row
        points at, because the signer is handed the row's own location."""
        minted = await _presign(service)

        row = _stored(rows, minted.ref.id)
        signed_for = handler.generate_presigned_put_url.call_args.kwargs["dataset"]
        assert signed_for.location == row.location
        assert row.location == f"s3://{BUCKET}/{minted.key}"

    @pytest.mark.asyncio
    async def test_signs_with_the_configured_ttl(self, service, handler):
        before = datetime.now(UTC)

        minted = await _presign(service)

        kwargs = handler.generate_presigned_put_url.call_args.kwargs
        assert kwargs["expires_in"] == TTL
        assert minted.expires_in == TTL
        assert (minted.expires_at - before).total_seconds() == pytest.approx(TTL, abs=5)

    @pytest.mark.asyncio
    async def test_binds_the_declared_mime_type(self, service, handler):
        await _presign(service, mime_type="application/pdf")

        kwargs = handler.generate_presigned_put_url.call_args.kwargs
        assert kwargs["content_type"] == "application/pdf"

    @pytest.mark.asyncio
    async def test_returns_a_ref_to_the_pending_object(self, service):
        minted = await _presign(service)

        assert isinstance(minted.ref, WorkspaceRef)
        assert minted.ref.id.startswith("upload-")
        assert minted.ref.structure is DataStructure.BLOB
        # The storage path travels as s3_key on the presign response only; a
        # ref never carries one.
        assert "location" not in minted.ref.model_dump()

    @pytest.mark.asyncio
    async def test_a_signing_failure_leaves_an_inert_pending_object(
        self, service, handler, rows
    ):
        """The object is opened before the URL is signed, so a signing failure
        leaves it PENDING — never COMPLETE, so nothing reads an object with no
        bytes — and with no URL that could ever fill it."""
        handler.generate_presigned_put_url = AsyncMock(
            side_effect=RuntimeError("no credentials")
        )

        with pytest.raises(RuntimeError):
            await _presign(service)

        (stranded,) = rows.values()
        assert stranded.status == DatasetStatus.PENDING

    @pytest.mark.asyncio
    async def test_structured_uploads_are_parquet(self, service, rows):
        minted = await _presign(service, structure=DataStructure.STRUCTURED)

        assert _stored(rows, minted.ref.id).table_format is TableFormat.PARQUET
        assert minted.ref.table_format is TableFormat.PARQUET

    @pytest.mark.parametrize(
        "structure", [DataStructure.UNSTRUCTURED, DataStructure.BLOB]
    )
    @pytest.mark.asyncio
    async def test_non_structured_uploads_carry_no_table_format(
        self, service, rows, structure
    ):
        # WorkspaceObjectMeta.table_format defaults to ICEBERG, so this is the
        # value an upload would carry if presign did not set it.
        minted = await _presign(service, structure=structure)

        assert _stored(rows, minted.ref.id).table_format is None


class TestComplete:
    @pytest.mark.asyncio
    async def test_transitions_pending_to_complete(self, service, rows):
        minted = await _presign(service)

        ref = await service.complete(workspace_id=WS, object_id=minted.ref.id)

        row = _stored(rows, minted.ref.id)
        assert row.status == DatasetStatus.COMPLETE
        assert row.progress == 1.0
        assert ref.id == minted.ref.id

    @pytest.mark.asyncio
    async def test_records_the_size_storage_reports(self, service, handler, rows):
        """The request carries no size any more; the only honest source is the
        HEAD that also proves the bytes arrived."""
        handler.content_length = AsyncMock(return_value=123_456)
        minted = await _presign(service)

        ref = await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert _stored(rows, minted.ref.id).size == 123_456
        assert ref.size == 123_456

    @pytest.mark.asyncio
    async def test_keeps_everything_declared_at_presign(self, service, rows):
        """Declared once at presign, and still there after complete — which
        takes only the id, so nothing on this path could re-supply it."""
        minted = await _presign(
            service,
            title="Harbour",
            description="survey",
            mime_type="text/x-python",
            structure=DataStructure.UNSTRUCTURED,
            language="python",
        )

        await service.complete(workspace_id=WS, object_id=minted.ref.id)

        row = _stored(rows, minted.ref.id)
        assert row.title == "Harbour"
        assert row.description == "survey"
        assert row.language == "python"
        assert row.source == USER_UPLOAD_SOURCE

    @pytest.mark.asyncio
    async def test_heads_the_stored_location(self, service, handler, rows):
        minted = await _presign(service)

        await service.complete(workspace_id=WS, object_id=minted.ref.id)

        headed = handler.content_length.call_args.args[0]
        assert headed.location == _stored(rows, minted.ref.id).location

    @pytest.mark.asyncio
    async def test_an_unknown_id_is_not_found(self, service):
        with pytest.raises(ObjectNotFoundException):
            await service.complete(workspace_id=WS, object_id="upload-nope")

    @pytest.mark.asyncio
    async def test_another_workspaces_upload_is_not_found(self, service, rows):
        """Scoped by the caller's workspace, and indistinguishable from absent —
        a 409 here would confirm the id exists elsewhere."""
        minted = await _presign(service, workspace_id="workspace-other")

        with pytest.raises(ObjectNotFoundException):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

        row = _stored(rows, minted.ref.id, workspace_id="workspace-other")
        assert row.status == DatasetStatus.PENDING

    @pytest.mark.asyncio
    async def test_refuses_an_object_that_is_not_an_upload(self, service, rows):
        """Completing another producer's object is refused, and its row —
        dimensions, provenance, schema — is left exactly as it was."""
        existing = _catalogued(
            rows,
            id="esri-result-1",
            source="roots-geospatial-esri",
            status=DatasetStatus.PENDING,
            description="features with provenance",
        )
        before = existing.model_dump()

        with pytest.raises(UploadNotCompletableException, match="not an upload"):
            await service.complete(workspace_id=WS, object_id="esri-result-1")

        assert _stored(rows, "esri-result-1").model_dump() == before

    @pytest.mark.asyncio
    async def test_completing_twice_is_refused(self, service, handler, rows):
        minted = await _presign(service)
        await service.complete(workspace_id=WS, object_id=minted.ref.id)
        after_first = _stored(rows, minted.ref.id).model_dump()
        handler.content_length = AsyncMock(return_value=1)

        with pytest.raises(UploadNotCompletableException, match="complete"):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert _stored(rows, minted.ref.id).model_dump() == after_first

    @pytest.mark.asyncio
    async def test_an_expired_upload_cannot_be_completed(self, service, rows):
        minted = await _presign(service)
        _stored(rows, minted.ref.id).status = DatasetStatus.EXPIRED

        with pytest.raises(UploadNotCompletableException, match="expired"):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

    @pytest.mark.asyncio
    async def test_the_deadline_is_enforced_by_the_clock(self, service, rows):
        """Whether a late complete succeeds depends only on the clock: nothing
        needs to have moved the object to EXPIRED first."""
        minted = await _presign(service)
        stale = datetime.now(UTC) - timedelta(seconds=TTL + GRACE + 60)
        _stored(rows, minted.ref.id).created_at = stale.strftime("%Y-%m-%dT%H:%M:%SZ")

        with pytest.raises(UploadNotCompletableException, match="expired"):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert _stored(rows, minted.ref.id).status == DatasetStatus.PENDING

    @pytest.mark.asyncio
    async def test_a_completion_inside_the_grace_period_succeeds(self, service, rows):
        """S3 checks URL expiry when a PUT starts, so a big upload begun just
        before expiry lands after it — and must still be completable."""
        minted = await _presign(service)
        late = datetime.now(UTC) - timedelta(seconds=TTL + GRACE // 2)
        _stored(rows, minted.ref.id).created_at = late.strftime("%Y-%m-%dT%H:%M:%SZ")

        await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert _stored(rows, minted.ref.id).status == DatasetStatus.COMPLETE

    @pytest.mark.asyncio
    async def test_missing_bytes_leave_the_upload_pending(self, service, handler, rows):
        """Not-yet-uploaded is recoverable: the row stays PENDING so the client
        can PUT and retry, and the message says so."""
        handler.content_length = AsyncMock(return_value=None)
        minted = await _presign(service)

        with pytest.raises(UploadNotReceivedException, match="PUT the file"):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert _stored(rows, minted.ref.id).status == DatasetStatus.PENDING

    @pytest.mark.asyncio
    async def test_the_state_is_rechecked_under_the_lock(self, service, handler, rows):
        """A concurrent completion that lands between the unlocked read and the
        lock must win cleanly — not be overwritten by the slower one."""
        minted = await _presign(service)

        async def _someone_else_completes_meanwhile(meta):
            row = _stored(rows, minted.ref.id)
            row.status = DatasetStatus.COMPLETE
            row.size = 999
            return 4096

        handler.content_length = AsyncMock(
            side_effect=_someone_else_completes_meanwhile
        )

        with pytest.raises(UploadNotCompletableException):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert _stored(rows, minted.ref.id).size == 999

    @pytest.mark.asyncio
    async def test_a_row_deleted_meanwhile_is_not_found(self, service, handler, rows):
        minted = await _presign(service)

        async def _deleted_meanwhile(meta):
            del rows[(WS, minted.ref.id)]
            return 4096

        handler.content_length = AsyncMock(side_effect=_deleted_meanwhile)

        with pytest.raises(ObjectNotFoundException):
            await service.complete(workspace_id=WS, object_id=minted.ref.id)

    @pytest.mark.asyncio
    async def test_the_returned_ref_carries_no_location(self, service):
        minted = await _presign(service)

        ref = await service.complete(workspace_id=WS, object_id=minted.ref.id)

        assert "location" not in ref.model_dump()


class TestTableFormatFor:
    def test_structured_is_parquet(self):
        assert UploadService.table_format_for(DataStructure.STRUCTURED) is (
            TableFormat.PARQUET
        )

    @pytest.mark.parametrize(
        "structure", [DataStructure.UNSTRUCTURED, DataStructure.BLOB]
    )
    def test_non_structured_carries_none(self, structure):
        assert UploadService.table_format_for(structure) is None
