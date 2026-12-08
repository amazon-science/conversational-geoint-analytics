"""Unit tests for PostgresLLMSettingsStore over a fake asyncpg pool.

A fake pool/connection pins the store's own behaviour with no database: the SQL
it issues and the parameters it binds (JSONB values as dicts, which the pool's
jsonb codec encodes), that ``update`` runs inside a
transaction, the optimistic-concurrency guard, clear-vs-update action
derivation, ``model_policy`` retain-on-omit, insert-when-absent vs
update-when-present, its handling of the ``INSERT 0 0`` status, and how result
rows map onto domain models.

The integration suites in ``packages/tests/integration/components/entmoot/``
(``test_llm_admin*``) cover, through the UPDATE path only: the stale-revision
409, a correct-revision bump, retain-on-omit ``model_policy``, clear requiring
``confirm_clear``, and history appends. The SQL-migrations suite
(``packages/tests/migrations/test_postgres_llm_settings_store.py``) runs the
store against the dbmate-managed schema, including the INSERT path and the
``INSERT ... ON CONFLICT`` first-write race, over a ``build_pool`` pool, so
the jsonb codec round-trip runs through the real driver there.

Known gaps — PostgreSQL behaviour no suite currently checks:

- the singleton ``CHECK (id = 1)`` rejecting another id (the HTTP API cannot
  address one);
- ``FOR UPDATE`` serialising concurrent UPDATE writers (no test issues
  deliberately concurrent PUTs against an existing row).
"""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.interfaces.llm_settings_store import RevisionConflictError
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    LLMSettings,
    LLMSettingsUpdateRequest,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
    OpenAIGatewayConfig,
)
from fangorn.entmoot.infrastructure.persistence.postgres_llm_settings import (
    PostgresLLMSettingsStore,
)


def _ref(model_id: str = "us.anthropic.claude-sonnet-4-6") -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id=model_id,
        region="us-east-1",
    )


def _store_with_connection(connection: AsyncMock) -> PostgresLLMSettingsStore:
    """Build a store whose pool hands out ``connection``.

    The connection's ``transaction()`` returns an async context manager whose
    ``__aenter__``/``__aexit__`` mocks let tests assert the transaction was
    entered and exited.
    """
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=connection)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire.return_value = acquire

    txn = MagicMock()
    txn.__aenter__ = AsyncMock(return_value=None)
    txn.__aexit__ = AsyncMock(return_value=None)
    connection.transaction = MagicMock(return_value=txn)

    return PostgresLLMSettingsStore(pool=pool)


def _row(settings: LLMSettings) -> dict[str, object]:
    return {"settings": settings.model_dump(mode="json"), "revision": settings.revision}


def _sql(text: str) -> str:
    """Collapse whitespace so multi-line SQL compares as one line."""
    return " ".join(text.split())


def _executed_sql(connection: AsyncMock) -> list[str]:
    return [_sql(call.args[0]) for call in connection.execute.await_args_list]


@pytest.mark.asyncio
async def test_runs_on_the_injected_pool() -> None:
    connection = AsyncMock()
    connection.fetchrow = AsyncMock(return_value=None)
    store = _store_with_connection(connection)

    await store.get()

    connection.fetchrow.assert_awaited_once()
    assert not hasattr(store, "close"), "the entrypoint owns the shared pool"


class TestGet:
    @pytest.mark.asyncio
    async def test_returns_default_when_absent(self) -> None:
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=None)
        store = _store_with_connection(connection)

        settings = await store.get()

        assert settings.revision == 0
        assert settings.primary is None
        assert settings.fallbacks == []
        query = _sql(connection.fetchrow.await_args.args[0])
        assert query == "SELECT settings FROM llm_settings WHERE id = 1"

    @pytest.mark.asyncio
    async def test_returns_stored_settings(self) -> None:
        stored = LLMSettings(
            primary=_ref("primary-a"), fallbacks=[_ref("fb-1")], revision=3
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(
            return_value={"settings": stored.model_dump(mode="json")}
        )
        store = _store_with_connection(connection)

        settings = await store.get()

        assert settings.revision == 3
        assert settings.primary == _ref("primary-a")
        assert settings.fallbacks == [_ref("fb-1")]


class TestUpdate:
    @pytest.mark.asyncio
    async def test_stale_revision_raises_conflict(self) -> None:
        current = LLMSettings(primary=_ref("primary-a"), revision=5)
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        store = _store_with_connection(connection)

        with pytest.raises(RevisionConflictError) as excinfo:
            await store.update(
                LLMSettingsUpdateRequest(expected_revision=1, primary=_ref("b")),
                changed_by="operator",
            )

        assert excinfo.value.expected == 1
        assert excinfo.value.actual == 5
        connection.execute.assert_not_awaited()
        # The guard raised inside the transaction, so it is rolled back.
        txn = connection.transaction.return_value
        exc_type = txn.__aexit__.await_args.args[0]
        assert exc_type is RevisionConflictError

    @pytest.mark.asyncio
    async def test_matching_revision_increments_and_logs_update(self) -> None:
        current = LLMSettings(primary=_ref("primary-a"), revision=1)
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=1,
                primary=_ref("primary-b"),
                fallbacks=[_ref("fb-1")],
            ),
            changed_by="operator",
        )

        assert updated.revision == 2
        assert updated.primary == _ref("primary-b")
        assert updated.fallbacks == [_ref("fb-1")]
        assert updated.updated_by == "operator"

        # Row read under a row lock, inside one transaction.
        connection.transaction.assert_called_once_with()
        connection.transaction.return_value.__aenter__.assert_awaited_once()
        read_sql = _sql(connection.fetchrow.await_args.args[0])
        assert read_sql == (
            "SELECT settings, revision FROM llm_settings WHERE id = 1 FOR UPDATE"
        )

        update_call, history_call = connection.execute.await_args_list
        assert _sql(update_call.args[0]).startswith("UPDATE llm_settings SET")
        assert "WHERE id = 1" in update_call.args[0]
        settings_json, revision, changed_by = update_call.args[1:]
        # JSONB is bound as the JSON-mode dump; the pool's jsonb codec
        # (a bare json.dumps) encodes it, so it must be JSON-native.
        assert settings_json == updated.model_dump(mode="json")
        assert LLMSettings.model_validate(json.loads(json.dumps(settings_json))) == (
            updated
        )
        assert (revision, changed_by) == (2, "operator")

        assert _sql(history_call.args[0]).startswith("INSERT INTO llm_settings_history")
        assert history_call.args[1:] == (2, settings_json, "update", "operator")

    @pytest.mark.asyncio
    async def test_clear_confirmed_nulls_primary_and_logs_clear(self) -> None:
        current = LLMSettings(
            primary=_ref("primary-a"), fallbacks=[_ref("fb-1")], revision=1
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        cleared = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=1, primary=None, confirm_clear=True
            ),
            changed_by="operator",
        )

        assert cleared.primary is None
        assert cleared.fallbacks == []
        assert cleared.revision == 2
        history_call = connection.execute.await_args_list[-1]
        assert history_call.args[3] == "clear"

    @pytest.mark.asyncio
    async def test_model_policy_retained_when_omitted(self) -> None:
        policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.DENY,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="anthropic.*", action=ModelPolicyAction.ALLOW
                )
            ],
        )
        current = LLMSettings(
            primary=_ref("primary-a"), revision=1, model_policy=policy
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(expected_revision=1, primary=_ref("primary-b")),
            changed_by="operator",
        )

        assert updated.model_policy == policy
        # The retained policy is what gets persisted, not just returned.
        persisted_json = connection.execute.await_args_list[0].args[1]
        assert persisted_json == updated.model_dump(mode="json")
        encoded = json.loads(json.dumps(persisted_json))
        assert LLMSettings.model_validate(encoded).model_policy == policy

    @pytest.mark.asyncio
    async def test_explicit_model_policy_replaces_the_stored_one(self) -> None:
        stored_policy = ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
        new_policy = ModelGovernancePolicy(
            default_action=ModelPolicyAction.ALLOW,
            rules=[
                ModelIdPolicyRule(
                    model_id_pattern="meta.*", action=ModelPolicyAction.DENY
                )
            ],
        )
        current = LLMSettings(
            primary=_ref("primary-a"), revision=1, model_policy=stored_policy
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=1,
                primary=_ref("primary-a"),
                model_policy=new_policy,
            ),
            changed_by="operator",
        )

        assert updated.model_policy == new_policy
        persisted_json = connection.execute.await_args_list[0].args[1]
        assert persisted_json == updated.model_dump(mode="json")
        persisted = LLMSettings.model_validate(json.loads(json.dumps(persisted_json)))
        assert persisted.model_policy == new_policy

    @pytest.mark.asyncio
    async def test_confirm_clear_with_a_primary_is_logged_as_update(self) -> None:
        """confirm_clear only marks a clear when the primary is actually
        dropped; with a primary present the write is an ordinary update."""
        current = LLMSettings(primary=_ref("primary-a"), revision=1)
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=1, primary=_ref("primary-b"), confirm_clear=True
            ),
            changed_by="operator",
        )

        assert updated.primary == _ref("primary-b")
        history_call = connection.execute.await_args_list[-1]
        assert history_call.args[3] == "update"

    @pytest.mark.asyncio
    async def test_inserts_when_no_row_exists(self) -> None:
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=None)
        connection.execute = AsyncMock(return_value="INSERT 0 1")
        store = _store_with_connection(connection)

        settings = await store.update(
            LLMSettingsUpdateRequest(expected_revision=0, primary=_ref("primary-a")),
            changed_by="operator",
        )

        assert settings.revision == 1
        insert_call, history_call = connection.execute.await_args_list
        insert_sql = _sql(insert_call.args[0])
        assert insert_sql.startswith("INSERT INTO llm_settings (")
        assert "ON CONFLICT (id) DO NOTHING" in insert_sql
        assert insert_call.args[2:] == (1, "operator")
        assert not any("UPDATE llm_settings" in s for s in _executed_sql(connection))
        assert history_call.args[1] == 1
        assert history_call.args[3] == "update"
        # Insert succeeded, so no re-read of the winner's revision.
        connection.fetchval.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_concurrent_insert_loser_raises_conflict(self) -> None:
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=None)
        connection.fetchval = AsyncMock(return_value=1)
        connection.execute = AsyncMock(return_value="INSERT 0 0")
        store = _store_with_connection(connection)

        with pytest.raises(RevisionConflictError) as excinfo:
            await store.update(
                LLMSettingsUpdateRequest(
                    expected_revision=0,
                    primary=_ref("primary-a"),
                ),
                changed_by="operator",
            )

        assert excinfo.value.expected == 0
        assert excinfo.value.actual == 1
        reread_sql = _sql(connection.fetchval.await_args.args[0])
        assert reread_sql == "SELECT revision FROM llm_settings WHERE id = 1"
        # Only the losing INSERT ran: no history row for a write that didn't land.
        assert connection.execute.await_count == 1
        assert not any("llm_settings_history" in s for s in _executed_sql(connection))

    @pytest.mark.asyncio
    async def test_openai_gateway_retained_when_omitted(self) -> None:
        gateway = OpenAIGatewayConfig(
            base_url="https://litellm.example/v1", model_ids=["gemma-3-27b-it"]
        )
        current = LLMSettings(
            primary=_ref("primary-a"), revision=1, openai_gateway=gateway
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(expected_revision=1, primary=_ref("primary-b")),
            changed_by="operator",
        )

        assert updated.openai_gateway == gateway
        persisted = connection.execute.await_args_list[0].args[1]
        assert persisted["openai_gateway"] == gateway.model_dump(mode="json")

    @pytest.mark.asyncio
    async def test_openai_gateway_replaced_when_submitted(self) -> None:
        old_gateway = OpenAIGatewayConfig(base_url="https://old.example/v1")
        new_gateway = OpenAIGatewayConfig(base_url="https://new.example/v1")
        current = LLMSettings(
            primary=_ref("primary-a"), revision=1, openai_gateway=old_gateway
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=1,
                primary=_ref("primary-a"),
                openai_gateway=new_gateway,
            ),
            changed_by="operator",
        )

        assert updated.openai_gateway == new_gateway
        persisted = connection.execute.await_args_list[0].args[1]
        assert persisted == updated.model_dump(mode="json")

    @pytest.mark.asyncio
    async def test_openai_gateway_cleared_when_submitted_as_explicit_null(
        self,
    ) -> None:
        # An explicit null clears a stored gateway, distinct from an omitted
        # field that retains it: the store must branch on model_fields_set,
        # not "is not None", since both deserialize to None.
        gateway = OpenAIGatewayConfig(base_url="https://old.example/v1")
        current = LLMSettings(
            primary=_ref("primary-a"), revision=1, openai_gateway=gateway
        )
        connection = AsyncMock()
        connection.fetchrow = AsyncMock(return_value=_row(current))
        connection.execute = AsyncMock(return_value="UPDATE 1")
        store = _store_with_connection(connection)

        updated = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=1,
                primary=_ref("primary-a"),
                openai_gateway=None,
            ),
            changed_by="operator",
        )

        assert updated.openai_gateway is None


class TestHistory:
    @pytest.mark.asyncio
    async def test_parses_rows_into_entries(self) -> None:
        policy = ModelGovernancePolicy(default_action=ModelPolicyAction.DENY)
        snapshot = LLMSettings(
            primary=_ref("primary-a"),
            fallbacks=[_ref("fb-1")],
            model_policy=policy,
            revision=2,
        )
        changed_at = datetime(2026, 1, 1, tzinfo=UTC)
        connection = AsyncMock()
        connection.fetch = AsyncMock(
            return_value=[
                {
                    "id": 7,
                    "revision": 2,
                    "settings": snapshot.model_dump(mode="json"),
                    "action": "update",
                    "changed_by": "operator",
                    "changed_at": changed_at,
                }
            ]
        )
        store = _store_with_connection(connection)

        entries = await store.history(limit=10, offset=5)

        query_call = connection.fetch.await_args
        query = _sql(query_call.args[0])
        assert "FROM llm_settings_history" in query
        assert "ORDER BY id DESC LIMIT $1 OFFSET $2" in query
        assert query_call.args[1:] == (10, 5)

        assert len(entries) == 1
        entry = entries[0]
        assert entry.id == 7
        assert entry.revision == 2
        assert entry.action == "update"
        assert entry.primary == _ref("primary-a")
        assert entry.fallbacks == [_ref("fb-1")]
        assert entry.model_policy == policy
        assert entry.changed_by == "operator"
        assert entry.changed_at == changed_at

    @pytest.mark.asyncio
    async def test_entries_carry_the_openai_gateway(self) -> None:
        snapshot = LLMSettings(
            primary=_ref("primary-a"),
            revision=2,
            openai_gateway=OpenAIGatewayConfig(base_url="https://litellm.example/v1"),
        )
        connection = AsyncMock()
        connection.fetch = AsyncMock(
            return_value=[
                {
                    "id": 7,
                    "revision": 2,
                    "settings": snapshot.model_dump(mode="json"),
                    "action": "update",
                    "changed_by": "operator",
                    "changed_at": datetime(2026, 1, 1, tzinfo=UTC),
                }
            ]
        )
        store = _store_with_connection(connection)

        entries = await store.history(limit=10, offset=0)

        assert entries[0].openai_gateway == snapshot.openai_gateway
