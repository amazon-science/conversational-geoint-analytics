"""Tests for the startup schema assertion stores run in ``initialize()``."""

from unittest.mock import AsyncMock

import pytest

from fangorn.heartwood.db import SchemaNotMigratedError, assert_tables_exist


@pytest.fixture
def conn() -> AsyncMock:
    """Mock asyncpg connection whose ``fetch`` reports no missing tables."""
    connection = AsyncMock()
    connection.fetch = AsyncMock(return_value=[])
    return connection


class TestAssertTablesExist:
    async def test_passes_when_every_table_resolves(self, conn: AsyncMock) -> None:
        await assert_tables_exist(conn, ["entmoot.sessions", "entmoot.messages"])

        sql, names = conn.fetch.call_args.args
        assert "to_regclass" in sql
        assert names == ["entmoot.sessions", "entmoot.messages"]

    async def test_issues_no_ddl(self, conn: AsyncMock) -> None:
        await assert_tables_exist(conn, ["entmoot.sessions"])

        sql = conn.fetch.call_args.args[0].upper()
        assert "CREATE" not in sql
        conn.execute.assert_not_called()

    async def test_raises_naming_missing_tables(self, conn: AsyncMock) -> None:
        conn.fetch.return_value = [{"name": "entmoot.messages"}]

        with pytest.raises(SchemaNotMigratedError) as excinfo:
            await assert_tables_exist(
                conn, ["entmoot.sessions", "entmoot.messages"], owner="SessionStore"
            )

        message = str(excinfo.value)
        assert "entmoot.messages" in message
        assert "entmoot.sessions" not in message
        assert "SessionStore" in message
        assert "make db-migrate" in message
        assert excinfo.value.missing == ("entmoot.messages",)

    def test_error_is_a_runtime_error(self) -> None:
        assert issubclass(SchemaNotMigratedError, RuntimeError)
