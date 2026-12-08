"""Tests for ObjectCatalogueService and DiscoveryService."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.enums import (
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)
from fangorn.heartwood.models import (
    DatasetStatusUpdate,
    ObjectProvenance,
    ServerRegistration,
    ToolDefinition,
    ToolSearchResult,
    WorkspaceObject,
)
from fangorn.heartwood.models.annotation import Annotation
from fangorn.heartwood.models.gateway import TransportType
from fangorn.xylem.domain.exceptions import ObjectNotPendingException
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService
from fangorn.xylem.domain.services.discovery import DiscoveryService


@pytest.fixture
def handler():
    mock = AsyncMock()
    mock.put = AsyncMock()
    mock.get = AsyncMock()
    mock.delete = AsyncMock()
    mock.exists = AsyncMock(return_value=True)
    mock.get_location = MagicMock(return_value="s3://bucket/key")
    return mock


@pytest.fixture
def metadata_store():
    mock = AsyncMock()
    mock.list_datasets = AsyncMock(return_value=[])
    mock.get_dataset = AsyncMock(return_value=None)
    mock.put_dataset = AsyncMock()
    mock.delete_dataset = AsyncMock(return_value=True)
    mock.update_status = AsyncMock(return_value=True)
    mock.update_annotations = AsyncMock(return_value=None)
    mock.merge_annotations = AsyncMock(return_value=None)
    mock.atomic_update = AsyncMock(return_value=None)
    return mock


@pytest.fixture
def query_service():
    return AsyncMock()


@pytest.fixture
def service(handler, metadata_store, query_service):
    return ObjectCatalogueService(
        handler=handler,
        metadata_store=metadata_store,
        query_service=query_service,
    )


def _make_meta(
    dataset_id="ds-1",
    workspace_id="ws-1",
    status=DatasetStatus.COMPLETE,
    location="s3://bucket/data.parquet",
    table_format=TableFormat.PARQUET,
    **kwargs,
):
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id=workspace_id,
        source="test-source",
        structure=DataStructure.STRUCTURED,
        table_format=table_format,
        status=status,
        location=location,
        **kwargs,
    )


class TestList:
    # NOTE: expired/EMPTY filtering now happens in SQL, not in the catalogue
    # service (#577). The service trusts the store to return only visible rows,
    # so these tests assert DELEGATION (correct args passed through), and the
    # actual filtering is verified against the real DB in
    # tests/workspace/test_postgres.py.

    async def test_list_delegates_with_pagination(self, service, metadata_store):
        ds = _make_meta()
        metadata_store.list_datasets.return_value = [ds]
        result = await service.list("ws-1", limit=10, offset=5)
        assert result == [ds]
        metadata_store.list_datasets.assert_called_once_with("ws-1", limit=10, offset=5)

    async def test_list_keyset(self, service, metadata_store):
        # The keyset path must reach list_datasets_keyset, not the offset
        # sibling, and must forward the resume key — a delegation that dropped
        # `after` would silently restart every page at the newest row.
        ds = _make_meta()
        after = (datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc), "ds-9")
        metadata_store.list_datasets_keyset.return_value = ([ds], None)

        result = await service.list_keyset("ws-1", limit=50, after=after)

        assert result == ([ds], None)
        metadata_store.list_datasets_keyset.assert_called_once_with(
            ["ws-1"], limit=50, after=after, source=None, structure=None
        )

    async def test_count_delegates(self, service, metadata_store):
        metadata_store.count_datasets = AsyncMock(return_value=42)
        total = await service.count("ws-1")
        assert total == 42
        metadata_store.count_datasets.assert_called_once_with(["ws-1"])


class TestGetMeta:
    async def test_get_meta(self, service, metadata_store):
        meta = _make_meta()
        metadata_store.get_dataset.return_value = meta
        result = await service.get_meta("ws-1", "ds-1")
        assert result == meta

    async def test_get_meta_hydrated_reads_only_the_given_workspace(
        self, service, metadata_store
    ):
        """There is no fallback to another workspace."""
        metadata_store.get_dataset.return_value = None
        assert await service.get_meta_hydrated("ws-1", "ds-1") is None
        metadata_store.get_dataset.assert_awaited_once_with("ws-1", "ds-1")

    async def test_get_meta_hydrated_returns_the_hydrated_meta(
        self, service, metadata_store
    ):
        meta = _make_meta()
        hydrated = _make_meta(title="hydrated")
        metadata_store.get_dataset.return_value = meta
        service._catalog_hydration.hydrate = AsyncMock(return_value=hydrated)

        assert await service.get_meta_hydrated("ws-1", "ds-1") is hydrated
        service._catalog_hydration.hydrate.assert_awaited_once_with(meta)


class TestPut:
    async def test_put_structured(self, service, handler, metadata_store):
        import pandas as pd

        df = pd.DataFrame({"a": [1, 2], "b": [3, 4]})
        with patch(
            "fangorn.xylem.domain.services.catalogue.DatasetObjectFactory.create"
        ) as mock_factory:
            mock_obj = MagicMock()
            mock_obj.empty = False
            mock_obj.meta = _make_meta()
            mock_factory.return_value = mock_obj
            result = await service.put("ws-1", "ds-1", "test", df, title="Test")
            assert result == mock_obj
            handler.put.assert_called_once_with(mock_obj)
            metadata_store.put_dataset.assert_called_once()


class TestPutDocument:
    async def test_put_document(self, service, handler, metadata_store):
        result = await service.put_document(
            workspace_id="ws-1",
            document_id="doc-1",
            source="test",
            content="hello",
            title="Doc",
            mime_type="text/plain",
        )
        assert result.id == "doc-1"
        assert result.status == DatasetStatus.COMPLETE
        handler.put.assert_called_once()
        metadata_store.put_dataset.assert_called_once()


def _make_doc_meta(structure, mime_type):
    """A non-tabular meta. ``_make_meta`` pins structure=STRUCTURED, so the
    structure under test has to be set here rather than passed through it."""
    return WorkspaceObjectMeta(
        id="doc-1",
        workspace_id="ws-1",
        source="test-source",
        structure=structure,
        mime_type=mime_type,
        status=DatasetStatus.COMPLETE,
        location="s3://bucket/doc",
    )


class TestGetDocumentContent:
    """Only UNSTRUCTURED objects decode as text.

    The guard is defense-in-depth — ``reject_blob_content`` returns 415 ahead of
    this on both REST routes — but it is the thing that stops a BLOB from being
    UTF-8 decoded, which is what raised ``UnicodeDecodeError`` as an unhandled
    500. The REST tests mock this method out entirely, so without these the
    branch has no unit coverage and re-adding BLOB to the allowed set would go
    unnoticed until it hit a live cluster.
    """

    async def test_unstructured_returns_decoded_text(
        self, service, handler, metadata_store
    ):
        metadata_store.get_dataset.return_value = _make_doc_meta(
            DataStructure.UNSTRUCTURED, "text/markdown"
        )
        handler.get_raw = AsyncMock(return_value=b"# Hello")

        assert await service.get_document_content("ws-1", "doc-1") == "# Hello"

    async def test_blob_returns_none_without_reading_bytes(
        self, service, handler, metadata_store
    ):
        """A BLOB must short-circuit before the bytes are ever fetched.

        Asserting ``get_raw`` was not awaited is the part that matters: if the
        guard let a BLOB through, the failure would not be a wrong return value
        but a ``UnicodeDecodeError`` on real GeoTIFF bytes.
        """
        metadata_store.get_dataset.return_value = _make_doc_meta(
            DataStructure.BLOB, "image/tiff; application=geotiff"
        )
        handler.get_raw = AsyncMock(return_value=b"II*\x00\xff\xd8\xff")

        assert await service.get_document_content("ws-1", "blob-1") is None
        handler.get_raw.assert_not_awaited()

    async def test_missing_object_returns_none(self, service, handler, metadata_store):
        metadata_store.get_dataset.return_value = None
        handler.get_raw = AsyncMock()

        assert await service.get_document_content("ws-1", "nope") is None
        handler.get_raw.assert_not_awaited()


class TestDelete:
    async def test_delete(self, service, handler, metadata_store):
        meta = _make_meta()
        metadata_store.get_dataset.return_value = meta
        result = await service.delete("ws-1", "ds-1")
        assert result is True
        handler.delete.assert_called_once()
        metadata_store.delete_dataset.assert_called_once()


class TestExists:
    async def test_exists_true(self, service, handler, metadata_store):
        metadata_store.get_dataset.return_value = _make_meta()
        handler.exists.return_value = True
        assert await service.exists("ws-1", "ds-1") is True

    async def test_exists_no_meta(self, service, metadata_store):
        metadata_store.get_dataset.return_value = None
        assert await service.exists("ws-1", "ds-1") is False


class TestStreamingSchemas:
    """Schema previews read stored locations, so they are scope-checked."""

    async def test_previews_only_in_workspace_locations(
        self, service, handler, query_service
    ):
        import pandas as pd  # noqa: PLC0415

        handler.bucket = "bucket"
        handler.prefix = "xylem"
        own = _make_meta(
            dataset_id="own",
            location="s3://bucket/xylem/ws-1/test-source/own.parquet",
            fill_pattern=FillPattern.STREAMING,
        )
        foreign = _make_meta(
            dataset_id="foreign",
            location="s3://bucket/xylem/ws-2/test-source/theirs.parquet",
            fill_pattern=FillPattern.STREAMING,
        )
        query_service.pool = AsyncMock()
        query_service.pool.query = AsyncMock(
            return_value=pd.DataFrame({"column_name": ["mmsi"]})
        )

        schemas = await service.get_streaming_schemas([own, foreign])

        assert schemas == {"own": ["mmsi"]}
        query_service.pool.query.assert_awaited_once()
        assert "ws-2" not in query_service.pool.query.await_args.args[0]


class TestRegisterExternal:
    async def test_register_external(self, service, metadata_store):
        result = await service.register_external(
            workspace_id="ws-1",
            dataset_id="ext-1",
            source="external",
            location="s3://bucket/ext",
            table_format=TableFormat.PARQUET,
            title="External",
        )
        assert result.id == "ext-1"
        assert result.location == "s3://bucket/ext"
        assert result.status == DatasetStatus.COMPLETE
        metadata_store.put_dataset.assert_called_once()

    async def test_register_external_streaming(self, service, metadata_store):
        result = await service.register_external(
            workspace_id="ws-1",
            dataset_id="ext-2",
            source="stream",
            location="s3://bucket/stream",
            table_format=TableFormat.ICEBERG,
            fill_pattern=FillPattern.STREAMING,
        )
        assert result.status == DatasetStatus.COLLECTING


class TestRegisterOutput:
    async def test_register_output(self, service, metadata_store):
        ws_obj = WorkspaceObject(
            id="out-1",
            workspace_id="ws-1",
            title="Output",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=TableFormat.PARQUET,
            location="s3://bucket/out",
            size=100,
            provenance={"source": "test-server"},
        )
        result = await service.register_output(ws_obj, workspace_id="ws-1")
        assert result.id == "out-1"
        assert result.status == DatasetStatus.COMPLETE
        metadata_store.put_dataset.assert_called_once()


def _declare(
    dataset_id="pend-1",
    *,
    structure=DataStructure.UNSTRUCTURED,
    mime_type="text/markdown",
    table_format=None,
    location="",
    source="source",
    **kwargs,
) -> WorkspaceObject:
    """A producer's declaration of what it is about to write."""
    return WorkspaceObject(
        id=dataset_id,
        workspace_id="ws-1",
        title=kwargs.pop("title", "Pending thing"),
        structure=structure,
        mime_type=mime_type,
        table_format=table_format,
        location=location,
        status=DatasetStatus.PENDING,
        size=0,
        provenance=ObjectProvenance(source=source),
        **kwargs,
    )


class TestOneMappingForEveryDoor:
    """register_output and create_pending map a WorkspaceObject identically.

    Both go through one helper and override only the lifecycle state, so an
    object's catalogued shape does not depend on which door it came through —
    the drift class behind the table_name bug, where two derivations of one
    value disagreed silently.
    """

    LIFECYCLE_FIELDS = {"status", "progress", "info", "created_at"}

    @staticmethod
    def _rich_object(table_format: TableFormat | None) -> WorkspaceObject:
        """Every mappable field set to something non-default."""
        return WorkspaceObject(
            id="obj-1",
            workspace_id="ws-1",
            title="Vessel Pings",
            description="per-ping rows",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=table_format,
            fill_pattern=FillPattern.STREAMING,
            location="s3://bucket/ws-1/roots-ais/obj-1.parquet",
            size=1234,
            language="sql",
            annotations=[Annotation(key="topic", value="maritime")],
            provenance=ObjectProvenance(
                source="roots-ais",
                execution_id="exec-1",
                parent_ids=["parent-1"],
                transformation="buffer 500m",
                query_timestamp="2026-10-02T12:00:00Z",
            ),
        )

    @pytest.mark.parametrize("table_format", [TableFormat.PARQUET, TableFormat.ICEBERG])
    async def test_both_doors_catalogue_the_same_shape(
        self, service, metadata_store, table_format
    ):
        obj = self._rich_object(table_format)

        opened = await service.create_pending("ws-1", obj)
        registered = await service.register_output(obj, "ws-1")

        def shape(meta):
            return {
                k: v
                for k, v in meta.model_dump().items()
                if k not in self.LIFECYCLE_FIELDS
            }

        assert shape(opened) == shape(registered)

    async def test_every_mapped_field_survives_both_doors(self, service):
        """fill_pattern, transformation, query_timestamp and current_count are
        recorded whichever door the object came through."""
        obj = self._rich_object(TableFormat.PARQUET)

        for meta in (
            await service.create_pending("ws-1", obj),
            await service.register_output(obj, "ws-1"),
        ):
            assert meta.fill_pattern is FillPattern.STREAMING
            assert meta.transformation == "buffer 500m"
            assert meta.query_timestamp == "2026-10-02T12:00:00Z"
            assert meta.current_count == 1234

    async def test_iceberg_strips_dimensions_to_hints_through_either_door(
        self, service
    ):
        obj = self._rich_object(TableFormat.ICEBERG)

        for meta in (
            await service.create_pending("ws-1", obj),
            await service.register_output(obj, "ws-1"),
        ):
            # The live catalog reports an Iceberg table's size; none is stored.
            assert meta.size == 0
            assert meta.current_count == 0

    async def test_only_the_lifecycle_state_differs(self, service):
        obj = self._rich_object(TableFormat.PARQUET)

        opened = await service.create_pending("ws-1", obj)
        registered = await service.register_output(obj, "ws-1")

        assert (opened.status, opened.progress) == (DatasetStatus.PENDING, 0.0)
        assert (registered.status, registered.progress) == (
            DatasetStatus.COMPLETE,
            1.0,
        )


class TestCreatePending:
    async def test_create_pending(self, service, metadata_store):
        result = await service.create_pending("ws-1", _declare())
        assert result.id == "pend-1"
        assert result.status == DatasetStatus.PENDING
        metadata_store.put_dataset.assert_called_once()

    async def test_keeps_the_declared_shape(self, service):
        """create_pending takes the declared shape; it never imposes one. A BLOB
        catalogued as a table is read wrongly by every consumer that branches on
        the format."""
        result = await service.create_pending(
            "ws-1",
            _declare(structure=DataStructure.BLOB, mime_type="image/tiff"),
        )

        assert result.structure is DataStructure.BLOB
        assert result.mime_type == "image/tiff"
        assert result.table_format is None

    async def test_carries_the_declared_language(self, service):
        result = await service.create_pending(
            "ws-1", _declare(mime_type="text/x-python", language="python")
        )

        assert result.language == "python"

    async def test_resolves_the_location_when_the_declaration_omits_it(
        self, service, handler
    ):
        """Derived once, by the layer that owns storage, and on the row from the
        moment it exists."""
        result = await service.create_pending("ws-1", _declare(location=""))

        assert result.location == "s3://bucket/key"
        handler.get_location.assert_called_once()

    async def test_keeps_a_declared_location(self, service, handler):
        result = await service.create_pending(
            "ws-1", _declare(location="s3://bucket/producer/chose/this.parquet")
        )

        assert result.location == "s3://bucket/producer/chose/this.parquet"
        handler.get_location.assert_not_called()

    async def test_carries_provenance_and_lineage(self, service):
        declaration = _declare()
        declaration.provenance = ObjectProvenance(
            source="roots-geospatial-esri", parent_ids=["parent-1"]
        )

        result = await service.create_pending("ws-1", declaration)

        assert result.source == "roots-geospatial-esri"
        assert result.parent_dataset_ids == ["parent-1"]


class TestUpdateStatus:
    async def test_update_status(self, service, metadata_store):
        update = DatasetStatusUpdate(status=DatasetStatus.COMPLETE, progress=1.0)
        await service.update_status("ws-1", "ds-1", update)
        metadata_store.update_status.assert_called_once_with("ws-1", "ds-1", update)

    async def test_update_status_returns_updated_meta(self, service, metadata_store):
        """The route answers with this value; None means 404."""
        meta = _make_meta()
        metadata_store.update_status.return_value = meta
        update = DatasetStatusUpdate(status=DatasetStatus.COMPLETE, progress=1.0)

        result = await service.update_status("ws-1", "ds-1", update)

        assert result is meta

    async def test_update_status_returns_none_when_missing(
        self, service, metadata_store
    ):
        metadata_store.update_status.return_value = None
        update = DatasetStatusUpdate(status=DatasetStatus.COMPLETE, progress=1.0)

        assert await service.update_status("ws-1", "missing", update) is None


class TestComplete:
    @pytest.fixture
    def locked(self, metadata_store):
        """atomic_update over one row, rolling back when the mutator raises."""
        row = {"meta": _make_meta(status=DatasetStatus.PENDING, size=0)}

        async def atomic(ws, ds, mutate):
            updated = await mutate(row["meta"].model_copy(deep=True))
            row["meta"] = updated
            return updated

        metadata_store.atomic_update = AsyncMock(side_effect=atomic)
        return row

    async def test_complete(self, service, locked):
        result = await service.complete("ws-1", "ds-1")

        assert result.status == DatasetStatus.COMPLETE
        assert locked["meta"].status == DatasetStatus.COMPLETE

    async def test_records_the_size_it_is_given(self, service, locked):
        """The caller passes what storage reported, not a producer's claim."""
        await service.complete("ws-1", "ds-1", size=4096)

        assert locked["meta"].size == 4096

    async def test_records_a_location_learned_late(self, service, locked):
        await service.complete("ws-1", "ds-1", location="s3://bucket/late.parquet")

        assert locked["meta"].location == "s3://bucket/late.parquet"

    async def test_missing_object_returns_none(self, service, metadata_store):
        metadata_store.atomic_update = AsyncMock(return_value=None)

        assert await service.complete("ws-1", "nope") is None

    async def test_require_pending_refuses_a_closed_object(self, service, locked):
        """Guarded under the row lock, so a caller that must know it made the
        transition is not silently second."""
        locked["meta"].status = DatasetStatus.COMPLETE
        before = locked["meta"].model_dump()

        with pytest.raises(ObjectNotPendingException):
            await service.complete("ws-1", "ds-1", size=1, require_pending=True)

        assert locked["meta"].model_dump() == before

    async def test_completion_is_idempotent_without_the_guard(self, service, locked):
        """Default stays lenient: a producer re-reporting completion is fine."""
        locked["meta"].status = DatasetStatus.COMPLETE

        result = await service.complete("ws-1", "ds-1")

        assert result.status == DatasetStatus.COMPLETE


class TestExpirePending:
    @pytest.fixture
    def locked(self, metadata_store):
        row = {"meta": _make_meta(status=DatasetStatus.PENDING)}

        async def atomic(ws, ds, mutate):
            updated = await mutate(row["meta"].model_copy(deep=True))
            row["meta"] = updated
            return updated

        metadata_store.atomic_update = AsyncMock(side_effect=atomic)
        return row

    async def test_expires_a_pending_object(self, service, locked):
        assert await service.expire_pending("ws-1", "ds-1") is True
        assert locked["meta"].status == DatasetStatus.EXPIRED
        assert locked["meta"].data_expired is True

    async def test_leaves_a_closed_object_alone(self, service, locked):
        locked["meta"].status = DatasetStatus.COMPLETE
        before = locked["meta"].model_dump()

        assert await service.expire_pending("ws-1", "ds-1") is False
        assert locked["meta"].model_dump() == before

    async def test_a_missing_object_is_false(self, service, metadata_store):
        metadata_store.atomic_update = AsyncMock(return_value=None)

        assert await service.expire_pending("ws-1", "gone") is False


class TestRefFor:
    def test_derives_the_table_name_the_canonical_way(self, service):
        """DatasetMetadata.table_name is a *different* derivation (PascalCase).
        Forwarding it would hand clients a different name for the same object
        than the MCP and gateway paths do."""
        meta = _make_meta(title="Vessel Pings")

        ref = service.ref_for(meta)

        assert ref.table_name == "vessel_pings"
        assert meta.table_name == "VesselPings"

    def test_carries_size_and_no_location(self, service):
        meta = _make_meta(title="Scene", size=4096)

        ref = service.ref_for(meta)

        assert ref.size == 4096
        assert "location" not in ref.model_dump()

    def test_reads_lineage_from_the_metadata_parents(self, service):
        meta = _make_meta(title="Derived", parent_dataset_ids=["p-1", "p-2"])

        assert service.ref_for(meta).parent_dataset_ids == ["p-1", "p-2"]


class TestFail:
    async def test_fail(self, service, metadata_store):
        await service.fail("ws-1", "ds-1", error="boom")
        metadata_store.update_status.assert_called_once()
        call_args = metadata_store.update_status.call_args[0]
        assert call_args[2].status == DatasetStatus.FAILED
        assert call_args[2].error_message == "boom"


class TestSetExpired:
    async def test_set_expired_calls_atomic_update(self, service, metadata_store):
        """set_expired delegates to atomic_update and sets data_expired=True."""
        meta = _make_meta()

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback
        result = await service.set_expired("ws-1", "ds-1")

        metadata_store.atomic_update.assert_called_once_with(
            "ws-1", "ds-1", metadata_store.atomic_update.call_args[0][2]
        )
        assert meta.data_expired is True
        # The route answers with this value; None means 404.
        assert result is meta

    async def test_set_expired_noop_when_missing(self, service, metadata_store):
        """set_expired is a no-op when atomic_update returns None (row not found)."""
        metadata_store.atomic_update.return_value = None
        assert await service.set_expired("ws-1", "missing") is None
        metadata_store.atomic_update.assert_called_once()


class TestUpdateAnnotations:
    async def test_update_annotations(self, service, metadata_store):
        meta = _make_meta()
        metadata_store.update_annotations.return_value = meta
        annotations = [Annotation(key="tag", value="important")]
        result = await service.update_annotations("ws-1", "ds-1", annotations)
        assert result == meta
        metadata_store.update_annotations.assert_called_once_with(
            "ws-1", "ds-1", annotations
        )


class TestUpdateDimensions:
    """Tests for update_dimensions — Iceberg hydration, non-Iceberg fallback."""

    @pytest.fixture
    def iceberg_service(self, handler, metadata_store, query_service):
        """Service with catalog hydration and reader mocked."""
        catalog_hydration = AsyncMock()
        catalog_reader = MagicMock()
        catalog_reader.update_dimensions = MagicMock()
        svc = ObjectCatalogueService(
            handler=handler,
            metadata_store=metadata_store,
            query_service=query_service,
            catalog_hydration=catalog_hydration,
            catalog_reader=catalog_reader,
        )
        return svc

    async def test_non_iceberg_patches_against_meta_dimensions(
        self, service, metadata_store
    ):
        """Non-Iceberg dataset uses meta.dimensions as the patch base."""
        from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo

        dims = Dimensions(spatial=SpatialInfo(geometry_column="geom"))
        meta = _make_meta(dimensions=dims)
        metadata_store.get_dataset.return_value = meta

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback

        patch = Dimensions(spatial=SpatialInfo(geometry_column="geom"))
        result = await service.update_dimensions("ws-1", "ds-1", patch)

        assert result is not None
        assert result.dimensions.spatial.geometry_column == "geom"

    async def test_iceberg_complete_patches_against_hydrated_dims(
        self, iceberg_service, metadata_store
    ):
        """Iceberg COMPLETE dataset hydrates dimensions from catalog."""
        from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo

        stale_dims = Dimensions(spatial=SpatialInfo(geometry_column="stale"))
        meta = _make_meta(
            table_format=TableFormat.ICEBERG,
            status=DatasetStatus.COMPLETE,
            dimensions=stale_dims,
        )
        metadata_store.get_dataset.return_value = meta

        catalog_dims = Dimensions(spatial=SpatialInfo(geometry_column="fresh"))
        hydrated_meta = _make_meta(
            table_format=TableFormat.ICEBERG,
            status=DatasetStatus.COMPLETE,
            dimensions=catalog_dims,
        )
        iceberg_service._catalog_hydration.hydrate = AsyncMock(
            return_value=hydrated_meta
        )

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback

        patch = Dimensions(spatial=SpatialInfo(geometry_column="fresh"))
        result = await iceberg_service.update_dimensions("ws-1", "ds-1", patch)

        assert result is not None
        assert result.dimensions.spatial.geometry_column == "fresh"
        iceberg_service._catalog_hydration.hydrate.assert_called_once()

    async def test_returns_none_when_dataset_missing(self, service, metadata_store):
        """Returns None when atomic_update finds no row."""
        from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo

        metadata_store.get_dataset.return_value = None
        metadata_store.atomic_update.return_value = None

        patch = Dimensions(spatial=SpatialInfo(geometry_column="geom"))
        result = await service.update_dimensions("ws-1", "ds-1", patch)

        assert result is None

    async def test_raises_value_error_no_dimensions(self, service, metadata_store):
        """Raises ValueError when dataset has no dimensions to patch."""
        from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo

        meta = _make_meta(dimensions=None)
        metadata_store.get_dataset.return_value = meta

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback

        patch = Dimensions(spatial=SpatialInfo(geometry_column="geom"))
        with pytest.raises(ValueError, match="has no dimensions to patch"):
            await service.update_dimensions("ws-1", "ds-1", patch)

    async def test_raises_value_error_missing_axis(self, service, metadata_store):
        """Raises ValueError when patching an axis the dataset doesn't have."""
        from fangorn.heartwood.models.dimensions import (
            Dimensions,
            SpatialInfo,
            TemporalInfo,
        )

        dims = Dimensions(spatial=SpatialInfo(geometry_column="geom"))
        meta = _make_meta(dimensions=dims)
        metadata_store.get_dataset.return_value = meta

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback

        patch = Dimensions(
            temporal=TemporalInfo(time_range=["2024-01-01", "2024-02-01"])
        )
        with pytest.raises(ValueError, match="has no temporal dimension"):
            await service.update_dimensions("ws-1", "ds-1", patch)

    @pytest.mark.parametrize(
        ("columns", "column", "error"),
        [
            (["geom", "ts"], "ts", None),
            (["geom", "ts"], "missing", "no column named 'missing'"),
            (None, "ts", "has no column schema"),
        ],
    )
    async def test_declares_temporal_timestamp_column(
        self, service, metadata_store, columns, column, error
    ):
        """A patch naming timestamp_column adds the temporal axis if the column exists."""
        from fangorn.heartwood.models.dimensions import (
            Dimensions,
            SpatialInfo,
            TabularInfo,
            TemporalInfo,
        )

        tabular = (
            TabularInfo(columns=[{"name": c, "type": "VARCHAR"} for c in columns])
            if columns
            else None
        )
        dims = Dimensions(spatial=SpatialInfo(geometry_column="geom"), tabular=tabular)
        meta = _make_meta(dimensions=dims)
        metadata_store.get_dataset.return_value = meta

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback

        patch = Dimensions(temporal=TemporalInfo(timestamp_column=column))
        if error:
            with pytest.raises(ValueError, match=error):
                await service.update_dimensions("ws-1", "ds-1", patch)
            return
        result = await service.update_dimensions("ws-1", "ds-1", patch)
        assert result.dimensions.temporal.timestamp_column == "ts"
        assert result.dimensions.spatial.geometry_column == "geom"

    async def test_changes_existing_timestamp_column(self, service, metadata_store):
        """An existing temporal axis keeps its other fields when the column changes."""
        from fangorn.heartwood.models.dimensions import (
            Dimensions,
            TabularInfo,
            TemporalInfo,
        )

        dims = Dimensions(
            tabular=TabularInfo(
                columns=[
                    {"name": "ts", "type": "TIMESTAMP"},
                    {"name": "seen_at", "type": "TIMESTAMP"},
                ]
            ),
            temporal=TemporalInfo(timestamp_column="ts", timezone="Europe/London"),
        )
        meta = _make_meta(dimensions=dims)
        metadata_store.get_dataset.return_value = meta

        async def run_callback(ws, ds, cb):
            return await cb(meta)

        metadata_store.atomic_update.side_effect = run_callback

        patch = Dimensions(temporal=TemporalInfo(timestamp_column="seen_at"))
        result = await service.update_dimensions("ws-1", "ds-1", patch)

        assert result.dimensions.temporal.timestamp_column == "seen_at"
        assert result.dimensions.temporal.timezone == "Europe/London"


# ------------------------------------------------------------------
# DiscoveryService Tests
# ------------------------------------------------------------------


@pytest.fixture
def registry():
    mock = AsyncMock()
    mock.search_tools = AsyncMock(return_value=[])
    mock.list_tools = AsyncMock(return_value=[])
    return mock


@pytest.fixture
def discovery_service(registry):
    return DiscoveryService(registry=registry)


def _make_tool(name="tool-1", server_id="server-1"):
    return ToolDefinition(name=name, server_id=server_id)


def _make_search_result(name="tool-1", server_id="server-1"):
    tool = _make_tool(name=name, server_id=server_id)
    server = ServerRegistration(
        id=server_id,
        name=server_id,
        endpoint="http://localhost:8000",
        transport=TransportType.SSE,
    )
    return ToolSearchResult(tool=tool, server=server, relevance_score=0.9)


class TestDiscoverySearchTools:
    async def test_search_returns_results(self, discovery_service, registry):
        results = [_make_search_result()]
        registry.search_tools.return_value = results
        found = await discovery_service.search_tools(query="test")
        assert found == results


class TestDiscoveryListTools:
    async def test_list_tools_basic(self, discovery_service, registry):
        tools = [_make_tool()]
        registry.list_tools.return_value = tools
        result = await discovery_service.list_tools()
        assert result == tools


class TestGCStaleDatasets:
    """gc_stale_datasets routes each stale (ws, id) through delete() and counts
    outcomes — including the swallow-and-continue path on a raising delete."""

    async def test_all_deleted(self, service, metadata_store):
        metadata_store.list_stale_dataset_ids.return_value = [
            ("ws-1", "d-1"),
            ("ws-1", "d-2"),
            ("ws-2", "d-3"),
        ]
        with patch.object(service, "delete", AsyncMock(return_value=True)) as d:
            result = await service.gc_stale_datasets(older_than_days=7, limit=100)
        assert (result.candidates, result.deleted, result.failed) == (3, 3, 0)
        assert d.await_count == 3
        metadata_store.list_stale_dataset_ids.assert_awaited_once_with(
            older_than_days=7, limit=100
        )

    async def test_some_not_deleted_count_as_failed(self, service, metadata_store):
        metadata_store.list_stale_dataset_ids.return_value = [
            ("ws-1", "d-1"),
            ("ws-1", "d-2"),
            ("ws-1", "d-3"),
        ]
        # delete() returns False for the middle one (e.g. already gone) → failed.
        with patch.object(
            service, "delete", AsyncMock(side_effect=[True, False, True])
        ):
            result = await service.gc_stale_datasets(older_than_days=30, limit=10)
        assert (result.candidates, result.deleted, result.failed) == (3, 2, 1)

    async def test_raising_delete_is_swallowed_and_loop_continues(
        self, service, metadata_store
    ):
        metadata_store.list_stale_dataset_ids.return_value = [
            ("ws-1", "d-1"),
            ("ws-1", "d-2"),
            ("ws-1", "d-3"),
        ]
        # Middle delete raises: it must be counted as failed and NOT abort the
        # sweep — the third pair still gets deleted.
        with patch.object(
            service,
            "delete",
            AsyncMock(side_effect=[True, RuntimeError("boom"), True]),
        ) as d:
            result = await service.gc_stale_datasets(older_than_days=7, limit=100)
        assert (result.candidates, result.deleted, result.failed) == (3, 2, 1)
        assert d.await_count == 3  # proves it continued past the exception

    async def test_no_candidates(self, service, metadata_store):
        metadata_store.list_stale_dataset_ids.return_value = []
        with patch.object(service, "delete", AsyncMock(return_value=True)) as d:
            result = await service.gc_stale_datasets(older_than_days=7, limit=100)
        assert (result.candidates, result.deleted, result.failed) == (0, 0, 0)
        d.assert_not_awaited()
