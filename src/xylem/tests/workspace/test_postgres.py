"""Tests for PostgresMetadataStore implementation.

These tests use unittest.mock to mock asyncpg interactions and verify the
PostgreSQL metadata store implementation.
"""

import re
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models.annotation import Annotation, AnnotationPatch
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.infrastructure.persistence import PostgresMetadataStore

MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / "packages/infrastructure/helm/fangorn/db/migrations"
)
#: The migration that ships the keyset index the dataset listing relies on.
KEYSET_INDEX_MIGRATION = MIGRATIONS / "20260814000001_index_dataset_metadata_keyset.sql"
#: The migration that ships the partial index over visible datasets.
VISIBLE_INDEX_MIGRATION = (
    MIGRATIONS / "20261026001301_promote_dataset_metadata_columns.sql"
)


@pytest.fixture
def sample_dataset_meta():
    """Create a sample dataset metadata for testing."""
    return WorkspaceObjectMeta(
        id="test-dataset",
        workspace_id="workspace-1",
        structure=DataStructure.STRUCTURED,
        source="test-source",
        title="Test Dataset",
        description="A test dataset",
        location="s3://bucket/key",
        size=100,
    )


@pytest.fixture
def mock_conn():
    """Create a mock asyncpg connection."""
    conn = AsyncMock()
    # asyncpg's transaction() is a sync call returning an async context manager
    tx_cm = MagicMock()
    tx_cm.__aenter__ = AsyncMock(return_value=None)
    tx_cm.__aexit__ = AsyncMock(return_value=None)
    conn.transaction = MagicMock(return_value=tx_cm)
    return conn


@pytest.fixture
def mock_pool(mock_conn):
    """Create a mock asyncpg connection pool."""
    pool = MagicMock()

    # Create async context manager for acquire()
    async_cm = AsyncMock()
    async_cm.__aenter__.return_value = mock_conn
    async_cm.__aexit__.return_value = None
    pool.acquire.return_value = async_cm
    pool.close = AsyncMock()

    return pool


@pytest.fixture
def postgres_store(mock_pool):
    """Create PostgresMetadataStore over the mocked pool."""
    return PostgresMetadataStore(pool=mock_pool)


class TestPostgresMetadataStorePoolOwnership:
    """The store uses an injected pool and never owns its lifecycle.

    The pool is built once by ``XylemResources`` and shared with the registry
    and lineage stores (``tests/api/test_resources_pool_wiring.py``), so the
    store must neither create nor close it.
    """

    def test_uses_the_injected_pool(self, postgres_store, mock_pool):
        assert postgres_store.pool is mock_pool
        assert postgres_store._ensure_pool() is mock_pool

    async def test_initialize_does_not_create_a_pool(self, postgres_store, mock_pool):
        with patch("asyncpg.create_pool", new_callable=AsyncMock) as mock_create:
            await postgres_store.initialize()

        mock_create.assert_not_called()
        assert postgres_store.pool is mock_pool

    async def test_close_leaves_the_shared_pool_open(self, postgres_store, mock_pool):
        await postgres_store.close()

        mock_pool.close.assert_not_called()
        assert postgres_store.pool is mock_pool


class TestPostgresMetadataStoreOperations:
    """Tests for PostgresMetadataStore CRUD operations."""

    @pytest.mark.asyncio
    async def test_list_datasets_empty_workspace(self, postgres_store, mock_conn):
        """Test listing datasets from empty workspace returns empty list."""
        mock_conn.fetch = AsyncMock(return_value=[])

        datasets = await postgres_store.list_datasets("workspace-1")

        assert datasets == []
        mock_conn.fetch.assert_called_once()

    @pytest.mark.asyncio
    async def test_list_datasets_returns_datasets(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """Test listing datasets returns stored datasets."""
        mock_rows = [
            {"metadata": sample_dataset_meta.model_dump(by_alias=True)},
        ]
        mock_conn.fetch = AsyncMock(return_value=mock_rows)

        datasets = await postgres_store.list_datasets("workspace-1")

        assert len(datasets) == 1
        assert datasets[0].id == "test-dataset"
        assert datasets[0].title == "Test Dataset"

    @pytest.mark.asyncio
    async def test_list_datasets_filters_hidden_by_default(
        self, postgres_store, mock_conn
    ):
        """By default the SQL WHERE excludes expired + EMPTY datasets (#577),
        so hidden rows are never fetched/deserialized."""
        mock_conn.fetch = AsyncMock(return_value=[])

        await postgres_store.list_datasets("workspace-1")

        sql = mock_conn.fetch.call_args[0][0]
        assert "data_expired" in sql
        assert "'empty'" in sql

    @pytest.mark.asyncio
    async def test_list_datasets_include_hidden_skips_filter(
        self, postgres_store, mock_conn
    ):
        """include_hidden=True drops the visibility predicate."""
        mock_conn.fetch = AsyncMock(return_value=[])

        await postgres_store.list_datasets("workspace-1", include_hidden=True)

        sql = mock_conn.fetch.call_args[0][0]
        assert "data_expired" not in sql

    @pytest.mark.asyncio
    async def test_list_datasets_pushes_limit_offset_to_sql(
        self, postgres_store, mock_conn
    ):
        """limit/offset become SQL LIMIT/OFFSET params (#575) — cost scales with
        page size, not workspace size."""
        mock_conn.fetch = AsyncMock(return_value=[])

        await postgres_store.list_datasets("workspace-1", limit=10, offset=20)

        sql, *params = mock_conn.fetch.call_args[0]
        assert "LIMIT" in sql
        assert "OFFSET" in sql
        assert 10 in params
        assert 20 in params

    @pytest.mark.asyncio
    async def test_list_datasets_no_limit_omits_limit_clause(
        self, postgres_store, mock_conn
    ):
        """limit=None (default) → no LIMIT clause (GC-style full scans still
        possible, but callers should page)."""
        mock_conn.fetch = AsyncMock(return_value=[])

        await postgres_store.list_datasets("workspace-1")

        sql = mock_conn.fetch.call_args[0][0]
        assert "LIMIT" not in sql

    @pytest.mark.asyncio
    async def test_list_datasets_filters_source_and_structure(
        self, postgres_store, mock_conn
    ):
        """source/structure filters are pushed into SQL so pagination stays
        correct (#576)."""
        mock_conn.fetch = AsyncMock(return_value=[])

        await postgres_store.list_datasets(
            "workspace-1", source="esri", structure="SPATIAL"
        )

        sql, *params = mock_conn.fetch.call_args[0]
        assert "source = $2" in sql
        assert "structure = $3" in sql
        assert "esri" in params
        assert "SPATIAL" in params

    @pytest.mark.asyncio
    async def test_count_datasets_uses_count_query(self, postgres_store, mock_conn):
        """count_datasets issues a COUNT (no row fetch) with the visibility
        filter, so callers get a total cheaply (#575, #576)."""
        mock_conn.fetchval = AsyncMock(return_value=7)

        total = await postgres_store.count_datasets(["ws-1", "ws-2"])

        assert total == 7
        sql = mock_conn.fetchval.call_args[0][0]
        assert "count(*)" in sql.lower()
        assert "data_expired" in sql

    @pytest.mark.asyncio
    async def test_count_datasets_empty_ids_returns_zero(self, postgres_store):
        """No workspaces → 0 without a query."""
        assert await postgres_store.count_datasets([]) == 0

    @pytest.mark.asyncio
    async def test_get_dataset_found(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """Test getting an existing dataset."""
        mock_row = {"metadata": sample_dataset_meta.model_dump(by_alias=True)}
        mock_conn.fetchrow = AsyncMock(return_value=mock_row)

        result = await postgres_store.get_dataset("workspace-1", "test-dataset")

        assert result is not None
        assert result.id == "test-dataset"
        assert result.title == "Test Dataset"

    @pytest.mark.asyncio
    async def test_get_dataset_not_found(self, postgres_store, mock_conn):
        """Test getting a non-existent dataset returns None."""
        mock_conn.fetchrow = AsyncMock(return_value=None)

        result = await postgres_store.get_dataset("workspace-1", "nonexistent")

        assert result is None

    @pytest.mark.asyncio
    async def test_put_dataset(self, postgres_store, mock_conn, sample_dataset_meta):
        """Test storing a dataset."""
        mock_conn.execute = AsyncMock()

        await postgres_store.put_dataset("workspace-1", sample_dataset_meta)

        mock_conn.execute.assert_called_once()
        call_args = mock_conn.execute.call_args
        assert "INSERT INTO dataset_metadata" in call_args[0][0]
        assert "ON CONFLICT" in call_args[0][0]
        assert call_args[0][1] == "workspace-1"
        assert call_args[0][2] == "test-dataset"

    @pytest.mark.asyncio
    async def test_delete_dataset_found(self, postgres_store, mock_conn):
        """Test deleting an existing dataset returns True."""
        mock_conn.execute = AsyncMock(return_value="DELETE 1")

        result = await postgres_store.delete_dataset("workspace-1", "test-dataset")

        assert result is True
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_delete_dataset_not_found(self, postgres_store, mock_conn):
        """Test deleting a non-existent dataset returns False."""
        mock_conn.execute = AsyncMock(return_value="DELETE 0")

        result = await postgres_store.delete_dataset("workspace-1", "nonexistent")

        assert result is False

    @pytest.mark.asyncio
    async def test_put_dataset_binds_metadata_as_a_dict(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """The pool's codec encodes; a pre-dumped string would be stored as a
        jsonb string scalar that every ``metadata->>`` filter misses."""
        await postgres_store.put_dataset("workspace-1", sample_dataset_meta)

        bound = mock_conn.execute.call_args.args[-1]
        assert bound == sample_dataset_meta.model_dump(by_alias=True)

    async def test_list_stale_dataset_ids_maps_rows_to_tuples(
        self, postgres_store, mock_conn
    ):
        """Returns ordered (workspace_id, dataset_id) tuples and passes
        older_than_days/limit through to the query."""
        mock_rows = [
            {"workspace_id": "ws-1", "dataset_id": "d-1"},
            {"workspace_id": "ws-1", "dataset_id": "d-2"},
            {"workspace_id": "ws-2", "dataset_id": "d-3"},
        ]
        mock_conn.fetch = AsyncMock(return_value=mock_rows)

        result = await postgres_store.list_stale_dataset_ids(
            older_than_days=30, limit=10
        )

        assert result == [("ws-1", "d-1"), ("ws-1", "d-2"), ("ws-2", "d-3")]
        # query + the two bound params, in order.
        args = mock_conn.fetch.await_args.args
        assert args[1] == 30
        assert args[2] == 10

    async def test_list_stale_dataset_ids_empty(self, postgres_store, mock_conn):
        """No stale datasets → empty list."""
        mock_conn.fetch = AsyncMock(return_value=[])
        result = await postgres_store.list_stale_dataset_ids(older_than_days=7)
        assert result == []


@pytest.mark.asyncio
class TestKeysetPagination:
    """Tests for list_datasets_keyset.

    The Explorer scrolls this list while agents write to it. Offset pagination
    could not serve that: an offset names a position, so rows created between two
    page reads shift every later page and the reader skips exactly as many rows
    as were created. It also forced a client to re-read every loaded page to
    refresh any one of them.
    """

    async def _fetch_sql(self, store, conn, **kwargs):
        conn.fetch = AsyncMock(return_value=[])
        await store.list_datasets_keyset(["ws-1"], **kwargs)
        return conn.fetch.call_args[0][0]

    async def test_orders_by_the_full_sort_key(self, postgres_store, mock_conn):
        # created_at defaults to NOW(), so a burst of agent-created objects
        # shares a timestamp. Without the dataset_id tiebreak the sort is not a
        # total order and paging repeats or skips rows with no writes at all.
        sql = await self._fetch_sql(postgres_store, mock_conn, limit=50)

        assert "ORDER BY created_at DESC, dataset_id DESC" in sql

    async def test_returns_the_columns_the_cursor_is_built_from(
        self, postgres_store, mock_conn
    ):
        # The key rides the created_at *column*; metadata->>'created_at' is a
        # separate, second-granularity value that does not match the sort.
        sql = await self._fetch_sql(postgres_store, mock_conn, limit=50)

        assert "created_at" in sql.split("FROM")[0]
        assert "dataset_id" in sql.split("FROM")[0]

    async def test_seeks_instead_of_skipping(self, postgres_store, mock_conn):
        after = (datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc), "ds-9")
        sql = await self._fetch_sql(postgres_store, mock_conn, limit=50, after=after)

        assert "(created_at, dataset_id) < ($2, $3)" in sql
        assert "LIMIT $4" in sql
        assert "OFFSET" not in sql
        assert list(mock_conn.fetch.call_args[0][1:]) == [
            "ws-1",
            after[0],
            after[1],
            51,
        ]

    async def test_seek_placeholders_follow_the_filter_params(
        self, postgres_store, mock_conn
    ):
        # source/structure take $2/$3, so the seek pair shifts to $4/$5 and the
        # LIMIT to $6 — a swapped or off-by-one index would mis-page silently.
        after = (datetime(2026, 8, 14, 12, 0, tzinfo=timezone.utc), "ds-9")
        sql = await self._fetch_sql(
            postgres_store,
            mock_conn,
            limit=50,
            after=after,
            source="ingest",
            structure="structured",
        )

        # The filters read the promoted columns (20261026001301), not JSON paths.
        where = sql.split("WHERE")[1].split("ORDER BY")[0]
        assert "AND source = $2" in where
        assert "AND structure = $3" in where
        assert "metadata->>" not in where
        assert "(created_at, dataset_id) < ($4, $5)" in sql
        assert "LIMIT $6" in sql
        assert list(mock_conn.fetch.call_args[0][1:]) == [
            "ws-1",
            "ingest",
            "structured",
            after[0],
            after[1],
            51,
        ]

    async def test_first_page_has_no_seek_predicate(self, postgres_store, mock_conn):
        sql = await self._fetch_sql(postgres_store, mock_conn, limit=50, after=None)

        assert "(created_at, dataset_id) <" not in sql

    async def test_probes_one_row_past_the_page(self, postgres_store, mock_conn):
        # Detects "more" without a second count query over the workspace.
        await self._fetch_sql(postgres_store, mock_conn, limit=50)

        assert mock_conn.fetch.call_args[0][-1] == 51

    async def test_reports_more_and_trims_the_probe_row(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        rows = [
            {
                "metadata": sample_dataset_meta.model_dump(by_alias=True),
                "created_at": datetime(2026, 8, 14, 12, i, tzinfo=timezone.utc),
                "dataset_id": f"ds-{i}",
            }
            for i in range(3)
        ]
        mock_conn.fetch = AsyncMock(return_value=rows)

        page, next_key = await postgres_store.list_datasets_keyset(["ws-1"], limit=2)

        assert len(page) == 2
        # Resume from the last row the caller actually received, not the probe.
        assert next_key == (datetime(2026, 8, 14, 12, 1, tzinfo=timezone.utc), "ds-1")

    async def test_last_page_has_no_resume_key(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        mock_conn.fetch = AsyncMock(
            return_value=[
                {
                    "metadata": sample_dataset_meta.model_dump(by_alias=True),
                    "created_at": datetime(2026, 8, 14, tzinfo=timezone.utc),
                    "dataset_id": "ds-1",
                }
            ]
        )

        page, next_key = await postgres_store.list_datasets_keyset(["ws-1"], limit=50)

        assert len(page) == 1
        assert next_key is None

    async def test_a_full_final_page_has_no_resume_key(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        # Exactly `limit` rows come back from the limit+1 probe: the page is
        # full, but there is nothing past it, so no phantom next page.
        rows = [
            {
                "metadata": sample_dataset_meta.model_dump(by_alias=True),
                "created_at": datetime(2026, 8, 14, 12, i, tzinfo=timezone.utc),
                "dataset_id": f"ds-{i}",
            }
            for i in range(10)
        ]
        mock_conn.fetch = AsyncMock(return_value=rows)

        page, next_key = await postgres_store.list_datasets_keyset(["ws-1"], limit=10)

        assert len(page) == 10
        assert next_key is None
        assert mock_conn.fetch.call_args[0][-1] == 11

    async def test_hides_expired_and_empty_by_default(self, postgres_store, mock_conn):
        sql = await self._fetch_sql(postgres_store, mock_conn, limit=50)

        where = " ".join(sql.split("WHERE")[1].split("ORDER BY")[0].split())
        # `IS DISTINCT FROM` keeps a legacy blob without a status (NULL column)
        # visible.
        assert "NOT data_expired AND status IS DISTINCT FROM 'empty'" in where
        assert "metadata->>" not in where
        # The planner can only use the partial index idx_dataset_metadata_visible
        # if the query implies its predicate, so the store's WHERE must contain
        # the shipped index's WHERE verbatim. Whether the planner then picks it
        # is database behaviour (a recorded gap).
        up = VISIBLE_INDEX_MIGRATION.read_text().split("-- migrate:down")[0]
        match = re.search(
            r"CREATE INDEX IF NOT EXISTS idx_dataset_metadata_visible\s+"
            r"ON dataset_metadata \([^)]*\)\s+WHERE ([^;]+);",
            up,
        )
        assert match is not None, "the migration's visible-datasets index is missing"
        assert " ".join(match.group(1).split()) in where

    async def test_include_hidden_drops_the_visibility_filter(
        self, postgres_store, mock_conn
    ):
        sql = await self._fetch_sql(
            postgres_store, mock_conn, limit=50, include_hidden=True
        )

        assert "data_expired" not in sql
        assert "'empty'" not in sql
        assert "workspace_id = $1" in sql

    async def test_pushes_source_and_structure_into_sql(
        self, postgres_store, mock_conn
    ):
        sql = await self._fetch_sql(
            postgres_store, mock_conn, limit=50, source="ingest", structure="structured"
        )

        assert "source = $2" in sql
        assert "structure = $3" in sql
        bound = mock_conn.fetch.call_args[0][1:]
        assert "ingest" in bound and "structured" in bound

    async def test_single_workspace_uses_plain_equality(
        self, postgres_store, mock_conn
    ):
        # `= ANY` plans as a bitmap scan, which cannot preserve index order, so
        # the planner sorts every matching row before LIMIT. Equality keeps the
        # ordered index scan that lets LIMIT stop at the page.
        sql = await self._fetch_sql(postgres_store, mock_conn, limit=50)

        assert "workspace_id = $1" in sql
        assert "ANY" not in sql
        assert mock_conn.fetch.call_args[0][1] == "ws-1"

    async def test_multiple_workspaces_match_any(self, postgres_store, mock_conn):
        mock_conn.fetch = AsyncMock(return_value=[])

        await postgres_store.list_datasets_keyset(["ws-1", "ws-2"], limit=50)

        sql = mock_conn.fetch.call_args[0][0]
        assert "ANY($1::text[])" in sql
        assert mock_conn.fetch.call_args[0][1] == ["ws-1", "ws-2"]

    async def test_no_workspaces_short_circuits(self, postgres_store, mock_conn):
        mock_conn.fetch = AsyncMock(return_value=[])

        page, next_key = await postgres_store.list_datasets_keyset([], limit=50)

        assert (page, next_key) == ([], None)
        mock_conn.fetch.assert_not_called()


class TestKeysetIndexMigration:
    """The shipped index must keep matching the keyset query's sort.

    Whether the planner then chooses that index is the database's call and is
    not checked by any suite; this pins only that the two cannot drift apart.
    """

    def test_index_columns_match_the_keyset_order_by(self):
        body = KEYSET_INDEX_MIGRATION.read_text().split("-- migrate:down")[0]
        match = re.search(
            r"CREATE INDEX IF NOT EXISTS idx_dataset_metadata_workspace_created"
            r"\s+ON dataset_metadata \(([^)]*)\)",
            body,
        )
        assert match, f"keyset index missing from {KEYSET_INDEX_MIGRATION.name}"
        index_columns = [col.strip() for col in match.group(1).split(",")]

        sql, _params = PostgresMetadataStore.keyset_query(["ws-1"], limit=50)
        order_by = re.search(r"ORDER BY (.*?)\s+LIMIT", sql, re.S)
        assert order_by
        sort_keys = [key.strip() for key in order_by.group(1).split(",")]

        assert index_columns == ["workspace_id", *sort_keys]
        assert sort_keys == ["created_at DESC", "dataset_id DESC"]


class TestAtomicUpdates:
    """Tests verifying row-level locking in read-modify-write paths."""

    @pytest.mark.asyncio
    async def test_update_status_uses_for_update(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """update_status acquires FOR UPDATE lock before writing."""
        mock_conn.fetchrow = AsyncMock(
            return_value={"metadata": sample_dataset_meta.model_dump(by_alias=True)}
        )
        mock_conn.execute = AsyncMock()

        from fangorn.heartwood.enums import DatasetStatus
        from fangorn.heartwood.models import DatasetStatusUpdate

        update = DatasetStatusUpdate(status=DatasetStatus.COMPLETE)
        result = await postgres_store.update_status(
            "workspace-1", "test-dataset", update
        )

        assert result is not None
        assert result.status == DatasetStatus.COMPLETE

        select_sql = mock_conn.fetchrow.call_args[0][0]
        assert "FOR UPDATE" in select_sql
        assert "workspace_id" in select_sql

    @pytest.mark.asyncio
    async def test_update_status_not_found(self, postgres_store, mock_conn):
        """update_status returns None when dataset doesn't exist."""
        mock_conn.fetchrow = AsyncMock(return_value=None)

        from fangorn.heartwood.enums import DatasetStatus
        from fangorn.heartwood.models import DatasetStatusUpdate

        update = DatasetStatusUpdate(status=DatasetStatus.COMPLETE)
        result = await postgres_store.update_status("workspace-1", "missing", update)

        assert result is None

    @pytest.mark.asyncio
    async def test_update_annotations_uses_for_update(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """update_annotations acquires FOR UPDATE lock before writing."""
        mock_conn.fetchrow = AsyncMock(
            return_value={"metadata": sample_dataset_meta.model_dump(by_alias=True)}
        )
        mock_conn.execute = AsyncMock()

        annotations = [{"key": "priority", "value": "high", "namespace": "tag"}]
        result = await postgres_store.update_annotations(
            "workspace-1", "test-dataset", annotations
        )

        assert result is not None
        select_sql = mock_conn.fetchrow.call_args[0][0]
        assert "FOR UPDATE" in select_sql

    @pytest.mark.asyncio
    async def test_update_annotations_not_found(self, postgres_store, mock_conn):
        """update_annotations returns None when dataset doesn't exist."""
        mock_conn.fetchrow = AsyncMock(return_value=None)

        result = await postgres_store.update_annotations(
            "workspace-1", "missing", [{"key": "k", "value": "v", "namespace": "tag"}]
        )
        assert result is None

    @pytest.mark.asyncio
    async def test_atomic_update_applies_mutate_under_lock(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """atomic_update holds FOR UPDATE lock while applying mutate callback."""
        mock_conn.fetchrow = AsyncMock(
            return_value={"metadata": sample_dataset_meta.model_dump(by_alias=True)}
        )
        mock_conn.execute = AsyncMock()

        async def set_title(meta):
            meta.title = "Mutated"
            return meta

        result = await postgres_store.atomic_update(
            "workspace-1", "test-dataset", set_title
        )

        assert result is not None
        assert result.title == "Mutated"

        select_sql = mock_conn.fetchrow.call_args[0][0]
        assert "FOR UPDATE" in select_sql
        mock_conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_atomic_update_not_found(self, postgres_store, mock_conn):
        """atomic_update returns None without calling mutate when row missing."""
        mock_conn.fetchrow = AsyncMock(return_value=None)

        called = False

        async def should_not_run(meta):
            nonlocal called
            called = True
            return meta

        result = await postgres_store.atomic_update(
            "workspace-1", "missing", should_not_run
        )

        assert result is None
        assert not called

    @pytest.mark.asyncio
    async def test_merge_annotations_upserts_under_lock(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """merge_annotations reads, merges, and writes inside FOR UPDATE."""
        sample_dataset_meta.annotations = [
            Annotation(key="tag", value="old"),
        ]
        mock_conn.fetchrow = AsyncMock(
            return_value={"metadata": sample_dataset_meta.model_dump(by_alias=True)}
        )
        mock_conn.execute = AsyncMock()

        patches = [
            AnnotationPatch(key="tag", value="new"),
            AnnotationPatch(key="label", value="important"),
        ]
        result = await postgres_store.merge_annotations(
            "workspace-1", "test-dataset", patches
        )

        assert result is not None
        select_sql = mock_conn.fetchrow.call_args[0][0]
        assert "FOR UPDATE" in select_sql
        assert len(result.annotations) == 3

    @pytest.mark.asyncio
    async def test_merge_annotations_delete_by_key(
        self, postgres_store, mock_conn, sample_dataset_meta
    ):
        """merge_annotations with value=None removes all matching keys."""
        sample_dataset_meta.annotations = [
            Annotation(key="tag", value="a"),
            Annotation(key="tag", value="b"),
            Annotation(key="label", value="keep"),
        ]
        mock_conn.fetchrow = AsyncMock(
            return_value={"metadata": sample_dataset_meta.model_dump(by_alias=True)}
        )
        mock_conn.execute = AsyncMock()

        patches = [AnnotationPatch(key="tag", value=None)]
        result = await postgres_store.merge_annotations(
            "workspace-1", "test-dataset", patches
        )

        assert result is not None
        assert len(result.annotations) == 1
        assert result.annotations[0].key == "label"


@pytest.mark.asyncio
class TestSearchDatasets:
    """search_datasets must hide and order rows the way list and count do."""

    async def _fetch_sqls(self, store, conn, **kwargs):
        conn.fetch = AsyncMock(return_value=[])
        await store.search_datasets(["ws-1"], **kwargs)
        return [c.args[0] for c in conn.fetch.call_args_list]

    async def test_browse_hides_empty_and_expired(self, postgres_store, mock_conn):
        (sql,) = await self._fetch_sqls(postgres_store, mock_conn)

        assert PostgresMetadataStore._VISIBLE_ONLY_SQL in sql

    async def test_query_hides_empty_and_expired(self, postgres_store, mock_conn):
        # AND attempt, then the OR fallback — both must filter.
        sqls = await self._fetch_sqls(postgres_store, mock_conn, query="roads")

        assert len(sqls) == 2
        assert all(PostgresMetadataStore._VISIBLE_ONLY_SQL in sql for sql in sqls)

    async def test_browse_orders_by_a_total_key(self, postgres_store, mock_conn):
        # created_at alone ties on a burst of writes, so offset pages repeat or
        # skip rows. The key is (workspace_id, dataset_id) and search spans
        # workspaces, so both break the tie.
        (sql,) = await self._fetch_sqls(postgres_store, mock_conn)

        assert "ORDER BY created_at DESC, dataset_id DESC, workspace_id DESC" in sql

    async def test_ranked_orders_by_a_total_key(self, postgres_store, mock_conn):
        sqls = await self._fetch_sqls(postgres_store, mock_conn, query="roads")

        # The page is cut on the total key, then re-sorted on it after the
        # metadata join, which does not preserve order.
        assert all(
            "ORDER BY raw_score DESC, created_at DESC, dataset_id DESC, "
            "workspace_id DESC"
            in " ".join(sql.split())
            and "ORDER BY p.raw_score DESC, p.created_at DESC, p.dataset_id DESC, "
            "p.workspace_id DESC"
            in " ".join(sql.split())
            for sql in sqls
        )

    async def test_ranks_with_ts_rank_not_cover_density(
        self, postgres_store, mock_conn
    ):
        # ts_rank_cd scores every match ~80x slower on multi-word queries.
        sqls = await self._fetch_sqls(postgres_store, mock_conn, query="roads")

        assert all("ts_rank(" in sql and "ts_rank_cd" not in sql for sql in sqls)
