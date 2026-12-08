"""Unit tests for the tool-snapshot ordering in PostgresServerRegistry.

A refresh claims a position from ``mcp_tools_snapshot_seq`` before it reads a
server's tools, and ``put_tools`` discards the read if a later claim has already
committed (``mcp_servers.tools_snapshot_committed``, migration
20261130000001). Without that, two overlapping refreshes could commit in the
opposite order to their reads and the older one would bring back a tool the
newer one no longer saw.

These tests run against a fake asyncpg pool/connection that records every call
(method, SQL, bound parameters, and whether it ran inside ``conn.transaction()``)
and returns a scripted ``tools_snapshot_committed``. They pin what this code
owns: the SQL it issues, the binds, that the committed claim is read under the
server-row lock and before any tool row is touched, and that the new claim is
recorded in the same transaction as the replacement.

Known gaps (no suite covers them; upstream's ``requires_db`` test of two
registries over one database was dropped, as unit tests never need a database):

- ``nextval`` handing out increasing claims across processes, including after a
  server is unregistered and registered again.
- ``SELECT nextval(...) FROM mcp_servers WHERE id = $1`` returning no row (None)
  for an unregistered server.
- ``FOR UPDATE`` actually serialising two concurrent ``put_tools`` calls, so the
  read-compare-write of ``tools_snapshot_committed`` is atomic.
- The migration's DDL itself (column default 0, sequence creation).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import NamedTuple

import pytest

from fangorn.heartwood.models import ToolDefinition
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    PostgresServerRegistry,
)

SERVER = "roots-mlops-capabilities"
INDEXED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)

LOCK_SQL = "SELECT id FROM mcp_servers WHERE id = $1 FOR UPDATE"
COMMITTED_SQL = "SELECT tools_snapshot_committed FROM mcp_servers WHERE id = $1"
RECORD_SQL = "UPDATE mcp_servers SET tools_snapshot_committed = $2 WHERE id = $1"
CLAIM_SQL = "SELECT nextval('mcp_tools_snapshot_seq') FROM mcp_servers WHERE id = $1"
DELETE_SQL = "DELETE FROM mcp_tools WHERE server_id = $1"


class _Call(NamedTuple):
    """One recorded driver call."""

    method: str
    sql: str
    args: tuple
    in_transaction: bool


class _FakeTransaction:
    """Async context manager standing in for ``conn.transaction()``."""

    def __init__(self, conn: _FakeConnection) -> None:
        self._conn = conn

    async def __aenter__(self) -> None:
        self._conn.in_transaction = True

    async def __aexit__(self, *exc: object) -> None:
        self._conn.in_transaction = False


class _FakeConnection:
    """An asyncpg-shaped connection that records calls.

    Args:
        committed: What ``tools_snapshot_committed`` reads as.
        claim: What ``nextval`` returns (None: no such server row).
    """

    def __init__(self, committed: int | None = 0, claim: int | None = 7) -> None:
        self.calls: list[_Call] = []
        self.in_transaction = False
        self._committed = committed
        self._claim = claim

    def _record(self, method: str, sql: str, args: tuple) -> None:
        self.calls.append(
            _Call(method, " ".join(sql.split()), args, self.in_transaction)
        )

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction(self)

    async def fetch(self, sql: str, *args: object) -> list[dict]:
        self._record("fetch", sql, args)
        return []

    async def fetchval(self, sql: str, *args: object) -> object:
        self._record("fetchval", sql, args)
        if "tools_snapshot_committed" in sql:
            return self._committed
        if "nextval" in sql:
            return self._claim
        return args[0] if args else None

    async def execute(self, sql: str, *args: object) -> str:
        self._record("execute", sql, args)
        return "DELETE 1" if sql.lstrip().startswith("DELETE") else "UPDATE 1"

    async def executemany(self, sql: str, rows: list[tuple]) -> None:
        self._record("executemany", sql, tuple(rows))

    def sqls(self) -> list[str]:
        """The SQL of every call, in order."""
        return [c.sql for c in self.calls]


class _FakePool:
    """Pool whose ``acquire()`` always yields the same fake connection."""

    def __init__(self, conn: _FakeConnection) -> None:
        self._conn = conn

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[_FakeConnection]:
        yield self._conn


def _registry(conn: _FakeConnection) -> PostgresServerRegistry:
    return PostgresServerRegistry(pool=_FakePool(conn))  # type: ignore[arg-type]


def _tool(name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name,
        server_id=SERVER,
        title=name,
        description="A tool",
        input_schema={"type": "object"},
        indexed_at=INDEXED_AT,
    )


class TestClaimToolsSnapshot:
    """``claim_tools_snapshot`` draws from the sequence for a registered server."""

    @pytest.mark.asyncio
    async def test_claim_draws_from_the_sequence_for_the_server(self) -> None:
        conn = _FakeConnection(claim=42)

        claim = await _registry(conn).claim_tools_snapshot(SERVER)

        assert claim == 42
        (call,) = conn.calls
        assert (call.method, call.sql, call.args) == ("fetchval", CLAIM_SQL, (SERVER,))

    @pytest.mark.asyncio
    async def test_unregistered_server_has_no_claim(self) -> None:
        conn = _FakeConnection(claim=None)

        assert await _registry(conn).claim_tools_snapshot(SERVER) is None

    @pytest.mark.asyncio
    async def test_invalid_server_id_is_rejected_before_the_database(self) -> None:
        conn = _FakeConnection()

        with pytest.raises(ValueError):
            await _registry(conn).claim_tools_snapshot("bad id; DROP")

        assert conn.calls == []


class TestPutToolsSnapshotOrder:
    """``put_tools`` stores a claimed read only if no later claim committed."""

    @pytest.mark.asyncio
    async def test_stale_snapshot_is_discarded_without_touching_tools(self) -> None:
        conn = _FakeConnection(committed=9)

        stored = await _registry(conn).put_tools(SERVER, [_tool("a")], snapshot=8)

        assert stored is False
        assert DELETE_SQL not in conn.sqls()
        assert not [c for c in conn.calls if c.method == "executemany"]
        assert RECORD_SQL not in conn.sqls()

    @pytest.mark.asyncio
    async def test_committed_claim_is_read_under_the_lock(self) -> None:
        conn = _FakeConnection(committed=9)

        await _registry(conn).put_tools(SERVER, [_tool("a")], snapshot=8)

        sqls = conn.sqls()
        lock, read = sqls.index(LOCK_SQL), sqls.index(COMMITTED_SQL)
        assert lock < read
        assert conn.calls[read].in_transaction
        assert conn.calls[read].args == (SERVER,)

    @pytest.mark.asyncio
    async def test_later_snapshot_replaces_and_records_its_claim(self) -> None:
        conn = _FakeConnection(committed=9)

        stored = await _registry(conn).put_tools(SERVER, [_tool("a")], snapshot=10)

        assert stored is True
        sqls = conn.sqls()
        assert sqls.index(COMMITTED_SQL) < sqls.index(DELETE_SQL)
        record = conn.calls[sqls.index(RECORD_SQL)]
        assert record.args == (SERVER, 10)
        assert record.in_transaction
        insert = next(c for c in conn.calls if c.method == "executemany")
        assert sqls.index(insert.sql) < sqls.index(RECORD_SQL)

    @pytest.mark.asyncio
    async def test_first_claim_on_a_fresh_server_is_stored(self) -> None:
        conn = _FakeConnection(committed=0)

        assert await _registry(conn).put_tools(SERVER, [], snapshot=1) is True
        assert DELETE_SQL in conn.sqls()

    @pytest.mark.asyncio
    async def test_unclaimed_write_stays_unconditional(self) -> None:
        conn = _FakeConnection(committed=9)

        stored = await _registry(conn).put_tools(SERVER, [_tool("a")])

        assert stored is True
        assert COMMITTED_SQL not in conn.sqls()
        assert RECORD_SQL not in conn.sqls()
        assert DELETE_SQL in conn.sqls()
