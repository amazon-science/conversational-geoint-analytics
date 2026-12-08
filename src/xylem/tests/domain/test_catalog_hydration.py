"""Tests for CatalogHydrationService."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo, TabularInfo
from fangorn.xylem.domain.models import IcebergTableInfo
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta
from fangorn.xylem.domain.services.catalog_hydration import CatalogHydrationService


def _make_meta(
    *,
    table_format: TableFormat | None = TableFormat.ICEBERG,
    status: DatasetStatus = DatasetStatus.COMPLETE,
    source: str = "roots-geospatial-geoprocessing",
    workspace_id: str = "ws-1",
    location: str | None = "s3://bucket/path",
) -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="ds-1",
        workspace_id=workspace_id,
        structure=DataStructure.STRUCTURED,
        table_format=table_format,
        status=status,
        source=source,
        title="Test Dataset",
        location=location,
        size=10,
    )


def _make_table_info(
    *,
    location: str = "s3://bucket/warehouse/ns/table",
    row_count: int | None = 150,
    columns: list | None = None,
    dimensions: Dimensions | None = None,
) -> IcebergTableInfo:
    return IcebergTableInfo(
        location=location,
        row_count=row_count,
        columns=columns or [{"name": "id", "type": "long"}],
        dimensions=dimensions,
    )


class TestCatalogHydrationServiceNoOp:
    """When catalog_reader is None, hydration is a no-op."""

    @pytest.mark.asyncio
    async def test_no_reader_passes_through(self):
        svc = CatalogHydrationService(None)
        meta = _make_meta()
        result = await svc.hydrate(meta)
        assert result is meta
        assert result.size == 10

    def test_available_is_false(self):
        svc = CatalogHydrationService(None)
        assert svc.available is False


class TestCatalogHydrationServiceGuards:
    """Guard clauses skip hydration for non-applicable datasets."""

    @pytest.mark.asyncio
    async def test_non_iceberg_skipped(self):
        reader = MagicMock()
        svc = CatalogHydrationService(reader)
        meta = _make_meta(table_format=TableFormat.PARQUET)
        result = await svc.hydrate(meta)
        assert result is meta
        reader.read_table_info.assert_not_called()

    @pytest.mark.asyncio
    async def test_pending_status_skipped(self):
        reader = MagicMock()
        svc = CatalogHydrationService(reader)
        meta = _make_meta(status=DatasetStatus.PENDING)
        result = await svc.hydrate(meta)
        assert result is meta
        reader.read_table_info.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_status_skipped(self):
        reader = MagicMock()
        svc = CatalogHydrationService(reader)
        meta = _make_meta(status=DatasetStatus.FAILED)
        result = await svc.hydrate(meta)
        assert result is meta

    @pytest.mark.asyncio
    async def test_missing_source_skipped(self):
        reader = MagicMock()
        svc = CatalogHydrationService(reader)
        meta = _make_meta(source=None)
        result = await svc.hydrate(meta)
        assert result is meta

    @pytest.mark.asyncio
    async def test_missing_workspace_id_skipped(self):
        reader = MagicMock()
        svc = CatalogHydrationService(reader)
        meta = _make_meta(workspace_id="")
        # workspace_id is required by pydantic, but empty string is falsy
        meta.workspace_id = ""
        result = await svc.hydrate(meta)
        assert result is meta


class TestCatalogHydrationServiceHydrate:
    """Happy path: Iceberg+COMPLETE datasets get hydrated."""

    @pytest.mark.asyncio
    async def test_hydrates_size_columns_dimensions(self):
        dims = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:4326",
                extent=[-122.5, 37.7, -122.3, 37.8],
                geometry_column="geometry",
            ),
        )
        info = _make_table_info(row_count=500, dimensions=dims)
        reader = MagicMock()
        reader.read_table_info = AsyncMock(return_value=info)
        svc = CatalogHydrationService(reader)

        meta = _make_meta(location="s3://bucket/existing")
        result = await svc.hydrate(meta)

        assert result.size == 500
        assert result.current_count == 500
        assert result.dimensions is not None
        # No identity → tabular forms with schema but no row key.
        assert result.dimensions.tabular is not None
        assert result.dimensions.tabular.identity_column is None
        assert result.dimensions.tabular.columns == [{"name": "id", "type": "long"}]
        assert result.dimensions.spatial.crs == "EPSG:4326"
        # Location was already set, should not be overwritten
        assert result.location == "s3://bucket/existing"

    @pytest.mark.asyncio
    async def test_reads_as_the_owning_workspace(self):
        """The catalog read is credentialed for the dataset's own workspace."""
        info = _make_table_info()
        reader = MagicMock()
        reader.read_table_info = AsyncMock(return_value=info)
        svc = CatalogHydrationService(reader)

        await svc.hydrate(_make_meta(workspace_id="ws-owner"))

        reader.read_table_info.assert_awaited_once()
        assert reader.read_table_info.await_args.kwargs == {"workspace_id": "ws-owner"}

    @pytest.mark.asyncio
    async def test_location_fallback_when_missing(self):
        """AC4: location resolved from catalog when missing in metadata."""
        info = _make_table_info(location="s3://bucket/warehouse/ns/table")
        reader = MagicMock()
        reader.read_table_info = AsyncMock(return_value=info)
        svc = CatalogHydrationService(reader)

        meta = _make_meta(location=None)
        result = await svc.hydrate(meta)

        assert result.location == "s3://bucket/warehouse/ns/table"

    @pytest.mark.asyncio
    async def test_catalog_failure_returns_original(self):
        """Graceful degradation: catalog error returns cached metadata."""
        reader = MagicMock()
        reader.read_table_info = AsyncMock(side_effect=Exception("catalog down"))
        svc = CatalogHydrationService(reader)

        meta = _make_meta()
        original_size = meta.size
        result = await svc.hydrate(meta)

        assert result is meta
        assert result.size == original_size

    @pytest.mark.asyncio
    async def test_none_fields_not_overwritten(self):
        """A catalog that reports nothing clears nothing.

        Row count is None and the table carries neither a schema nor a
        dimensions property, so the cached values — including the whole
        tabular axis — pass through the merge untouched.
        """
        info = IcebergTableInfo(
            location="s3://bucket/path",
            row_count=None,
            columns=None,
            dimensions=None,
        )
        reader = MagicMock()
        reader.read_table_info = AsyncMock(return_value=info)
        svc = CatalogHydrationService(reader)

        meta = _make_meta()
        meta.size = 42
        meta.dimensions = Dimensions(
            tabular=TabularInfo(
                columns=[{"name": "x", "type": "int"}],
                identity_column="x",
            )
        )
        result = await svc.hydrate(meta)

        assert result.size == 42
        assert result.dimensions.tabular is not None
        assert result.dimensions.tabular.columns == [{"name": "x", "type": "int"}]
        assert result.dimensions.tabular.identity_column == "x"

    def test_available_is_true(self):
        reader = MagicMock()
        svc = CatalogHydrationService(reader)
        assert svc.available is True


class TestTabularIdentityAcrossHydration:
    """A declared identity_column must survive the hydration merge —
    this is the one place it can be silently lost."""

    async def _hydrate(self, meta, info):
        reader = MagicMock()
        reader.read_table_info = AsyncMock(return_value=info)
        svc = CatalogHydrationService(reader)
        return await svc.hydrate(meta)

    @pytest.mark.asyncio
    async def test_identity_from_iceberg_property_survives(self):
        """Identity declared in fangorn.dimensions rides through, columns refresh."""
        info = _make_table_info(
            columns=[{"name": "OBJECTID", "type": "long"}],
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[{"name": "OBJECTID", "type": "int64"}],
                    identity_column="OBJECTID",
                ),
            ),
        )
        result = await self._hydrate(_make_meta(), info)
        assert result.dimensions.tabular.identity_column == "OBJECTID"
        # Live schema wins over whatever the property carried.
        assert result.dimensions.tabular.columns == [
            {"name": "OBJECTID", "type": "long"}
        ]

    @pytest.mark.asyncio
    async def test_jsonb_tabular_survives_when_iceberg_lacks_the_axis(self):
        """An Iceberg property with no tabular axis: the whole JSONB tabular
        carries the identity, and the live schema refreshes the columns."""
        meta = _make_meta()
        meta.dimensions = Dimensions(
            tabular=TabularInfo(
                columns=[{"name": "id", "type": "int64"}], identity_column="id"
            )
        )
        info = _make_table_info(
            columns=[{"name": "id", "type": "long"}],
            dimensions=Dimensions(spatial=SpatialInfo(crs="EPSG:4326")),
        )
        result = await self._hydrate(meta, info)
        assert result.dimensions.tabular.identity_column == "id"
        assert result.dimensions.tabular.columns == [{"name": "id", "type": "long"}]
        assert result.dimensions.spatial.crs == "EPSG:4326"

    @pytest.mark.asyncio
    async def test_stale_identity_drops_identity_keeps_schema(self):
        """An identity naming a column absent from the live schema drops the
        row key but the axis re-forms with the live schema."""
        meta = _make_meta()
        meta.dimensions = Dimensions(
            tabular=TabularInfo(
                columns=[{"name": "gone", "type": "int64"}],
                identity_column="gone",
            )
        )
        info = _make_table_info(columns=[{"name": "other", "type": "long"}])
        result = await self._hydrate(meta, info)
        assert result.dimensions.tabular is not None
        assert result.dimensions.tabular.identity_column is None
        assert result.dimensions.tabular.columns == [{"name": "other", "type": "long"}]
