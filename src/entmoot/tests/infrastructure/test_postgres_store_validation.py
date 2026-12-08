"""Tests for PostgresAgentStore column allowlist validation.

Verifies that update() and update_execution() reject columns
not in their respective allowlists, preventing SQL injection
via dynamic column names.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.models.agent import ExecutionRecord
from fangorn.entmoot.domain.models.llm import LLMProvider, ModelRef
from fangorn.entmoot.infrastructure.persistence.postgres_store import (
    ALLOWED_AGENT_COLUMNS,
    ALLOWED_EXECUTION_COLUMNS,
    PostgresAgentStore,
)


@pytest.fixture
def store() -> PostgresAgentStore:
    """A store over a placeholder pool; query tests swap in a wired mock."""
    return PostgresAgentStore(pool=MagicMock())


class TestUpdateColumnAllowlist:
    """Verify update() rejects invalid column names."""

    @pytest.mark.asyncio
    async def test_rejects_invalid_column(self, store: PostgresAgentStore) -> None:
        """Passing an unknown column should raise ValueError."""
        with pytest.raises(ValueError, match="Invalid column for agent update"):
            await store.update("agent-1", {"DROP TABLE agents; --": "pwned"})

    @pytest.mark.asyncio
    async def test_rejects_id_column(self, store: PostgresAgentStore) -> None:
        """The 'id' column should not be updatable."""
        with pytest.raises(ValueError, match="Invalid column for agent update"):
            await store.update("agent-1", {"id": "new-id"})

    def test_allowed_columns_are_expected(self) -> None:
        """Verify the allowlist contains exactly the expected columns."""
        expected = {
            "name",
            "description",
            "system_prompt",
            "tool_groups",
            "execution_mode",
            "model_id",
            "max_iterations",
            "metadata",
        }
        assert ALLOWED_AGENT_COLUMNS == expected


class TestUpdateExecutionColumnAllowlist:
    """Verify update_execution() rejects invalid column names."""

    @pytest.mark.asyncio
    async def test_rejects_invalid_column(self, store: PostgresAgentStore) -> None:
        """Passing an unknown column should raise ValueError."""
        with pytest.raises(ValueError, match="Invalid column for execution update"):
            await store.update_execution("exec-1", {"malicious_col": "value"})

    @pytest.mark.asyncio
    async def test_rejects_id_column(self, store: PostgresAgentStore) -> None:
        """The 'id' column should not be updatable."""
        with pytest.raises(ValueError, match="Invalid column for execution update"):
            await store.update_execution("exec-1", {"id": "new-id"})

    def test_allowed_columns_are_expected(self) -> None:
        """Verify the allowlist contains exactly the expected columns."""
        expected = {
            "completed_at",
            "status",
            "error",
            "input_messages",
            "output_message",
            "tool_calls",
            "token_usage",
            "duration_ms",
            "tool_call_count",
            "iteration_count",
            "resolved_model_ref",
            "attempted_model_refs",
        }
        assert ALLOWED_EXECUTION_COLUMNS == expected


class TestExecutionHistoryQuery:
    """Verify durable history pagination is delegated to Postgres."""

    @pytest.mark.asyncio
    async def test_applies_offset_limit_tie_breaker_and_overlay_exclusion(
        self, store: PostgresAgentStore
    ) -> None:
        connection = AsyncMock()
        connection.fetch.return_value = []
        acquire = MagicMock()
        acquire.__aenter__ = AsyncMock(return_value=connection)
        acquire.__aexit__ = AsyncMock(return_value=None)
        pool = MagicMock()
        pool.acquire.return_value = acquire
        store._pool = pool

        result = await store.list_executions(
            workspace_id="ws-1",
            limit=51,
            offset=1500,
            exclude_ids=("live-1", "live-2"),
        )

        assert result == []
        query, *values = connection.fetch.await_args.args
        assert "NOT (id = ANY($2::text[]))" in query
        assert "ORDER BY started_at DESC, id DESC" in query
        assert "LIMIT $3" in query
        assert "OFFSET $4" in query
        assert values == ["ws-1", ["live-1", "live-2"], 51, 1500]

    @pytest.mark.asyncio
    async def test_visible_to_keeps_own_executions_and_script_runs(
        self, store: PostgresAgentStore
    ) -> None:
        """A colleague's turn is filtered in SQL; script runs stay visible.

        Known gap (needs a database, no suite covers it): which rows the
        predicate actually returns. Upstream's requires_db test was dropped.
        """
        connection = AsyncMock()
        connection.fetch.return_value = []
        acquire = MagicMock()
        acquire.__aenter__ = AsyncMock(return_value=connection)
        acquire.__aexit__ = AsyncMock(return_value=None)
        pool = MagicMock()
        pool.acquire.return_value = acquire
        store._pool = pool

        await store.list_executions(workspace_id="ws-1", visible_to="user-1")

        query, *values = connection.fetch.await_args.args
        assert "(user_id = $2 OR script_id IS NOT NULL)" in query
        assert values[:2] == ["ws-1", "user-1"]


class TestJsonbBinding:
    """jsonb columns are bound as Python values for the pool's codec.

    A pre-dumped string — including the literal ``"[]"``/``"{}"`` defaults — is
    encoded by the codec as a JSON *string*, so the column would hold a jsonb
    string scalar and the ``input_messages = '[]'::jsonb`` upsert guard would
    never match.
    """

    @pytest.mark.asyncio
    async def test_log_execution_binds_python_values(
        self, store: PostgresAgentStore
    ) -> None:
        connection = AsyncMock()
        acquire = MagicMock()
        acquire.__aenter__ = AsyncMock(return_value=connection)
        acquire.__aexit__ = AsyncMock(return_value=None)
        pool = MagicMock()
        pool.acquire.return_value = acquire
        store._pool = pool

        await store.log_execution(
            ExecutionRecord(
                id="exec-1",
                user_id="u",
                workspace_id="ws-1",
                started_at=datetime.now(UTC),
                status="running",
                input_messages=[],
                resolved_model_ref=ModelRef(
                    provider=LLMProvider.BEDROCK_RUNTIME,
                    model_id="m",
                    region="us-east-1",
                ),
            )
        )

        _, *values = connection.execute.await_args.args
        # $8 input_messages, $10 tool_calls, $11 token_usage, $17/$18 model refs
        assert values[7] == []
        assert values[8] is None
        assert values[9] == []
        assert values[10] == {}
        assert isinstance(values[16], dict)
        assert values[16]["model_id"] == "m"
        assert values[17] == []
