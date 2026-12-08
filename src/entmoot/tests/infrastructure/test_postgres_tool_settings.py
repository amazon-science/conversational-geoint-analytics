"""PostgresToolSettingsStore over a mocked asyncpg pool.

Gates the store's branching under ``make unit`` with no PostgreSQL: the
optimistic-concurrency guard, the first-write race, the audit action, and that
the jsonb limit maps are bound as dicts for the shared pool's codec.

Known gaps (the database's to decide, uncovered by any integration test): the
singleton CHECK on ``id``, the ``ON CONFLICT ... WHERE revision`` race, history
ordering, and the jsonb codec round trip through the real driver.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.interfaces.tool_settings_store import RevisionConflictError
from fangorn.entmoot.domain.models.tool_controls import (
    DEFAULT_TOOL_CALLS_PER_MINUTE,
    ToolControlUpdateRequest,
    ToolRateLimitDefaults,
)
from fangorn.entmoot.infrastructure.persistence.postgres_tool_settings import (
    PostgresToolSettingsStore,
)


def _row(**overrides):
    row = {
        "calls_per_minute": 50,
        "server_rate_limits": {},
        "tool_rate_limits": {},
        "revision": 1,
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
        "updated_by": "admin-1",
    }
    row.update(overrides)
    return row


def _store(
    connection: AsyncMock, defaults: ToolRateLimitDefaults | None = None
) -> PostgresToolSettingsStore:
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=connection)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire.return_value = acquire
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    connection.transaction = MagicMock(return_value=transaction)
    return PostgresToolSettingsStore(pool=pool, defaults=defaults)


def _request(**overrides) -> ToolControlUpdateRequest:
    fields = {
        "expected_revision": 0,
        "calls_per_minute": 50,
    }
    fields.update(overrides)
    return ToolControlUpdateRequest(**fields)


class TestGet:
    @pytest.mark.asyncio
    async def test_unset_returns_defaults_at_revision_zero(self):
        connection = AsyncMock()
        connection.fetchrow.return_value = None
        settings = await _store(connection).get()
        assert settings.revision == 0
        assert settings.rate_limit.calls_per_minute == DEFAULT_TOOL_CALLS_PER_MINUTE

    @pytest.mark.asyncio
    async def test_stored_row_is_mapped(self):
        connection = AsyncMock()
        connection.fetchrow.return_value = _row()
        settings = await _store(connection).get()
        assert settings.rate_limit.calls_per_minute == 50
        assert settings.updated_by == "admin-1"


class TestInjectedDefaults:
    @pytest.mark.asyncio
    async def test_unset_and_stored_reads_report_the_injected_defaults(self):
        connection = AsyncMock()
        defaults = ToolRateLimitDefaults(tool=50, server=900)
        store = _store(connection, defaults=defaults)
        connection.fetchrow.return_value = None
        assert (await store.get()).rate_limit_defaults == defaults
        connection.fetchrow.return_value = _row()
        assert (await store.get()).rate_limit_defaults == defaults

    @pytest.mark.asyncio
    async def test_a_write_returns_settings_carrying_the_injected_defaults(self):
        connection = AsyncMock()
        defaults = ToolRateLimitDefaults(tool=50, server=900)
        connection.fetchrow.side_effect = [None, _row(revision=1)]
        written = await _store(connection, defaults=defaults).update(
            _request(), changed_by="admin-1"
        )
        assert written.rate_limit_defaults == defaults


class TestUpdate:
    @pytest.mark.asyncio
    async def test_first_write_inserts_revision_one_and_appends_history(self):
        connection = AsyncMock()
        connection.fetchrow.side_effect = [None, _row(revision=1)]
        settings = await _store(connection).update(_request(), changed_by="admin-1")
        assert settings.revision == 1
        history_args = connection.execute.await_args.args
        assert "tool_settings_history" in history_args[0]
        assert history_args[1] == 1
        assert history_args[5] == "update"

    @pytest.mark.asyncio
    async def test_stale_revision_raises_and_writes_nothing(self):
        connection = AsyncMock()
        connection.fetchrow.return_value = _row(revision=4)
        with pytest.raises(RevisionConflictError) as caught:
            await _store(connection).update(
                _request(expected_revision=2), changed_by="admin-1"
            )
        assert (caught.value.expected, caught.value.actual) == (2, 4)
        assert connection.fetchrow.await_count == 1
        connection.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_lost_first_write_race_is_a_conflict(self):
        connection = AsyncMock()
        connection.fetchval.return_value = 1
        connection.fetchrow.side_effect = [None, None]
        with pytest.raises(RevisionConflictError) as caught:
            await _store(connection).update(_request(), changed_by="admin-1")
        assert (caught.value.expected, caught.value.actual) == (0, 1)
        connection.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_writing_the_defaults_is_audited_as_a_reset(self):
        connection = AsyncMock()
        connection.fetchrow.side_effect = [
            _row(revision=2),
            _row(
                revision=3,
                calls_per_minute=DEFAULT_TOOL_CALLS_PER_MINUTE,
            ),
        ]
        await _store(connection).update(
            _request(
                expected_revision=2,
                calls_per_minute=DEFAULT_TOOL_CALLS_PER_MINUTE,
            ),
            changed_by="admin-1",
        )
        assert connection.execute.await_args.args[5] == "reset"


class TestScopedLimits:
    @pytest.mark.asyncio
    async def test_omitted_maps_keep_the_stored_ones(self):
        connection = AsyncMock()
        connection.fetchrow.side_effect = [
            _row(
                revision=2,
                server_rate_limits={"roots-geospatial-ogc": 5},
                tool_rate_limits={"roots-geospatial-ogc_Q": 2},
            ),
            _row(revision=3),
        ]
        await _store(connection).update(
            _request(expected_revision=2), changed_by="admin-1"
        )
        upsert_args = connection.fetchrow.await_args_list[1].args
        assert upsert_args[2] == {"roots-geospatial-ogc": 5}
        assert upsert_args[3] == {"roots-geospatial-ogc_Q": 2}

    @pytest.mark.asyncio
    async def test_explicit_maps_replace_and_empty_clears(self):
        connection = AsyncMock()
        connection.fetchrow.side_effect = [
            _row(
                revision=2,
                server_rate_limits={"roots-geospatial-ogc": 5},
                tool_rate_limits={"roots-geospatial-ogc_Q": 2},
            ),
            _row(revision=3),
        ]
        await _store(connection).update(
            _request(
                expected_revision=2,
                server_rate_limits={"roots-geospatial-esri": 9},
                tool_rate_limits={},
            ),
            changed_by="admin-1",
        )
        upsert_args = connection.fetchrow.await_args_list[1].args
        assert upsert_args[2] == {"roots-geospatial-esri": 9}
        assert upsert_args[3] == {}

    @pytest.mark.asyncio
    async def test_limit_maps_are_bound_as_dicts_not_json_text(self):
        """A json.dumps string would land as a jsonb string scalar."""
        connection = AsyncMock()
        connection.fetchrow.side_effect = [None, _row(revision=1)]
        await _store(connection).update(
            _request(server_rate_limits={"roots-geospatial-esri": 9}),
            changed_by="admin-1",
        )
        upsert_args = connection.fetchrow.await_args_list[1].args
        history_args = connection.execute.await_args.args
        for bound in (upsert_args[2], upsert_args[3], history_args[3], history_args[4]):
            assert isinstance(bound, dict)
        assert history_args[3] == {"roots-geospatial-esri": 9}


class TestHistory:
    @pytest.mark.asyncio
    async def test_rows_are_mapped_newest_first_as_returned(self):
        connection = AsyncMock()
        connection.fetch.return_value = [
            {
                "id": 2,
                "revision": 2,
                "calls_per_minute": 9,
                "server_rate_limits": '{"roots-geospatial-ogc": 5}',
                "tool_rate_limits": {"roots-geospatial-ogc_Q": 2},
                "action": "update",
                "changed_by": "a",
                "changed_at": datetime(2026, 1, 2, tzinfo=UTC),
            }
        ]
        entries = await _store(connection).history(limit=10, offset=0)
        assert [e.id for e in entries] == [2]
        assert entries[0].rate_limit.calls_per_minute == 9
        assert entries[0].server_rate_limits == {"roots-geospatial-ogc": 5}
        assert entries[0].tool_rate_limits == {"roots-geospatial-ogc_Q": 2}
