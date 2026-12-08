"""Unit tests for curated tool overrides in PostgresServerRegistry.

``put_tools`` replaces a server's whole tool set — ``DELETE FROM mcp_tools
WHERE server_id = $1`` followed by a bulk insert — because that is what
re-reading an MCP server's advertised tools means. ``override_definition`` is
the one column on that table which is *not* observed state, so the registry has
to read it first and bind it back into the reinsert, or curation would survive
until the next refresh and then vanish.

These tests run against a fake asyncpg pool/connection that records every call
(method, SQL, bound parameters, and whether it ran inside ``conn.transaction()``)
and returns scripted rows. They pin what this code owns: the SQL it issues, the
parameters it binds, the order of the lock/read/write inside the transaction,
and how result rows are mapped into effective and curation definitions.

JSONB values cross the driver as Python values: the shared pool's codec
(``fangorn.heartwood.db.build_pool``) encodes bound dicts/lists and decodes jsonb
columns, so the fakes bind and return dicts, never JSON strings.

Database behaviour is not unit-tested here. Where it is covered instead:

- ``hidden`` is a STORED generated column PostgreSQL derives from
  ``override_definition`` (``COALESCE(override_definition->>'hidden' = 'true',
  false)``, migration 20261026001302). Its derivation is covered by
  ``packages/tests/migrations/test_promote_mcp_tools_hidden.py`` (the
  migrations:sql job): ``test_backfills_every_override_shape`` (including a
  string ``"true"``, the ``WithheldAsString`` fixture, and a description-only
  override, ``Reworded``, staying visible), ``test_the_column_follows_curation``
  and ``test_the_column_is_not_null``. That replaces the former
  ``TestHiddenColumn`` database tests. Recomputation on put_tools' reinsert
  follows from it being generated; that put_tools carries the document across
  is pinned here by ``test_hidden_survives_put_tools``.
- The override jsonb round trip through the real driver, and a withheld or
  reworded tool on the agent's MCP menu, are covered end to end by
  ``packages/tests/integration/components/xylem/test_platform_admin_registry.py``
  and ``test_tool_curation_semantics.py``.
- ``TestShippedIndex`` checks without a database that the store's exclusion
  (``_hidden_exclusion()``) is text-identical to the partial index predicate of
  ``idx_mcp_tools_visible_server``; the unit tests pin the literal
  ``(NOT hidden)`` / ``(NOT t.hidden)``.

Known gaps (no suite covers them):

- Whether the planner actually uses ``idx_mcp_tools_visible_server`` for the
  visible listing (the former ``TestHiddenQueryPlan`` EXPLAIN test). Only the
  predicate text agreement is checked here.
- ``count_tools_by_server`` and ``enumerate_tools`` keeping a tool whose
  override has no ``hidden`` key, run against the real generated column (the
  former ``test_count_keeps_tools_whose_override_has_no_hidden_key`` and
  ``test_a_curated_but_visible_tool_is_not_collateral_damage``). Here only the
  SQL (which filters on the column alone) and the row mapping are pinned.
- ``FOR UPDATE`` actually serialising a concurrent refresh and override: no
  suite runs the two at the same time. These tests pin only that both writers
  take the lock first and that put_tools retries when an override changed
  between its unlocked prepare read and its locked read.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from fangorn.heartwood.models import ToolDefinition, ToolOverride
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    PostgresServerRegistry,
    _hidden_exclusion,
)

SERVER = "roots-geospatial-esri"
INDEXED_AT = datetime(2026, 1, 1, tzinfo=timezone.utc)
MIGRATIONS = (
    Path(__file__).resolve().parents[4]
    / "packages/infrastructure/helm/fangorn/db/migrations"
)
OVERRIDE_MIGRATION = MIGRATIONS / "20260822000001_mcp_tool_override_definition.sql"
HIDDEN_MIGRATION = MIGRATIONS / "20261026001302_promote_mcp_tools_hidden.sql"

#: Column positions in the put_tools INSERT row tuple ($N - 1).
DESCRIPTION_IDX = 3
EMBEDDING_IDX = 13
EMBEDDING_TEXT_IDX = 14
OVERRIDE_IDX = 16

LOCK_SQL = "SELECT id FROM mcp_servers WHERE id = $1 FOR UPDATE"

#: The projection every tool read selects. ``embedding`` is deliberately absent:
#: the jsonb codec would decode each row's vector only for the mapper to drop it.
TOOL_COLUMNS = (
    "server_id, name, title, description, input_schema, output_schema, "
    "read_only_hint, destructive_hint, idempotent_hint, open_world_hint, "
    "capabilities, workspace_id, indexed_at, override_definition"
)

Row = dict[str, Any]
RowsFn = Callable[[str, tuple], list[Row]]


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
        self._conn.transactions += 1

    async def __aexit__(self, *exc: object) -> None:
        self._conn.in_transaction = False


class _FakeConnection:
    """An asyncpg-shaped connection that records calls and returns scripts.

    Args:
        fetch: Returns rows for a ``fetch(sql, *args)``.
        fetchrows: Rows handed out in order by successive ``fetchrow`` calls.
        execute_status: Status string returned by ``execute``.
    """

    def __init__(
        self,
        fetch: RowsFn | None = None,
        fetchrows: list[Row | None] | None = None,
        execute_status: str = "UPDATE 1",
    ) -> None:
        self.calls: list[_Call] = []
        self.in_transaction = False
        self.transactions = 0
        self._fetch = fetch or (lambda _sql, _args: [])
        self._fetchrows = list(fetchrows or [])
        self._execute_status = execute_status

    def _record(self, method: str, sql: str, args: tuple) -> None:
        self.calls.append(_Call(method, sql, args, self.in_transaction))

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction(self)

    async def fetch(self, sql: str, *args: object) -> list[Row]:
        self._record("fetch", sql, args)
        return self._fetch(sql, args)

    async def fetchrow(self, sql: str, *args: object) -> Row | None:
        self._record("fetchrow", sql, args)
        return self._fetchrows.pop(0)

    async def fetchval(self, sql: str, *args: object) -> object:
        self._record("fetchval", sql, args)
        return args[0] if args else None

    async def execute(self, sql: str, *args: object) -> str:
        self._record("execute", sql, args)
        if sql.lstrip().startswith("DELETE"):
            return "DELETE 1"
        return self._execute_status

    async def executemany(self, sql: str, rows: list[tuple]) -> None:
        self._record("executemany", sql, tuple(rows))

    def only(self, method: str) -> list[_Call]:
        """Calls of one method, in order."""
        return [c for c in self.calls if c.method == method]


class _FakePool:
    """Pool whose ``acquire()`` always yields the same fake connection."""

    def __init__(self, conn: _FakeConnection) -> None:
        self._conn = conn

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[_FakeConnection]:
        yield self._conn


class _FakeEmbeddings:
    """Embedding provider recording texts; ``vector`` decides each result."""

    model_id = "stub-model:v1"

    def __init__(
        self, vector: Callable[[str], list[float] | None] = lambda _t: [0.1]
    ) -> None:
        self.texts: list[str] = []
        self._vector = vector

    async def embed_batch(self, texts: list[str]) -> list[list[float] | None]:
        self.texts.extend(texts)
        return [self._vector(t) for t in texts]


def _registry(
    conn: _FakeConnection, embeddings: _FakeEmbeddings | None = None
) -> PostgresServerRegistry:
    return PostgresServerRegistry(
        pool=_FakePool(conn),  # type: ignore[arg-type]
        embeddings_client=embeddings,
    )


def _tool(name: str, description: str = "Fetch features") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        server_id=SERVER,
        title=name,
        description=description,
        input_schema={"type": "object"},
        capabilities=["read-only"],
        indexed_at=INDEXED_AT,
    )


def _doc(override: ToolOverride) -> dict[str, Any]:
    """The jsonb document as the pool's codec returns it (a decoded dict)."""
    return override.model_dump(mode="json", exclude_none=True)


def _tool_row(
    name: str,
    description: str = "Fetch features",
    override: dict[str, Any] | None = None,
    workspace_id: str | None = None,
) -> Row:
    """A ``SELECT {TOOL_COLUMNS} FROM mcp_tools`` row, jsonb decoded."""
    return {
        "server_id": SERVER,
        "name": name,
        "title": name,
        "description": description,
        "input_schema": {"type": "object"},
        "output_schema": None,
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": False,
        "open_world_hint": True,
        "capabilities": ["read-only"],
        "workspace_id": workspace_id,
        "indexed_at": INDEXED_AT,
        "override_definition": override,
    }


def _search_row(
    name: str,
    description: str = "Fetch features",
    override: dict[str, Any] | None = None,
    workspace_id: str | None = None,
) -> Row:
    """A joined tool+server row as the search/enumerate projections return."""
    return {
        "server_id": SERVER,
        "tool_name": name,
        "title": name,
        "description": description,
        "input_schema": {},
        "output_schema": None,
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": False,
        "open_world_hint": True,
        "capabilities": [],
        "workspace_id": workspace_id,
        "indexed_at": INDEXED_AT,
        "override_definition": override,
        "id": SERVER,
        "name": "ESRI",
        "endpoint": "http://esri",
        "transport": "sse",
        "tool_group": None,
        "heartbeat_enabled": False,
        "heartbeat_interval_seconds": 30,
        "auth_config": None,
        "metadata": {},
        "health_status": "healthy",
        "consecutive_failures": 0,
        "registered_at": INDEXED_AT,
        "last_seen": INDEXED_AT,
        "relevance_score": 1.0,
    }


def _overrides(docs: dict[str, dict[str, Any]]) -> RowsFn:
    """A fetch script answering ``_fetch_overrides`` with ``docs``."""

    def fetch(sql: str, _args: tuple) -> list[Row]:
        if "override_definition IS NOT NULL" in sql:
            return [{"name": n, "override_definition": d} for n, d in docs.items()]
        return []

    return fetch


def _rows_by_name(conn: _FakeConnection) -> dict[str, tuple]:
    """The put_tools INSERT row tuples, keyed by tool name."""
    (insert,) = conn.only("executemany")
    return {row[1]: row for row in insert.args}


def _normalized(sql: str) -> str:
    return " ".join(sql.split())


class TestOverrideSurvivesReintrospection:
    """put_tools carries ``override_definition`` across the replacement."""

    @pytest.mark.asyncio
    async def test_override_survives_put_tools(self) -> None:
        doc = _doc(ToolOverride(description="Curated wording", updated_by="admin-1"))
        conn = _FakeConnection(fetch=_overrides({"GetFeatures": doc}))

        await _registry(conn).put_tools(SERVER, [_tool("GetFeatures")])

        (delete,) = conn.only("execute")
        assert delete.sql == "DELETE FROM mcp_tools WHERE server_id = $1"
        assert delete.args == (SERVER,)
        (insert,) = conn.only("executemany")
        assert "override_definition" in insert.sql
        assert "$17" in insert.sql
        # The raw stored document, not a re-serialised model, is rebound.
        assert _rows_by_name(conn)["GetFeatures"][OVERRIDE_IDX] is doc

    @pytest.mark.asyncio
    async def test_first_override_serializes_with_refresh(self) -> None:
        """Both writers lock the parent server row before touching tool rows.

        Locking only already-curated rows would leave a first-time override
        unlocked, so it could commit inside refresh's delete/reinsert gap.
        """
        refresh = _FakeConnection()
        await _registry(refresh).put_tools(SERVER, [_tool("GetFeatures")])

        in_tx = [c for c in refresh.calls if c.in_transaction]
        assert [c.method for c in in_tx] == [
            "fetchval",
            "fetch",
            "execute",
            "executemany",
        ]
        assert in_tx[0].sql == LOCK_SQL and in_tx[0].args == (SERVER,)
        # The override re-read that feeds the reinsert happens under the lock.
        assert "override_definition IS NOT NULL" in in_tx[1].sql
        assert in_tx[2].sql.startswith("DELETE FROM mcp_tools")
        assert refresh.transactions == 1

        curate = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures"), _tool_row("GetFeatures")]
        )
        updated = await _registry(curate).put_tool_override(
            SERVER, "GetFeatures", ToolOverride(description="curated")
        )

        assert updated is True
        in_tx = [c for c in curate.calls if c.in_transaction]
        assert [c.method for c in in_tx] == ["fetchval", "fetchrow", "execute"]
        assert in_tx[0].sql == LOCK_SQL and in_tx[0].args == (SERVER,)
        assert "UPDATE mcp_tools SET" in in_tx[2].sql

    @pytest.mark.asyncio
    async def test_override_landing_mid_refresh_is_rebound_and_reembedded(
        self,
    ) -> None:
        """An override committed after put_tools' unlocked prepare read must
        restart the refresh, so the reinsert carries the override read under
        the lock and a vector embedded from the curated text."""
        doc = _doc(ToolOverride(description="Curated wording"))
        reads = 0

        def fetch(sql: str, _args: tuple) -> list[Row]:
            nonlocal reads
            if "override_definition IS NOT NULL" not in sql:
                return []
            reads += 1
            # Read 1 is the first unlocked prepare; the override lands before
            # the locked re-read, and every later read sees it.
            if reads == 1:
                return []
            return [{"name": "GetFeatures", "override_definition": doc}]

        conn = _FakeConnection(fetch=fetch)
        embeddings = _FakeEmbeddings()

        await _registry(conn, embeddings).put_tools(SERVER, [_tool("GetFeatures")])

        assert conn.transactions == 2
        assert reads == 4
        assert embeddings.texts == [
            "GetFeatures GetFeatures Fetch features",
            "GetFeatures GetFeatures Curated wording",
        ]
        (delete,) = conn.only("execute")
        assert delete.in_transaction
        row = _rows_by_name(conn)["GetFeatures"]
        assert row[OVERRIDE_IDX] == doc
        assert row[EMBEDDING_TEXT_IDX] == "GetFeatures GetFeatures Curated wording"

    @pytest.mark.asyncio
    async def test_hidden_survives_put_tools(self) -> None:
        doc = _doc(ToolOverride(hidden=True))
        conn = _FakeConnection(fetch=_overrides({"GetFeatures": doc}))

        await _registry(conn).put_tools(SERVER, [_tool("GetFeatures")])

        bound = _rows_by_name(conn)["GetFeatures"][OVERRIDE_IDX]
        assert bound == doc
        assert bound["hidden"] is True

    @pytest.mark.asyncio
    async def test_introspected_columns_still_update(self) -> None:
        """Preservation must not freeze the observed state it sits beside."""
        doc = _doc(ToolOverride(title="Curated title"))
        conn = _FakeConnection(fetch=_overrides({"GetFeatures": doc}))

        await _registry(conn).put_tools(
            SERVER, [_tool("GetFeatures", "New description")]
        )

        row = _rows_by_name(conn)["GetFeatures"]
        assert row[DESCRIPTION_IDX] == "New description"
        assert row[2] == "GetFeatures"  # introspected title, not the curated one
        assert row[OVERRIDE_IDX] == doc

    @pytest.mark.asyncio
    async def test_override_only_follows_its_own_tool(self) -> None:
        doc = _doc(ToolOverride(description="Only this one"))
        conn = _FakeConnection(fetch=_overrides({"GetFeatures": doc}))

        await _registry(conn).put_tools(
            SERVER, [_tool("GetFeatures"), _tool("GetLayers")]
        )

        rows = _rows_by_name(conn)
        assert rows["GetFeatures"][OVERRIDE_IDX] == doc
        assert rows["GetLayers"][OVERRIDE_IDX] is None

    @pytest.mark.asyncio
    async def test_override_is_dropped_with_a_withdrawn_tool(self) -> None:
        """A tool the server stops advertising takes its override with it."""
        doc = _doc(ToolOverride(description="Curated"))
        conn = _FakeConnection(fetch=_overrides({"GetFeatures": doc}))

        await _registry(conn).put_tools(SERVER, [_tool("GetLayers")])

        (delete,) = conn.only("execute")
        assert delete.args == (SERVER,)
        rows = _rows_by_name(conn)
        assert set(rows) == {"GetLayers"}
        assert rows["GetLayers"][OVERRIDE_IDX] is None

    @pytest.mark.asyncio
    async def test_a_malformed_override_does_not_fail_the_refresh(self) -> None:
        """One bad document must not break introspection, nor be discarded."""
        bad = {"hidden": "not-a-bool"}
        conn = _FakeConnection(fetch=_overrides({"GetFeatures": bad}))
        embeddings = _FakeEmbeddings()

        await _registry(conn, embeddings).put_tools(
            SERVER, [_tool("GetFeatures", "Refreshed")]
        )

        row = _rows_by_name(conn)["GetFeatures"]
        assert row[DESCRIPTION_IDX] == "Refreshed"
        # The merge is skipped, so the introspected text is what gets embedded.
        assert embeddings.texts == ["GetFeatures GetFeatures Refreshed"]
        assert row[EMBEDDING_TEXT_IDX] == "GetFeatures GetFeatures Refreshed"
        # The unreadable document is preserved so an operator can correct it.
        assert row[OVERRIDE_IDX] == bad


class TestReadsServeEffectiveDefinitions:
    """Ordinary reads merge; curation reads deliberately do not."""

    @pytest.mark.asyncio
    async def test_get_tool_returns_the_curated_definition(self) -> None:
        doc = _doc(ToolOverride(description="Curated wording"))
        conn = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures", "Raw wording", override=doc)]
        )

        tool = await _registry(conn).get_tool(SERVER, "GetFeatures")

        assert tool is not None
        assert tool.description == "Curated wording"
        (call,) = conn.calls
        assert call.args == (SERVER, "GetFeatures")

    @pytest.mark.asyncio
    async def test_list_tools_returns_curated_definitions(self) -> None:
        doc = _doc(ToolOverride(title="Curated title"))
        conn = _FakeConnection(
            fetch=lambda _s, _a: [_tool_row("GetFeatures", "Raw", override=doc)]
        )

        tools = await _registry(conn).list_tools(server_id=SERVER)

        assert [t.title for t in tools] == ["Curated title"]
        assert [t.description for t in tools] == ["Raw"]

    @pytest.mark.asyncio
    async def test_get_tool_tolerates_a_malformed_override(self) -> None:
        """An unreadable stored document falls back to the introspected
        definition instead of failing the read."""
        bad = {"hidden": "not-a-bool"}
        conn = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures", "Refreshed", override=bad)]
        )

        tool = await _registry(conn).get_tool(SERVER, "GetFeatures")

        assert tool is not None
        assert tool.description == "Refreshed"

    @pytest.mark.asyncio
    async def test_list_tools_tolerates_a_malformed_override(self) -> None:
        bad = {"hidden": "not-a-bool"}
        conn = _FakeConnection(
            fetch=lambda _s, _a: [_tool_row("GetFeatures", "Refreshed", override=bad)]
        )

        tools = await _registry(conn).list_tools(server_id=SERVER)

        assert [t.description for t in tools] == ["Refreshed"]

    @pytest.mark.asyncio
    async def test_curation_read_keeps_the_parts_separate(self) -> None:
        doc = _doc(ToolOverride(description="Curated wording"))
        conn = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures", "Raw wording", override=doc)]
        )

        pair = await _registry(conn).get_tool_curation(SERVER, "GetFeatures")

        assert pair is not None
        introspected, override = pair
        assert introspected.description == "Raw wording"
        assert override is not None and override.description == "Curated wording"
        (call,) = conn.calls
        assert _normalized(call.sql) == (
            f"SELECT {TOOL_COLUMNS} FROM mcp_tools WHERE server_id = $1 AND name = $2"
        )
        assert call.args == (SERVER, "GetFeatures")

    @pytest.mark.asyncio
    async def test_curation_read_reports_no_override_as_none(self) -> None:
        conn = _FakeConnection(fetchrows=[_tool_row("GetFeatures")])

        pair = await _registry(conn).get_tool_curation(SERVER, "GetFeatures")

        assert pair is not None
        assert pair[0].name == "GetFeatures"
        assert pair[1] is None

    @pytest.mark.asyncio
    async def test_curation_read_is_none_for_an_unknown_tool(self) -> None:
        conn = _FakeConnection(fetchrows=[None])

        assert await _registry(conn).get_tool_curation(SERVER, "NoSuchTool") is None

    @pytest.mark.asyncio
    async def test_curated_list_includes_a_hidden_tool(self) -> None:
        """A facet must see a hidden tool in order to offer un-hiding it."""
        hidden = _doc(ToolOverride(hidden=True))
        conn = _FakeConnection(
            fetch=lambda _s, _a: [
                _tool_row("GetFeatures", override=hidden),
                _tool_row("GetLayers"),
            ]
        )

        pairs = await _registry(conn).list_curated_tools(SERVER)

        (call,) = conn.only("fetch")
        assert "hidden" not in call.sql
        assert call.sql.endswith("ORDER BY name")
        assert call.args == (SERVER,)
        assert [i.name for i, _ in pairs] == ["GetFeatures", "GetLayers"]
        assert {i.name for i, o in pairs if o and o.hidden} == {"GetFeatures"}

    @pytest.mark.asyncio
    async def test_curated_list_respects_workspace_scope(self) -> None:
        conn = _FakeConnection()
        reg = _registry(conn)

        await reg.list_curated_tools(SERVER, workspace_id="ws-mine")
        await reg.list_curated_tools(SERVER)

        scoped, admin = conn.only("fetch")
        assert scoped.sql == (
            f"SELECT {TOOL_COLUMNS} FROM mcp_tools WHERE server_id = $1"
            " AND (workspace_id IS NULL OR workspace_id = $2) ORDER BY name"
        )
        assert scoped.args == (SERVER, "ws-mine")
        # workspace_id=None is the administrative view: no scope clause.
        assert admin.sql == (
            f"SELECT {TOOL_COLUMNS} FROM mcp_tools WHERE server_id = $1 ORDER BY name"
        )
        assert admin.args == (SERVER,)


class TestShippedIndex:
    def test_partial_index_is_partial(self) -> None:
        """A non-partial index here would bloat with ~100 uncurated rows."""
        up = OVERRIDE_MIGRATION.read_text().split("-- migrate:down")[0]

        match = re.search(
            r"CREATE INDEX IF NOT EXISTS idx_mcp_tools_override\s+([^;]+);", up
        )

        assert match is not None, "the migration's partial index is missing"
        assert _normalized(match.group(1)) == (
            "ON mcp_tools(server_id, name) WHERE override_definition IS NOT NULL"
        )

    def test_visible_index_predicate_is_the_store_exclusion(self) -> None:
        """The planner can only use a partial index whose predicate the query
        implies. ``hidden IS NOT TRUE`` would not imply ``NOT hidden``, so the
        index would become write overhead no read uses. Whether the planner then
        picks it is database behaviour this cannot check (a recorded gap)."""
        up = HIDDEN_MIGRATION.read_text().split("-- migrate:down")[0]

        match = re.search(
            r"CREATE INDEX IF NOT EXISTS idx_mcp_tools_visible_server\s+"
            r"ON mcp_tools \(server_id\)\s+WHERE ([^;]+);",
            up,
        )

        assert match is not None, "the migration's visible-tools index is missing"
        predicate = _normalized(match.group(1))
        assert predicate == "NOT hidden"
        assert _hidden_exclusion() == f"({predicate})"


class TestOverrideWrites:
    """put_tool_override / delete_tool_override bind and branch correctly."""

    @pytest.mark.asyncio
    async def test_put_override_persists_and_reports_success(self) -> None:
        override = ToolOverride(description="Curated", updated_by="admin-1")
        conn = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures", "Raw"), _tool_row("GetFeatures", "Raw")]
        )

        updated = await _registry(conn).put_tool_override(
            SERVER, "GetFeatures", override
        )

        assert updated is True
        (update,) = conn.only("execute")
        assert "override_definition = $3::jsonb" in update.sql
        # A dict, not a JSON string: the pool's jsonb codec encodes it.
        assert update.args[2] == override.model_dump(mode="json", exclude_none=True)
        assert update.args[2] == {
            "hidden": False,
            "description": "Curated",
            "updated_by": "admin-1",
        }

    @pytest.mark.asyncio
    async def test_refresh_during_override_embedding_retries_current_text(
        self,
    ) -> None:
        """A refresh that changes the text mid-embed cannot leave a stale vector."""
        old = _tool_row("GetFeatures", "old introspected wording")
        new = _tool_row("GetFeatures", "new introspected wording")
        # prepare (old) -> locked re-read (new: mismatch) -> prepare -> locked.
        conn = _FakeConnection(fetchrows=[old, new, new, new])
        embeddings = _FakeEmbeddings(
            vector=lambda t: [0.1] if "old introspected" in t else [0.9]
        )

        updated = await _registry(conn, embeddings).put_tool_override(
            SERVER, "GetFeatures", ToolOverride(title="Curated title")
        )

        assert updated is True
        assert embeddings.texts == [
            "Curated title GetFeatures old introspected wording",
            "Curated title GetFeatures new introspected wording",
        ]
        assert conn.transactions == 2
        (update,) = conn.only("execute")
        assert update.args[3] == [0.9]
        assert update.args[4] == "Curated title GetFeatures new introspected wording"
        assert update.args[5] == "stub-model:v1"

    @pytest.mark.asyncio
    async def test_degraded_reembed_preserves_the_existing_vector(self) -> None:
        """A None from the embedder binds NULLs that COALESCE onto the old vector."""
        conn = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures"), _tool_row("GetFeatures")]
        )
        embeddings = _FakeEmbeddings(vector=lambda _t: None)

        updated = await _registry(conn, embeddings).put_tool_override(
            SERVER, "GetFeatures", ToolOverride(description="Curated")
        )

        assert updated is True
        (update,) = conn.only("execute")
        sql = _normalized(update.sql)
        assert "embedding = COALESCE($4::jsonb, embedding)" in sql
        assert "embedding_text = COALESCE($5, embedding_text)" in sql
        assert "embedding_model = COALESCE($6, embedding_model)" in sql
        assert update.args[3:] == (None, None, None)
        assert update.args[2]["description"] == "Curated"

    @pytest.mark.asyncio
    async def test_put_override_on_an_unknown_tool_reports_failure(self) -> None:
        """False, not a silent no-op — the route turns this into a 404."""
        override = ToolOverride(hidden=True)

        absent = _FakeConnection(fetchrows=[None])
        assert (
            await _registry(absent).put_tool_override(SERVER, "NoSuchTool", override)
            is False
        )
        assert absent.transactions == 0
        assert absent.only("execute") == []

        vanished = _FakeConnection(fetchrows=[_tool_row("GetFeatures"), None])
        assert (
            await _registry(vanished).put_tool_override(SERVER, "GetFeatures", override)
            is False
        )
        assert vanished.only("execute") == []

        unmatched = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures"), _tool_row("GetFeatures")],
            execute_status="UPDATE 0",
        )
        assert (
            await _registry(unmatched).put_tool_override(
                SERVER, "GetFeatures", override
            )
            is False
        )

    @pytest.mark.asyncio
    async def test_an_empty_override_is_stored_as_null(self) -> None:
        """Provenance only changes nothing, so it must not claim curation."""
        curated = _doc(ToolOverride(description="Curated"))
        row = _tool_row("GetFeatures", override=curated)
        conn = _FakeConnection(fetchrows=[row, row])

        updated = await _registry(conn).put_tool_override(
            SERVER, "GetFeatures", ToolOverride(updated_by="admin-1")
        )

        assert updated is True
        (update,) = conn.only("execute")
        assert update.args[2] is None

    @pytest.mark.asyncio
    async def test_delete_override_reverts_to_the_introspected_definition(
        self,
    ) -> None:
        curated = _doc(ToolOverride(description="Curated"))
        row = _tool_row("GetFeatures", "Raw", override=curated)
        conn = _FakeConnection(fetchrows=[row, row])
        embeddings = _FakeEmbeddings()

        reverted = await _registry(conn, embeddings).delete_tool_override(
            SERVER, "GetFeatures"
        )

        assert reverted is True
        assert embeddings.texts == ["GetFeatures GetFeatures Raw"]
        (update,) = conn.only("execute")
        assert update.args[2] is None
        assert update.args[4] == "GetFeatures GetFeatures Raw"

    @pytest.mark.asyncio
    async def test_curating_one_tool_leaves_its_neighbour_alone(self) -> None:
        conn = _FakeConnection(
            fetchrows=[_tool_row("GetFeatures"), _tool_row("GetFeatures")]
        )

        await _registry(conn).put_tool_override(
            SERVER, "GetFeatures", ToolOverride(hidden=True)
        )

        (update,) = conn.only("execute")
        assert _normalized(update.sql).endswith("WHERE server_id = $1 AND name = $2")
        assert update.args[:2] == (SERVER, "GetFeatures")
        for read in conn.only("fetchrow"):
            assert read.args == (SERVER, "GetFeatures")

    @pytest.mark.asyncio
    async def test_curated_tool_drops_out_of_the_reachable_count(self) -> None:
        conn = _FakeConnection(
            fetch=lambda _s, _a: [
                {"server_id": SERVER, "n": 1},
                {"server_id": "roots-geospatial-ogc", "n": 4},
            ]
        )
        reg = _registry(conn)

        reachable = await reg.count_tools_by_server()
        total = await reg.count_tools_by_server(include_hidden=True)
        await reg.count_tools_by_server(workspace_id="ws-1")

        assert reachable == {SERVER: 1, "roots-geospatial-ogc": 4}
        assert total == reachable
        default_call, total_call, scoped_call = conn.only("fetch")
        assert "WHERE (NOT hidden) GROUP BY server_id" in default_call.sql
        assert "GROUP BY server_id" in default_call.sql
        assert _hidden_exclusion() not in total_call.sql
        assert "hidden" not in total_call.sql
        assert (
            "WHERE (workspace_id IS NULL OR workspace_id = $1) AND (NOT hidden)"
            in scoped_call.sql
        )
        assert scoped_call.args == ("ws-1",)


class TestHiddenReachesEveryAgentPath:
    """Every discovery query carries the withheld-tool exclusion by default."""

    @pytest.mark.asyncio
    async def test_hidden_tool_leaves_enumeration(self) -> None:
        conn = _FakeConnection()

        await _registry(conn).enumerate_tools()

        (call,) = conn.only("fetch")
        assert "(NOT t.hidden)" in call.sql

    @pytest.mark.asyncio
    async def test_hidden_tool_leaves_search_tools(self) -> None:
        conn = _FakeConnection()

        await _registry(conn).search_tools()

        (call,) = conn.only("fetch")
        assert "(NOT t.hidden)" in call.sql

    @pytest.mark.asyncio
    async def test_hidden_tool_leaves_list_tools(self) -> None:
        conn = _FakeConnection()

        await _registry(conn).list_tools(server_id=SERVER)

        (call,) = conn.only("fetch")
        assert "WHERE server_id = $1 AND (NOT hidden)" in _normalized(call.sql)
        assert call.args == (SERVER,)

    @pytest.mark.asyncio
    async def test_list_tools_can_opt_into_withheld_tools(self) -> None:
        conn = _FakeConnection()

        await _registry(conn).list_tools(server_id=SERVER, include_hidden=True)

        (call,) = conn.only("fetch")
        assert "hidden" not in call.sql
        assert _normalized(call.sql) == (
            f"SELECT {TOOL_COLUMNS} FROM mcp_tools WHERE server_id = $1 "
            "ORDER BY server_id, name"
        )

    @pytest.mark.asyncio
    async def test_a_curated_but_visible_tool_is_not_collateral_damage(
        self,
    ) -> None:
        """A description-only override has no ``hidden`` key. The filter must
        read only the generated column (false for such a document), never probe
        the document itself, and the row must map with the curated wording."""
        doc = _doc(ToolOverride(description="earthquake events"))
        assert "hidden" not in doc or doc["hidden"] is False
        conn = _FakeConnection(
            fetch=lambda _s, _a: [_search_row("Curated", "seismic", override=doc)]
        )

        enumerated = await _registry(conn).enumerate_tools()

        (call,) = conn.only("fetch")
        assert "->>'hidden'" not in call.sql.replace(" ", "")
        assert [(r.tool.name, r.tool.description) for r in enumerated] == [
            ("Curated", "earthquake events")
        ]

    @pytest.mark.asyncio
    async def test_count_keeps_tools_whose_override_has_no_hidden_key(
        self,
    ) -> None:
        """The count filters on the column alone, so a curated-but-visible tool
        is excluded only if PostgreSQL derives ``hidden`` true for it."""
        conn = _FakeConnection(fetch=lambda _s, _a: [{"server_id": SERVER, "n": 1}])

        reachable = await _registry(conn).count_tools_by_server()

        (call,) = conn.only("fetch")
        assert "override_definition" not in call.sql
        assert reachable == {SERVER: 1}

    @pytest.mark.asyncio
    async def test_search_results_carry_the_curated_description(self) -> None:
        """Search is agent-facing, so it must serve the effective definition."""
        doc = _doc(ToolOverride(description="curated wording"))
        conn = _FakeConnection(
            fetch=lambda _s, _a: [_search_row("Curated", "raw wording", override=doc)]
        )

        results = await _registry(conn).search_tools(query="curated wording")

        (call,) = conn.only("fetch")
        assert "t.override_definition," in call.sql
        assert "ts_rank_cd" in call.sql
        assert [r.tool.description for r in results] == ["curated wording"]


class TestAuditSeesWithheldTools:
    """The audit path opts back in, because an audit is not discovery."""

    @pytest.mark.asyncio
    async def test_search_excludes_hidden_by_default(self) -> None:
        conn = _FakeConnection()

        await _registry(conn).search_tools()

        (call,) = conn.only("fetch")
        assert "(NOT t.hidden)" in call.sql

    @pytest.mark.asyncio
    async def test_search_includes_hidden_when_auditing(self) -> None:
        conn = _FakeConnection()

        await _registry(conn).search_tools(include_hidden=True)

        (call,) = conn.only("fetch")
        assert "t.hidden" not in call.sql
        assert "WHERE" not in call.sql
        assert call.args == (20, 0)

    @pytest.mark.asyncio
    async def test_an_audited_hidden_tool_keeps_its_scope(self) -> None:
        """Scope is what the audit is about, so it must survive the merge."""
        hidden = _doc(ToolOverride(hidden=True))
        conn = _FakeConnection(
            fetch=lambda _s, _a: [_search_row("Withheld", override=hidden)]
        )

        results = await _registry(conn).search_tools(include_hidden=True)

        assert [r.tool.name for r in results] == ["Withheld"]
        assert [r.tool.workspace_id for r in results] == [None]

    @pytest.mark.asyncio
    async def test_audit_preserves_scoped_and_unscoped_rows(self) -> None:
        """The no-query projection must not default every scope to NULL."""
        conn = _FakeConnection(
            fetch=lambda _s, _a: [
                _search_row("Global"),
                _search_row("Scoped", workspace_id="ws-owned"),
            ]
        )

        results = await _registry(conn).search_tools(include_hidden=True)

        (call,) = conn.only("fetch")
        assert "t.workspace_id," in call.sql
        scopes = {r.tool.name: r.tool.workspace_id for r in results}
        assert scopes == {"Global": None, "Scoped": "ws-owned"}
