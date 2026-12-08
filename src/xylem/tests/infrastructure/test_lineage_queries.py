"""Unit tests for PostgresLineageStore's SQL — against a fake asyncpg pool.

These pin the parts of each query our code owns: the SQL text (joins, filters,
ORDER BY keys), which values are bound to which positional parameter, and how
result rows are mapped back. How PostgreSQL evaluates that SQL is the
database's, and only part of it is exercised by an integration suite:

- ``packages/tests/integration/components/xylem/test_lineage.py`` covers the
  write/read round trip of dataset reads under a named execution (the execution
  filter) and that both writes of a revised artifact are recorded as producers.

Known gaps — database behaviour no suite currently checks:

- ``get_read_dataset_ids`` workspace scoping: no integration test shows that a
  read recorded in another workspace is left out of ``/lineage/artifact``
  parents (``TestLineageWorkspaceIsolation`` only checks ``GET /lineage/{id}``).
- ``get_read_dataset_ids`` ordering: ``/lineage/artifact`` turns parents into
  edges, so the read order is not observable end to end.
- ``producing_invocation_id`` newest-write-wins: no integration test asserts the
  provenance parents land on the newer of two producing writes, nor the
  ``invocation_id DESC`` tiebreak on equal timestamps, nor the ``started_at``
  fallback when ``completed_at`` is NULL.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from fangorn.xylem.infrastructure.persistence.lineage_queries import (
    PostgresLineageStore,
)

WS = "ws-reads"
EXEC = "exec-reads"
DS = "ds-artifact"


class _FakeConnection:
    """Records every fetch/fetchrow call and returns canned results."""

    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        row: dict[str, Any] | None = None,
    ) -> None:
        self.rows = rows or []
        self.row = row
        self.fetch_calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fetchrow_calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.fetch_calls.append((sql, args))
        return self.rows

    async def fetchrow(self, sql: str, *args: Any) -> dict[str, Any] | None:
        self.fetchrow_calls.append((sql, args))
        return self.row


class _FakeAcquire:
    def __init__(self, pool: _FakePool) -> None:
        self._pool = pool

    async def __aenter__(self) -> _FakeConnection:
        return self._pool.conn

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakePool:
    """The ``pool.acquire()`` surface PostgresLineageStore uses."""

    def __init__(self, conn: _FakeConnection) -> None:
        self.conn = conn
        self.acquire_count = 0

    def acquire(self) -> _FakeAcquire:
        self.acquire_count += 1
        return _FakeAcquire(self)


def _squash(sql: str) -> str:
    """Collapse whitespace so assertions are layout-independent."""
    return re.sub(r"\s+", " ", sql).strip()


def _order_by_keys(sql: str) -> tuple[list[str], str]:
    """Split the ORDER BY clause into its keys at top-level commas.

    Args:
        sql: The query text.

    Returns:
        The ORDER BY keys in order, and whatever follows them (e.g. ``LIMIT 1``).
    """
    tail = _squash(sql).split("ORDER BY", 1)[1].strip()
    trailer = ""
    limit = re.search(r"\sLIMIT\s", f" {tail}")
    if limit:
        trailer = tail[limit.start() :].strip()
        tail = tail[: limit.start()].strip()
    keys: list[str] = []
    depth = 0
    current = ""
    for char in tail:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if char == "," and depth == 0:
            keys.append(current.strip())
            current = ""
        else:
            current += char
    keys.append(current.strip())
    return keys, trailer


def _store(
    rows: list[dict[str, Any]] | None = None,
    row: dict[str, Any] | None = None,
) -> tuple[PostgresLineageStore, _FakeConnection, _FakePool]:
    conn = _FakeConnection(rows=rows, row=row)
    pool = _FakePool(conn)
    return PostgresLineageStore(pool), conn, pool  # type: ignore[arg-type]


class TestGetReadDatasetIds:
    @pytest.mark.asyncio
    async def test_returns_reads_in_pull_order_across_calls(self) -> None:
        """Reads are ordered oldest-first in SQL, and the store keeps the row
        order fetch returned rather than re-sorting."""
        store, conn, _pool = _store(
            rows=[
                {"dataset_id": "ds-late-name-but-early"},
                {"dataset_id": "ds-a"},
            ]
        )

        got = await store.get_read_dataset_ids([WS], [EXEC])

        assert got == ["ds-late-name-but-early", "ds-a"]
        (sql, _args), *rest = conn.fetch_calls
        assert rest == []
        assert _squash(sql).endswith("ORDER BY dr.created_at, dr.dataset_id")

    @pytest.mark.asyncio
    async def test_same_timestamp_falls_back_to_dataset_id(self) -> None:
        """Reads written in one call share created_at, so dataset_id is the
        second (and last) sort key — the order is deterministic."""
        store, conn, _pool = _store()

        await store.get_read_dataset_ids([WS], [EXEC])

        keys, trailer = _order_by_keys(conn.fetch_calls[0][0])
        assert keys == ["dr.created_at", "dr.dataset_id"]
        assert trailer == ""

    @pytest.mark.asyncio
    async def test_reads_credited_only_through_the_invocations_execution(
        self,
    ) -> None:
        """A read counts for an execution only via its invocation's
        execution_id: the read joins tool_invocations on (workspace, id) and the
        execution scope is bound as $2."""
        store, conn, _pool = _store()
        execution_ids = [EXEC, "exec-2"]

        await store.get_read_dataset_ids([WS], execution_ids)

        sql, args = conn.fetch_calls[0]
        squashed = _squash(sql)
        assert (
            "JOIN tool_invocations ti ON ti.workspace_id = dr.workspace_id "
            "AND ti.id = dr.invocation_id"
        ) in squashed
        assert "ti.execution_id = ANY($2)" in squashed
        assert args[1] == execution_ids

    @pytest.mark.asyncio
    async def test_scoped_to_the_given_workspaces(self) -> None:
        """The workspace scope filters the reads themselves and is bound as $1,
        ahead of the execution scope."""
        store, conn, _pool = _store()
        workspace_ids = [WS, "ws-shared"]
        execution_ids = [EXEC]

        await store.get_read_dataset_ids(workspace_ids, execution_ids)

        sql, args = conn.fetch_calls[0]
        assert "dr.workspace_id = ANY($1)" in _squash(sql)
        assert args == (workspace_ids, execution_ids)

    @pytest.mark.asyncio
    async def test_empty_when_nothing_read(self) -> None:
        """No matching rows maps to an empty list."""
        store, _conn, _pool = _store()

        assert await store.get_read_dataset_ids([WS], [EXEC]) == []


class TestProducingInvocationId:
    @pytest.mark.asyncio
    async def test_only_output_edges_in_scope_are_considered(self) -> None:
        """Only output edges of the dataset, inside the given workspaces and
        joined to their invocation, can name a producer; the workspace scope is
        $1 and the dataset id $2."""
        store, conn, _pool = _store()
        workspace_ids = [WS, "ws-shared"]

        await store.producing_invocation_id(workspace_ids, DS)

        sql, args = conn.fetchrow_calls[0]
        assert args == (workspace_ids, DS)
        squashed = _squash(sql)
        assert squashed.startswith("SELECT dl.invocation_id FROM dataset_lineage dl")
        assert (
            "JOIN tool_invocations ti ON ti.workspace_id = dl.workspace_id "
            "AND ti.id = dl.invocation_id"
        ) in squashed
        where = squashed.split("WHERE", 1)[1].split("ORDER BY", 1)[0].strip()
        assert where == (
            "dl.workspace_id = ANY($1) AND dl.dataset_id = $2 "
            "AND dl.direction = 'output'"
        )

    @pytest.mark.asyncio
    async def test_newest_write_wins_with_the_id_as_tiebreak(self) -> None:
        """Newest completion (falling back to start) first, the invocation id
        breaking a timestamp tie, and only the single top row is read."""
        store, conn, _pool = _store()

        await store.producing_invocation_id([WS], DS)

        keys, trailer = _order_by_keys(conn.fetchrow_calls[0][0])
        assert keys == [
            "COALESCE(ti.completed_at, ti.started_at) DESC",
            "dl.invocation_id DESC",
        ]
        assert trailer == "LIMIT 1"

    @pytest.mark.asyncio
    async def test_a_row_maps_to_its_invocation_id(self) -> None:
        """The producing row's invocation_id is what the store returns."""
        store, _conn, _pool = _store(row={"invocation_id": "inv-x"})

        assert await store.producing_invocation_id([WS], DS) == "inv-x"

    @pytest.mark.asyncio
    async def test_no_producer_maps_to_none(self) -> None:
        """A dataset nothing recorded as producing has no producer."""
        store, _conn, _pool = _store(row=None)

        assert await store.producing_invocation_id([WS], DS) is None

    @pytest.mark.asyncio
    async def test_one_connection_one_query(self) -> None:
        """The pick is a single fetchrow on a single acquired connection."""
        store, conn, pool = _store(row={"invocation_id": "inv-x"})

        await store.producing_invocation_id([WS], DS)

        assert pool.acquire_count == 1
        assert len(conn.fetchrow_calls) == 1
        assert conn.fetch_calls == []
