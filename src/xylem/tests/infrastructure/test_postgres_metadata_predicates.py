"""The dataset-metadata store filters on promoted columns, not JSONB probes.

``status``, ``data_expired``, ``source`` and ``structure`` are STORED generated
columns on ``xylem.dataset_metadata`` (20261026001301), derived by PostgreSQL
from the ``metadata`` blob. Filtering on them lets the planner use their indexes;
a ``metadata->>'k'`` probe can use none. These tests pin that every WHERE
fragment the store builds targets the columns, that filter values bind as
parameters against them, and — statically — that no JSONB probe of the blob is
left in the module's SQL for a later edit to copy. They also pin the write
side: the store writes only the blob, carrying the values the generated columns
derive from, and reads map rows back from the blob alone.

What covers the database's side instead:

- ``packages/tests/migrations/test_promote_dataset_metadata_columns.py`` (the
  migrations:sql job): ``test_backfills_existing_rows`` and
  ``test_columns_follow_the_blob`` check the generated columns match the blob,
  including a legacy ``{}`` blob giving a NULL ``status``;
  ``test_the_visibility_predicate_hides_expired_and_empty`` runs the exact
  predicate and shows the legacy row stays visible; ``test_ships_the_indexes``
  confirms ``idx_dataset_metadata_visible`` exists with its WHERE clause.
- ``packages/tests/integration``: ``components/xylem/test_datasets.py`` shows a
  created dataset appears in the listing; ``capabilities/data/
  test_large_workspace_bounded.py`` shows the total is at least the number of
  (all visible) seeded datasets.

Known gaps — no suite checks these:

- the planner choosing ``idx_dataset_metadata_visible`` with no Sort for the
  visible keyset listing (the former EXPLAIN test); only the predicate text
  agreeing with the shipped index is checked, in ``tests/workspace/
  test_postgres.py``;
- the store's own SQL running end to end against the generated columns: no
  integration test seeds expired or EMPTY datasets and checks GET /datasets
  (offset and keyset), its total, or that EMPTY rows stay findable through
  /datasets/search while expired ones do not;
- exact count semantics (matching the listing, spanning several workspaces,
  ``include_hidden``), and seeded source/structure filters on GET /datasets and
  /datasets/search;
- a status moved to EMPTY through ``atomic_update`` dropping the dataset out of
  the listing (the column following the rewritten blob);
- a legacy blob (stray keys, old ``version``) round-tripping through the real
  driver and jsonb codec.

Dataset search by file name: the query is pinned here only as text — it calls
``xylem.split_search_terms`` on the bound term. That the function splits
"IR-2026-0417.pdf" the way the trigger indexes it is checked by
``packages/tests/migrations/test_dataset_search_terms.py``; that an uploaded
document is then found by the words of its file name, by
``packages/tests/integration/components/xylem/test_dataset_search.py``.
"""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.heartwood.models import DatasetStatusUpdate
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.infrastructure.persistence import postgres_metadata
from fangorn.xylem.infrastructure.persistence.postgres_metadata import (
    PostgresMetadataStore,
)

WS = "ws-visibility"

_SEARCH_INDEX_MIGRATION = (
    Path(__file__).resolve().parents[4]
    / "packages/infrastructure/helm/fangorn/db/migrations"
    / "20261114000001_index_dataset_metadata_search.sql"
)


@pytest.fixture
def conn() -> AsyncMock:
    """A connection whose reads return nothing, so only the SQL is observed."""
    connection = AsyncMock()
    connection.fetch = AsyncMock(return_value=[])
    connection.fetchval = AsyncMock(return_value=0)
    # asyncpg's transaction() is a sync call returning an async context manager.
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    connection.transaction = MagicMock(return_value=transaction)
    return connection


@pytest.fixture
def store(conn: AsyncMock) -> PostgresMetadataStore:
    """The store over a mocked pool handing out ``conn``."""
    pool = MagicMock()
    acquire = AsyncMock()
    acquire.__aenter__.return_value = conn
    acquire.__aexit__.return_value = None
    pool.acquire.return_value = acquire
    return PostgresMetadataStore(pool=pool)


def _meta(
    dataset_id: str,
    *,
    source: str = "esri",
    structure: DataStructure = DataStructure.STRUCTURED,
    status: DatasetStatus = DatasetStatus.COMPLETE,
    data_expired: bool = False,
) -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id=dataset_id,
        workspace_id=WS,
        source=source,
        structure=structure,
        status=status,
        data_expired=data_expired,
        title=f"{dataset_id} earthquakes",
    )


def _sql_string_literals() -> list[str]:
    """Every string literal in the store module that is not a docstring."""
    tree = ast.parse(inspect.getsource(postgres_metadata))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


class TestVisibilityPredicate:
    def test_targets_the_promoted_columns(self) -> None:
        """Same text as the partial index predicate, so the planner matches it."""
        assert PostgresMetadataStore._VISIBLE_ONLY_SQL == (
            "NOT data_expired AND status IS DISTINCT FROM 'empty'"
        )

    def test_search_index_shares_the_predicate_and_the_columns(self) -> None:
        """20261114000001 indexes search on the same predicate and columns.

        Upstream wrote these indexes over JSONB probes; the fork's store filters
        on the promoted columns, so a JSONB predicate would never be chosen.
        """
        sql = " ".join(
            _SEARCH_INDEX_MIGRATION.read_text().split("-- migrate:down")[0].split()
        )
        assert (
            "idx_dataset_metadata_search_visible ON dataset_metadata USING GIN "
            f"(search_vector) WHERE {PostgresMetadataStore._VISIBLE_ONLY_SQL};"
        ) in sql
        assert (
            "( workspace_id, source, structure, created_at DESC, dataset_id DESC )"
        ) in sql
        assert "metadata->>" not in sql.split("CREATE INDEX", 1)[1]

    def test_is_null_safe_on_status(self) -> None:
        """A legacy blob without ``status`` yields a NULL column; ``<>`` would
        drop it from every listing."""
        assert "<>" not in PostgresMetadataStore._VISIBLE_ONLY_SQL


class TestFilters:
    def test_source_and_structure_bind_to_columns(self) -> None:
        where, params = PostgresMetadataStore._filters(
            ["ws-1"], include_hidden=False, source="esri", structure="structured"
        )

        assert where == [
            "workspace_id = $1",
            PostgresMetadataStore._VISIBLE_ONLY_SQL,
            "source = $2",
            "structure = $3",
        ]
        assert params == ["ws-1", "esri", "structured"]

    def test_include_hidden_drops_only_the_visibility_predicate(self) -> None:
        where, params = PostgresMetadataStore._filters(
            ["ws-1", "ws-2"], include_hidden=True, source=None, structure="blob"
        )

        assert where == ["workspace_id = ANY($1::text[])", "structure = $2"]
        assert params == [["ws-1", "ws-2"], "blob"]


class TestQueries:
    async def test_count_reuses_the_visibility_predicate(self, store, conn) -> None:
        await store.count_datasets(["ws-1"])

        sql = conn.fetchval.call_args[0][0]
        assert PostgresMetadataStore._VISIBLE_ONLY_SQL in sql
        assert "metadata->" not in sql

    async def test_list_filters_on_columns(self, store, conn) -> None:
        await store.list_datasets("ws-1", source="esri", structure="structured")

        sql, *params = conn.fetch.call_args[0]
        assert "source = $2" in sql and "structure = $3" in sql
        assert "metadata->" not in sql
        assert params[:3] == ["ws-1", "esri", "structured"]

    async def test_keyset_filters_on_columns(self, store, conn) -> None:
        await store.list_datasets_keyset(
            ["ws-1"], limit=10, source="esri", structure="structured"
        )

        sql = conn.fetch.call_args[0][0]
        assert PostgresMetadataStore._VISIBLE_ONLY_SQL in sql
        assert "metadata->" not in sql

    async def test_search_filters_on_columns(self, store, conn) -> None:
        await store.search_datasets(
            ["ws-1"], query=None, dataset_type="structured", source="esri"
        )

        sql, *params = conn.fetch.call_args[0]
        assert "NOT data_expired" in sql
        assert "structure = $2" in sql and "source = $3" in sql
        assert "metadata->" not in sql
        assert params[:3] == [["ws-1"], "structured", "esri"]

    async def test_search_query_goes_through_the_shared_split_function(
        self, store, conn
    ) -> None:
        await store.search_datasets(["ws-1"], query="IR-2026-0417.pdf")

        # No AND match, so the store falls back to the OR query.
        (and_sql, *and_params), (or_sql, *or_params) = (
            call.args for call in conn.fetch.call_args_list
        )
        assert (
            "websearch_to_tsquery('english', xylem.split_search_terms($2))" in and_sql
        )
        assert "plainto_tsquery('english', xylem.split_search_terms($2))" in or_sql
        assert "IR-2026-0417.pdf" not in and_sql + or_sql
        assert and_params[:2] == or_params[:2] == [["ws-1"], "IR-2026-0417.pdf"]


@pytest.mark.asyncio
class TestWritePath:
    """The store writes only the blob; the generated columns derive from it."""

    @pytest.mark.parametrize(
        ("meta", "columns"),
        [
            (_meta("visible-esri"), ("complete", False, "esri", "structured")),
            (
                _meta("visible-ogc-blob", source="ogc", structure=DataStructure.BLOB),
                ("complete", False, "ogc", "blob"),
            ),
            (
                _meta("expired", data_expired=True),
                ("complete", True, "esri", "structured"),
            ),
            (
                _meta("empty", status=DatasetStatus.EMPTY),
                ("empty", False, "esri", "structured"),
            ),
        ],
    )
    async def test_put_binds_the_values_the_columns_derive_from(
        self, store, conn, meta, columns
    ) -> None:
        await store.put_dataset(WS, meta)

        sql, workspace_id, dataset_id, blob = conn.execute.call_args.args
        assert "(workspace_id, dataset_id, metadata)" in sql
        assert (workspace_id, dataset_id) == (WS, meta.id)
        # Through the shared codec's encoder (a bare json.dumps): this is the
        # JSON text the generated columns' metadata->>'k' reads.
        encoded = json.loads(json.dumps(blob))
        assert (
            encoded["status"],
            encoded["data_expired"],
            encoded["source"],
            encoded["structure"],
        ) == columns

    async def test_put_never_writes_a_generated_column(self, store, conn) -> None:
        """PostgreSQL rejects a direct write to a generated column."""
        await store.put_dataset(WS, _meta("visible-esri"))

        sql = conn.execute.call_args.args[0]
        assert "metadata = EXCLUDED.metadata" in sql
        for column in ("status", "data_expired", "source", "structure"):
            assert f"{column} =" not in sql

    async def test_blob_carries_the_schema_version(self, store, conn) -> None:
        await store.put_dataset(WS, _meta("visible-esri"))

        assert conn.execute.call_args.args[-1]["schema_version"] == 1

    async def test_a_status_update_rewrites_the_blob_under_lock(
        self, store, conn
    ) -> None:
        """atomic_update rewrites the blob only; the column follows it.

        The locked read and the write must both happen inside the transaction,
        or the FOR UPDATE lock is gone before the write lands.
        """
        conn.fetchrow = AsyncMock(
            return_value={"metadata": _meta("visible-esri").model_dump(by_alias=True)}
        )
        order = MagicMock()
        transaction = conn.transaction.return_value
        order.attach_mock(transaction.__aenter__, "enter")
        order.attach_mock(conn.fetchrow, "fetchrow")
        order.attach_mock(conn.execute, "execute")
        order.attach_mock(transaction.__aexit__, "exit")

        result = await store.update_status(
            WS, "visible-esri", DatasetStatusUpdate(status=DatasetStatus.EMPTY)
        )

        conn.transaction.assert_called_once_with()
        assert [c[0] for c in order.mock_calls] == [
            "enter",
            "fetchrow",
            "execute",
            "exit",
        ]
        select_sql, *select_params = conn.fetchrow.call_args.args
        assert "FOR UPDATE" in select_sql
        assert select_params == [WS, "visible-esri"]
        write_sql, *write_params = conn.execute.call_args.args
        assert write_sql.startswith("INSERT INTO dataset_metadata")
        assert "status =" not in write_sql
        assert write_params[:2] == [WS, "visible-esri"]
        assert json.loads(json.dumps(write_params[2]))["status"] == "empty"
        assert result is not None and result.status == DatasetStatus.EMPTY


@pytest.mark.asyncio
class TestReadPath:
    async def test_count_spans_workspaces_with_the_listing_predicate(
        self, store, conn
    ) -> None:
        conn.fetchval = AsyncMock(return_value=2)

        assert await store.count_datasets([WS, "other"]) == 2

        sql, *params = conn.fetchval.call_args.args
        assert "workspace_id = ANY($1::text[])" in sql
        assert PostgresMetadataStore._VISIBLE_ONLY_SQL in sql
        assert params == [[WS, "other"]]

    async def test_count_include_hidden_drops_the_predicate(self, store, conn) -> None:
        await store.count_datasets([WS], include_hidden=True)

        sql, *params = conn.fetchval.call_args.args
        assert "data_expired" not in sql and "status" not in sql
        assert params == [WS]

    async def test_search_hides_the_same_rows_as_the_listings(
        self, store, conn
    ) -> None:
        """Search applies the listing predicate, so EMPTY rows are hidden too."""
        await store.search_datasets([WS])

        sql, *params = conn.fetch.call_args.args
        assert PostgresMetadataStore._VISIBLE_ONLY_SQL in sql
        assert params == [[WS], 20, 0]

    async def test_search_maps_rows_to_meta_and_score(self, store, conn) -> None:
        conn.fetch = AsyncMock(
            return_value=[
                {
                    "metadata": _meta(
                        "visible-ogc-blob", source="ogc", structure=DataStructure.BLOB
                    ).model_dump(by_alias=True),
                    "relevance_score": 1,
                }
            ]
        )

        ((meta, score),) = await store.search_datasets(
            [WS], dataset_type="blob", source="ogc"
        )

        assert meta.id == "visible-ogc-blob"
        assert meta.structure == DataStructure.BLOB
        assert score == 1.0 and isinstance(score, float)

    async def test_a_legacy_blob_with_stray_keys_still_loads(self, store, conn) -> None:
        """Closing the schema must not strand rows written while it was open."""
        conn.fetch = AsyncMock(
            return_value=[
                {
                    "metadata": {
                        "id": "legacy",
                        "workspace_id": WS,
                        "version": 3,
                        "stray": "x",
                    }
                }
            ]
        )

        (meta,) = await store.list_datasets(WS)

        assert meta.id == "legacy"
        assert meta.schema_version == 1
        assert "stray" not in meta.model_dump()


def test_no_jsonb_probe_of_the_blob_remains_in_store_sql() -> None:
    """Any ``metadata->>`` / ``metadata->`` in the store's SQL is an unindexed
    probe of a field that should be — or already is — a column."""
    offenders = [s for s in _sql_string_literals() if "metadata->" in s]

    assert offenders == []
