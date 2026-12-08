"""The lineage store and dataset delete against the shipped lineage FKs.

``20261026001402`` ties ``dataset_lineage`` and ``dataset_reads`` to
``dataset_metadata`` and ``tool_invocations`` with ``ON DELETE CASCADE``. Two
things only the real schema can show:

- the delete path (``ObjectCatalogueService.delete`` -> ``delete_dataset``) cleans a
  dataset's edges and reads through the cascade alone, while the
  ``tool_invocations`` audit row survives;
- ``PostgresLineageStore.record_invocation`` no longer trips an FK: an input id
  inferred from arguments that the catalogue does not hold is skipped rather
  than aborting the whole invocation's transaction, and a dataset held only by
  another workspace is never attributed to it.

The stores run as the service does — ``xylem_user`` with ``search_path`` xylem —
over the schema ``dbmate up`` builds (``dbmate_harness``). Locally:

    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations/test_lineage_store_cascade.py
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import asyncpg
import pytest

from fangorn.heartwood.db import build_pool
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService
from fangorn.xylem.infrastructure.persistence.lineage_queries import (
    PostgresLineageStore,
)
from fangorn.xylem.infrastructure.persistence.postgres_metadata import (
    PostgresMetadataStore,
)
from packages.tests.migrations.dbmate_harness import (
    SERVICE_PASSWORD,
    dsn_for,
    managed_db,
)

WS = "ws-lineage"

#: The schema as it ships: every migration applied.
database = managed_db(migrated=True)


@pytest.fixture
async def metadata(database) -> AsyncIterator[PostgresMetadataStore]:
    pool = await build_pool(
        dsn_for(database, user="xylem_user", password=SERVICE_PASSWORD),
        search_path="xylem",
        max_size=2,
    )
    try:
        yield PostgresMetadataStore(pool)
    finally:
        await pool.close()


@pytest.fixture
def lineage(metadata) -> PostgresLineageStore:
    """Shares the metadata store's pool, as ``create_app`` wires it."""
    return PostgresLineageStore(pool=metadata.pool)


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


async def _dataset(
    metadata: PostgresMetadataStore, dataset_id: str, workspace_id: str = WS
) -> None:
    await metadata.put_dataset(
        workspace_id, WorkspaceObjectMeta(id=dataset_id, workspace_id=workspace_id)
    )


async def _edges(conn: asyncpg.Connection) -> set[tuple[str, str, str, str]]:
    return {
        (r["invocation_id"], r["dataset_id"], r["direction"], r["home"])
        for r in await conn.fetch(
            "SELECT invocation_id, dataset_id, direction, "
            "dataset_workspace_id AS home FROM xylem.dataset_lineage"
        )
    }


async def _reads(conn: asyncpg.Connection) -> set[tuple[str, str]]:
    return {
        (r["invocation_id"], r["dataset_id"])
        for r in await conn.fetch(
            "SELECT invocation_id, dataset_id FROM xylem.dataset_reads"
        )
    }


async def _invocations(conn: asyncpg.Connection) -> set[str]:
    return {r["id"] for r in await conn.fetch("SELECT id FROM xylem.tool_invocations")}


async def _record(lineage: PostgresLineageStore, **overrides) -> None:
    kwargs = {
        "workspace_id": WS,
        "invocation_id": "inv-1",
        "execution_id": "exec-1",
        "server_id": "roots-platform-analytics",
        "tool_name": "RunSQLQuery",
        "input_dataset_ids": [],
        "output_dataset_ids": [],
        **overrides,
    }
    await lineage.record_invocation(**kwargs)


class TestDeleteCascades:
    async def test_catalogue_delete_drops_edges_and_reads_but_keeps_the_audit(
        self, metadata, lineage, conn
    ):
        await _dataset(metadata, "ds-src")
        await _dataset(metadata, "ds-out")
        await _record(
            lineage,
            input_dataset_ids=["ds-src"],
            output_dataset_ids=["ds-out"],
            read_dataset_ids=["ds-src"],
        )
        catalogue = ObjectCatalogueService(handler=AsyncMock(), metadata_store=metadata)

        assert await catalogue.delete(WS, "ds-src") is True

        # The deleted dataset's edge and read are gone with it; the other
        # endpoint's edge stays, and so does the call that made them.
        assert await _edges(conn) == {("inv-1", "ds-out", "output", WS)}
        assert await _reads(conn) == set()
        assert await _invocations(conn) == {"inv-1"}

    async def test_deleting_an_invocation_drops_its_edges_and_reads(
        self, metadata, lineage, conn
    ):
        await _dataset(metadata, "ds-out")
        await _record(
            lineage, output_dataset_ids=["ds-out"], read_dataset_ids=["ds-out"]
        )

        await conn.execute("DELETE FROM xylem.tool_invocations WHERE id = 'inv-1'")

        assert await _edges(conn) == set()
        assert await _reads(conn) == set()


class TestRecordInvocation:
    async def test_an_uncatalogued_input_is_skipped_not_fatal(
        self, metadata, lineage, conn
    ):
        """Inferred parents (e.g. a bare ``*_location`` arg) may name nothing.

        The edge cannot satisfy the FK, so it is skipped — the invocation, its
        real edges and its reads must still land in the same transaction.
        """
        await _dataset(metadata, "ds-src")
        await _dataset(metadata, "ds-out")

        await _record(
            lineage,
            input_dataset_ids=["ds-src", "not-a-dataset"],
            output_dataset_ids=["ds-out"],
            read_dataset_ids=["ds-out", "not-a-dataset"],
        )

        assert await _invocations(conn) == {"inv-1"}
        assert await _edges(conn) == {
            ("inv-1", "ds-src", "input", WS),
            ("inv-1", "ds-out", "output", WS),
        }
        assert await _reads(conn) == {("inv-1", "ds-out")}

    async def test_another_workspaces_dataset_is_never_attributed(
        self, metadata, lineage, conn
    ):
        """Resolution is bounded by the writing workspace, the only one a call
        reads."""
        await _dataset(metadata, "ds-elsewhere", workspace_id="ws-private")

        await _record(lineage, input_dataset_ids=["ds-elsewhere"])

        assert await _edges(conn) == set()

    async def test_re_recording_is_idempotent(self, metadata, lineage, conn):
        await _dataset(metadata, "ds-out")

        for _ in range(2):
            await _record(
                lineage, output_dataset_ids=["ds-out"], read_dataset_ids=["ds-out"]
            )

        assert await _edges(conn) == {("inv-1", "ds-out", "output", WS)}
        assert await _reads(conn) == {("inv-1", "ds-out")}
