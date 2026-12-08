"""``PostgresLLMSettingsStore`` against the real dbmate-managed schema.

The unit suite (``src/entmoot/tests/infrastructure/test_postgres_llm_settings.py``)
drives the store's branching over a mocked pool. What it cannot prove is how
PostgreSQL resolves the SQL: the ``ON CONFLICT (id) DO NOTHING`` first write
when two replicas bootstrap an empty store at once, the singleton row the
``CHECK (id = 1)`` table holds, and the history snapshots the transaction
appends. So the store runs here as the service does — connected as
``entmoot_user`` (the bootstrap's password-mode login) with ``search_path``
``entmoot`` — over the schema ``dbmate up`` builds (``dbmate_harness``).

"Bootstrap" is the first write to an empty store: ``make dev`` / a deploy seeds
the platform policy with ``PUT /admin/llm/settings`` at ``expected_revision=0``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import asyncpg
import pytest

from fangorn.entmoot.domain.interfaces.llm_settings_store import RevisionConflictError
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    LLMSettingsUpdateRequest,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
)
from fangorn.entmoot.infrastructure.persistence.postgres_llm_settings import (
    PostgresLLMSettingsStore,
)
from fangorn.heartwood.db import build_pool
from packages.tests.migrations.dbmate_harness import (
    SERVICE_PASSWORD,
    dsn_for,
    managed_db,
)

#: The schema as it ships: every migration applied.
database = managed_db(migrated=True)


def _ref(model_id: str = "us.anthropic.claude-sonnet-4-6") -> ModelRef:
    return ModelRef(
        provider=LLMProvider.BEDROCK_RUNTIME,
        model_id=model_id,
        region="us-east-1",
    )


def _policy(pattern: str, action: ModelPolicyAction) -> ModelGovernancePolicy:
    return ModelGovernancePolicy(
        default_action=ModelPolicyAction.DENY,
        rules=[ModelIdPolicyRule(model_id_pattern=pattern, action=action)],
    )


async def _open_store(dsn: str) -> PostgresLLMSettingsStore:
    """A store over its own pool, as one replica's process would build it."""
    pool = await build_pool(
        dsn_for(dsn, user="entmoot_user", password=SERVICE_PASSWORD),
        search_path="entmoot",
        max_size=2,
    )
    return PostgresLLMSettingsStore(pool=pool)


async def _close(store: PostgresLLMSettingsStore) -> None:
    """Close the pool the store runs on (the entrypoint's job in the service)."""
    await store._pool.close()


@pytest.fixture
async def store(database) -> AsyncIterator[PostgresLLMSettingsStore]:
    opened = await _open_store(database)
    try:
        yield opened
    finally:
        await _close(opened)


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


async def _history(conn: asyncpg.Connection) -> list[asyncpg.Record]:
    return await conn.fetch(
        "SELECT revision, action, changed_by, settings "
        "FROM entmoot.llm_settings_history ORDER BY id"
    )


class TestEmptyStore:
    async def test_get_returns_the_default_at_revision_zero(self, store, conn):
        settings = await store.get()

        assert settings.revision == 0
        assert settings.primary is None
        assert await conn.fetchval("SELECT count(*) FROM entmoot.llm_settings") == 0

    async def test_first_update_inserts_the_singleton_row(self, store, conn):
        settings = await store.update(
            LLMSettingsUpdateRequest(expected_revision=0, primary=_ref()),
            changed_by="bootstrap",
        )

        assert settings.revision == 1
        row = await conn.fetchrow(
            "SELECT id, revision, updated_by, settings FROM entmoot.llm_settings"
        )
        assert (row["id"], row["revision"], row["updated_by"]) == (1, 1, "bootstrap")
        assert json.loads(row["settings"])["primary"]["model_id"] == _ref().model_id
        assert [
            (h["revision"], h["action"], h["changed_by"]) for h in await _history(conn)
        ] == [(1, "update", "bootstrap")]
        assert (await store.get()).primary == _ref()


class TestConcurrentBootstrap:
    async def test_two_replicas_bootstrapping_at_once_yield_one_winner(
        self, database, conn
    ):
        """Both replicas read an empty store; only one write may land.

        A table lock that admits ``SELECT ... FOR UPDATE`` but not ``INSERT``
        holds both transactions at their INSERT until each has already seen no
        row, so the race is forced rather than hoped for. The loser's INSERT
        then waits on the winner's key and resolves ``DO NOTHING``: it must
        surface as the store's typed ``RevisionConflictError`` (a 409 the caller
        retries from the new revision), never a raw unique violation that
        crash-loops a replica, and it must leave no second row or history entry.
        """
        first, second = await _open_store(database), await _open_store(database)
        blocker = await asyncpg.connect(database)
        try:
            gate = blocker.transaction()
            await gate.start()
            await blocker.execute(
                "LOCK TABLE entmoot.llm_settings IN SHARE ROW EXCLUSIVE MODE"
            )
            writes = [
                asyncio.create_task(
                    store.update(
                        LLMSettingsUpdateRequest(
                            expected_revision=0, primary=_ref(model_id)
                        ),
                        changed_by=name,
                    )
                )
                for store, name, model_id in (
                    (first, "replica-a", "us.anthropic.claude-sonnet-4-6"),
                    (second, "replica-b", "us.anthropic.claude-opus-4-6"),
                )
            ]
            for _ in range(100):
                waiting = await conn.fetchval(
                    "SELECT count(*) FROM pg_locks l "
                    "JOIN pg_class c ON c.oid = l.relation "
                    "WHERE c.relname = 'llm_settings' AND NOT l.granted"
                )
                if waiting == 2:
                    break
                await asyncio.sleep(0.05)
            assert waiting == 2, "both bootstraps should be held at their INSERT"
            await gate.commit()

            results = await asyncio.gather(*writes, return_exceptions=True)
        finally:
            await blocker.close()
            await _close(first)
            await _close(second)

        winners = [r for r in results if not isinstance(r, BaseException)]
        losers = [r for r in results if isinstance(r, BaseException)]
        assert len(winners) == 1
        assert len(losers) == 1
        assert isinstance(losers[0], RevisionConflictError)
        assert (losers[0].expected, losers[0].actual) == (0, 1)

        assert await conn.fetchval("SELECT count(*) FROM entmoot.llm_settings") == 1
        history = await _history(conn)
        assert [(h["revision"], h["action"]) for h in history] == [(1, "update")]
        assert history[0]["changed_by"] == winners[0].updated_by


class TestClear:
    async def test_clearing_the_chain_records_a_clear(self, store, conn):
        await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=0, primary=_ref(), fallbacks=[_ref("other")]
            ),
            changed_by="admin",
        )

        cleared = await store.update(
            LLMSettingsUpdateRequest(expected_revision=1, confirm_clear=True),
            changed_by="admin",
        )

        assert cleared.revision == 2
        assert cleared.primary is None
        assert cleared.fallbacks == []
        stored = await store.get()
        assert (stored.revision, stored.primary, stored.fallbacks) == (2, None, [])
        assert [(h["revision"], h["action"]) for h in await _history(conn)] == [
            (1, "update"),
            (2, "clear"),
        ]

    async def test_a_stale_revision_writes_nothing(self, store, conn):
        await store.update(
            LLMSettingsUpdateRequest(expected_revision=0, primary=_ref()),
            changed_by="admin",
        )

        with pytest.raises(RevisionConflictError):
            await store.update(
                LLMSettingsUpdateRequest(expected_revision=0, confirm_clear=True),
                changed_by="admin",
            )

        assert (await store.get()).primary == _ref()
        assert len(await _history(conn)) == 1


class TestModelPolicy:
    async def test_omitted_policy_is_retained_and_explicit_policy_replaces(
        self, store, conn
    ):
        allow = _policy("us.anthropic.*", ModelPolicyAction.ALLOW)
        deny = _policy("us.meta.*", ModelPolicyAction.DENY)
        await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=0, primary=_ref(), model_policy=allow
            ),
            changed_by="admin",
        )

        # Editing only the chain must not wipe governance.
        retained = await store.update(
            LLMSettingsUpdateRequest(expected_revision=1, primary=_ref("other")),
            changed_by="admin",
        )
        assert retained.model_policy == allow
        assert (await store.get()).model_policy == allow

        replaced = await store.update(
            LLMSettingsUpdateRequest(
                expected_revision=2, primary=_ref("other"), model_policy=deny
            ),
            changed_by="admin",
        )
        assert replaced.model_policy == deny
        assert (await store.get()).model_policy == deny

        snapshots = [
            ModelGovernancePolicy.model_validate(
                json.loads(h["settings"])["model_policy"]
            )
            for h in await _history(conn)
        ]
        assert snapshots == [allow, allow, deny]
        history = await store.history(limit=10, offset=0)
        assert [h.revision for h in history] == [3, 2, 1]
        assert history[0].model_policy == deny
