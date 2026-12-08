"""Unit tests for PostgresServerRegistry.enumerate_tools — the SQL primitive.

``enumerate_tools`` exists apart from ``search_tools`` for exactly one reason,
the one its docstring hammers on: it is the discovery-path query with **no
LIMIT/OFFSET**, so it cannot silently truncate the caller's catalogue (the #610
fix — pagination was cutting ``data.sources`` short). That invariant had only
live-cluster coverage; a regression that reintroduced a ``LIMIT``/``OFFSET`` or
dropped the ``ORDER BY t.server_id, t.name`` would have stayed green in unit CI.

These tests pin the query itself. They mock ``pool.acquire()`` / ``conn.fetch``
with asyncpg-shaped rows (same pattern as ``test_registry_semantic_blend.py``)
and assert the SQL text carries no pagination and a stable order, that the
``tool_group`` filter rides the WHERE clause, and that rows round-trip into
``ToolSearchResult`` carrying the server's group.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models import (
    ServerRegistration,
    ServerToolGroup,
    ToolSearchResult,
)
from fangorn.heartwood.models.gateway import AuthStrategy
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    _JOINED_SERVER_COLUMNS,
    PostgresServerRegistry,
)


def _tool_row(server_id: str, tool_name: str, tool_group: str | None):
    """A row shaped like the enumerate_tools SELECT (asyncpg Record-ish)."""
    return {
        "server_id": server_id,
        "tool_name": tool_name,
        "title": tool_name,
        "description": f"{tool_name} description",
        "input_schema": {},
        "output_schema": None,
        "read_only_hint": True,
        "destructive_hint": False,
        "idempotent_hint": False,
        "open_world_hint": True,
        "capabilities": [],
        "workspace_id": None,
        "indexed_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "id": server_id,
        "name": server_id,
        "endpoint": f"http://{server_id}:8000/mcp",
        "transport": "streamable-http",
        "tool_group": tool_group,
        "heartbeat_enabled": False,
        "heartbeat_interval_seconds": 30,
        "auth_config": None,
        "metadata": {},
        "health_status": "healthy",
        "consecutive_failures": 0,
        "registered_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "last_seen": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "relevance_score": 1.0,
    }


def _registry_capturing_fetch(rows):
    """Registry whose pool is mocked; returns ``(reg, calls)`` where ``calls``
    receives ``(sql, params)`` for each ``conn.fetch`` invocation."""
    reg = PostgresServerRegistry(pool=MagicMock())

    calls: list[tuple[str, tuple]] = []

    async def _fetch(sql, *params):
        calls.append((sql, params))
        return rows

    conn = AsyncMock()
    conn.fetch = AsyncMock(side_effect=_fetch)
    acquire_cm = AsyncMock()
    acquire_cm.__aenter__.return_value = conn
    pool = MagicMock()
    pool.acquire.return_value = acquire_cm
    reg._pool = pool
    return reg, calls


class TestEnumerateToolsQuery:
    @pytest.mark.asyncio
    async def test_query_has_no_limit_or_offset(self):
        """The anti-truncation invariant (#610): enumerate must never paginate.

        A regression that reintroduced LIMIT/OFFSET would silently cap the
        catalogue — the exact failure this method was carved out to prevent.
        """
        reg, calls = _registry_capturing_fetch([])

        await reg.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)

        assert len(calls) == 1
        sql, _ = calls[0]
        assert not re.search(r"\bLIMIT\b", sql, re.IGNORECASE), (
            "enumerate_tools must not LIMIT — that would silently truncate the "
            "catalogue (#610)."
        )
        assert not re.search(r"\bOFFSET\b", sql, re.IGNORECASE), (
            "enumerate_tools must not OFFSET — no pagination on the discovery path."
        )

    @pytest.mark.asyncio
    async def test_query_orders_by_server_then_tool(self):
        """A stable order is part of the contract (ToolSearchResult ordering);
        dropping the ORDER BY would make the catalogue non-deterministic."""
        reg, calls = _registry_capturing_fetch([])

        await reg.enumerate_tools()

        sql, _ = calls[0]
        normalized = " ".join(sql.split())
        assert "ORDER BY t.server_id, t.name" in normalized

    @pytest.mark.asyncio
    async def test_tool_group_filter_is_parameterized(self):
        """The tool_group value rides the WHERE clause as a $N param (global +
        this group), not string-interpolated — reuses _build_search_filters."""
        reg, calls = _registry_capturing_fetch([])

        await reg.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)

        sql, params = calls[0]
        assert "s.tool_group IS NULL OR s.tool_group =" in " ".join(sql.split())
        assert ServerToolGroup.DATA_LAYERS.value in params

    @pytest.mark.asyncio
    async def test_no_filters_still_excludes_withheld_tools(self):
        """An unfiltered enumerate selects the whole authorized set.

        "Authorized" now includes curation: a tool an operator withheld is not
        part of any agent's catalogue, so the only WHERE clause on an otherwise
        unfiltered enumerate is that exclusion — and it takes no parameter, so
        it cannot disturb the $N alignment of the filters that do.
        """
        reg, calls = _registry_capturing_fetch([])

        await reg.enumerate_tools()

        sql, params = calls[0]
        normalized = " ".join(sql.split())
        assert "WHERE" in normalized.upper()
        assert "NOT t.hidden" in normalized
        assert params == ()

    @pytest.mark.asyncio
    async def test_rows_become_results_carrying_server_group(self):
        """Rows round-trip into ToolSearchResult with the server's tool_group
        preserved (fixed relevance 1.0) — what data.sources reads."""
        rows = [
            _tool_row("esri-1", "GetFeatures", ServerToolGroup.DATA_LAYERS.value),
            _tool_row("ogc-1", "GetMap", ServerToolGroup.DATA_LAYERS.value),
        ]
        reg, _ = _registry_capturing_fetch(rows)

        results = await reg.enumerate_tools(
            tool_group=ServerToolGroup.DATA_LAYERS.value
        )

        assert len(results) == 2
        assert all(isinstance(r, ToolSearchResult) for r in results)
        assert {r.tool.name for r in results} == {"GetFeatures", "GetMap"}
        assert all(r.server.tool_group == ServerToolGroup.DATA_LAYERS for r in results)
        assert all(r.relevance_score == 1.0 for r in results)


async def _blend(reg):
    """Run ``_blend_semantic`` with an embeddings stub so its query fetches."""
    reg._embeddings = MagicMock()
    reg._embeddings.embed = AsyncMock(return_value=[1.0, 0.0])
    return await reg._blend_semantic(
        query="roads",
        lexical_results=[],
        server_id=None,
        tool_group=None,
        tool_names=None,
        capabilities=None,
        read_only=None,
        workspace_id=None,
        include_hidden=False,
        limit=10,
        offset=0,
    )


class TestJoinedServerProjection:
    """The server embedded in an enumerate/search result matches GET /servers.

    Every joined tool+server query selects the whole shared server column list,
    and that list is enough for ``_row_to_server`` to map a server from it.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "call",
        [
            lambda reg: reg.enumerate_tools(),
            lambda reg: reg.search_tools(),
            lambda reg: reg.search_tools(query="roads"),
            _blend,
        ],
        ids=["enumerate", "search-browse", "search-ranked", "semantic-blend"],
    )
    async def test_projection_selects_shared_server_columns(self, call):
        reg, calls = _registry_capturing_fetch([])

        await call(reg)

        assert calls
        for sql, _ in calls:
            assert _JOINED_SERVER_COLUMNS in sql

    def test_shared_columns_cover_every_server_field(self):
        """A new ``ServerRegistration`` field must join the shared list."""
        columns = {
            c.strip().removeprefix("s.") for c in _JOINED_SERVER_COLUMNS.split(",")
        }

        assert columns >= set(ServerRegistration.model_fields)

    @pytest.mark.asyncio
    async def test_row_carries_registered_outbound_identity(self):
        row = _tool_row("ext-1", "Lookup", None)
        row["auth_strategy"] = AuthStrategy.ON_BEHALF_OF_FORWARDED.value
        row["user_identity_header"] = "X-Caller"
        reg, _ = _registry_capturing_fetch([row])

        (result,) = await reg.enumerate_tools()

        assert result.server.auth_strategy == AuthStrategy.ON_BEHALF_OF_FORWARDED
        assert result.server.user_identity_header == "X-Caller"

    @pytest.mark.asyncio
    async def test_null_registered_at_is_defaulted(self):
        """As in _row_to_server: a NULL column must not fail validation."""
        row = _tool_row("ext-1", "Lookup", None)
        row["registered_at"] = None
        reg, _ = _registry_capturing_fetch([row])

        (result,) = await reg.enumerate_tools()

        assert result.server.registered_at is not None
