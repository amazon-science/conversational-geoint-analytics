"""Tool reads select explicit columns and leave ``embedding`` behind.

Every pool registers ``json.loads`` as the jsonb decoder, so a ``SELECT *`` on
``mcp_tools`` decodes each row's 1,024-float embedding on the event loop only
for the row mapper to discard it — about 300 ms for 5,000 tools on
``list_tools``, a hot path (MCP passthrough, discovery). Only the semantic
blend, which scores the vector, may select it.
"""

from __future__ import annotations

import inspect
import re
from datetime import datetime, timezone

from fangorn.xylem.infrastructure.persistence import postgres_registry
from fangorn.xylem.infrastructure.persistence.postgres_registry import (
    _TOOL_COLUMNS,
    PostgresServerRegistry,
)

#: Columns no tool mapper reads; the heavy ones are why this file exists.
UNMAPPED = {"embedding", "embedding_text", "embedding_model", "search_vector", "hidden"}


def _columns() -> list[str]:
    return [c.strip() for c in _TOOL_COLUMNS.split(",")]


class TestToolColumns:
    def test_no_select_star_on_mcp_tools(self):
        source = inspect.getsource(postgres_registry)

        assert not re.search(r"SELECT\s+\*\s+FROM\s+mcp_tools", source)

    def test_the_tool_columns_leave_the_vectors_out(self):
        assert not set(_columns()) & UNMAPPED

    def test_the_tool_columns_carry_everything_the_mappers_read(self):
        """A row holding only these columns maps, override applied, through the
        effective and the curation mappers alike."""
        row = dict.fromkeys(_columns())
        row.update(
            server_id="srv",
            name="Tool",
            description="d",
            input_schema={"type": "object"},
            capabilities=["c"],
            indexed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            override_definition={"description": "curated"},
        )
        registry = object.__new__(PostgresServerRegistry)

        tool = registry._row_to_tool(row)
        introspected, override = registry._row_to_curation_pair(row)

        assert tool.description == "curated"
        assert introspected.description == "d"
        assert override is not None
