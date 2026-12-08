"""ObjectCatalogueService.read_rows_by_key: the scope-checked point lookup.

Runs the real SQL against an in-memory DuckDB over a local parquet file; only
the storage-scope check (which needs an S3 URI) is stubbed.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import duckdb
import pytest

from fangorn.heartwood.enums import DataStructure
from fangorn.xylem.domain.exceptions import (
    DatasetColumnsMissingException,
    ObjectLocationDeniedException,
)
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services import ObjectCatalogueService

ROWS_SQL = '''
SELECT * FROM (VALUES
  ('a', 1, 'first'),
  ('b', 2, 'second'),
  ('c', 3, 'third')
) AS t(id, n, "odd ""name""")
'''


class _DuckPool:
    def __init__(self) -> None:
        self.conn = duckdb.connect()
        self.workspace_ids: list[str | None] = []

    async def query(self, sql, params=None, result_type=None, *, workspace_id=None):
        self.workspace_ids.append(workspace_id)
        result = self.conn.execute(sql, params) if params else self.conn.execute(sql)
        return result.df() if result_type is None else result.fetchall()


@pytest.fixture
def meta() -> WorkspaceObjectMeta:
    return WorkspaceObjectMeta(
        id="rows",
        workspace_id="ws-1",
        structure=DataStructure.STRUCTURED,
        source="test",
        title="rows",
        location="s3://bucket/ws-1/rows.parquet",
    )


@pytest.fixture
def catalogue(tmp_path: Path):
    path = tmp_path / "rows.parquet"
    duckdb.connect().execute(f"COPY ({ROWS_SQL}) TO '{path}' (FORMAT parquet)")
    service = ObjectCatalogueService(
        handler=MagicMock(bucket="bucket"),
        metadata_store=MagicMock(),
        query_service=MagicMock(pool=_DuckPool()),
    )
    with patch(
        "fangorn.xylem.domain.services.catalogue.workspace_read_expr",
        return_value=f"read_parquet('{path}')",
    ):
        yield service


class TestReadRowsByKey:
    async def test_every_read_runs_as_the_owning_workspace(self, catalogue, meta):
        await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["a"], columns=["n"]
        )

        pool = catalogue.query_service.pool
        assert pool.workspace_ids == ["ws-1", "ws-1"]

    async def test_returns_the_matching_rows_with_the_requested_columns(
        self, catalogue, meta
    ):
        rows = await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["a", "c"], columns=["id", "n"]
        )

        assert sorted(rows, key=lambda r: r["id"]) == [
            {"id": "a", "n": 1},
            {"id": "c", "n": 3},
        ]

    async def test_the_key_column_is_always_returned(self, catalogue, meta):
        rows = await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["b"], columns=["n"]
        )

        assert rows == [{"id": "b", "n": 2}]

    async def test_unknown_keys_have_no_row(self, catalogue, meta):
        rows = await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["zz"], columns=["n"]
        )

        assert rows == []

    async def test_optional_columns_the_object_lacks_are_omitted(self, catalogue, meta):
        rows = await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["a"], columns=["n", "not_there"]
        )

        assert rows == [{"id": "a", "n": 1}]

    async def test_column_names_are_quoted_as_identifiers(self, catalogue, meta):
        rows = await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["a"], columns=['odd "name"']
        )

        assert rows == [{"id": "a", 'odd "name"': "first"}]

    async def test_keys_are_bound_not_spliced(self, catalogue, meta):
        rows = await catalogue.read_rows_by_key(
            meta, key_column="id", keys=["x' OR '1'='1", "a') --"], columns=["n"]
        )

        assert rows == []


class TestRefusals:
    async def test_a_missing_key_column_is_refused(self, catalogue, meta):
        with pytest.raises(DatasetColumnsMissingException) as raised:
            await catalogue.read_rows_by_key(
                meta, key_column="block_id", keys=["a"], columns=["n"]
            )

        assert raised.value.missing == ["block_id"]
        assert raised.value.dataset_id == "rows"

    async def test_every_missing_required_column_is_named(self, catalogue, meta):
        with pytest.raises(DatasetColumnsMissingException) as raised:
            await catalogue.read_rows_by_key(
                meta,
                key_column="id",
                keys=["a"],
                columns=["n"],
                required=frozenset({"n", "page", "bbox_left"}),
            )

        assert raised.value.missing == ["bbox_left", "page"]

    async def test_a_location_outside_the_workspace_is_refused(self, meta):
        service = ObjectCatalogueService(
            handler=MagicMock(bucket="bucket"),
            metadata_store=MagicMock(),
            query_service=MagicMock(pool=_DuckPool()),
        )
        with patch(
            "fangorn.xylem.domain.services.catalogue.workspace_read_expr",
            side_effect=ObjectLocationDeniedException("outside workspace"),
        ):
            with pytest.raises(ObjectLocationDeniedException):
                await service.read_rows_by_key(
                    meta, key_column="id", keys=["a"], columns=["n"]
                )
