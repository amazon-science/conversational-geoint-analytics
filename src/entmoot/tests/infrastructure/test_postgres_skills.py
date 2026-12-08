"""Unit tests for the skill store's writes of the ``builtin`` jsonb column.

A fake connection pins what ``PostgresSkillStore`` binds for ``builtin``: the
seeded definition as a dict, which the shared pool's jsonb codec encodes. A
pre-dumped JSON string would land in the column as a jsonb string scalar.

Known gaps — PostgreSQL behaviour no unit suite checks (the live-database
store tests upstream ships are not taken: unit tests here never need a
database; ``components/entmoot/test_agent_context_admin.py`` covers the admin
API end to end against a deployed cluster):

- compare-and-swap on ``revision`` and the shared revision sequence;
- the unique-name violation surfacing as ``SkillAlreadyExistsError``;
- ``text[]`` / jsonb / UUID round trips through the real driver;
- the migration's CHECK constraint;
- seed convergence under the cross-replica advisory lock.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.domain.models.skill import (
    SkillContent,
    SkillCreate,
    SkillDefinition,
)
from fangorn.entmoot.infrastructure.persistence.postgres_skills import (
    PostgresSkillStore,
)

_CONTENT = SkillContent(description="When to use it", instructions="# Steps")
_SEEDED = {
    "description": "When to use it",
    "instructions": "# Steps",
    "sdk_scopes": [],
    "lead_only": False,
}


@pytest.fixture
def conn() -> MagicMock:
    connection = MagicMock()
    connection.execute = AsyncMock()
    connection.fetchrow = AsyncMock(
        side_effect=RuntimeError("row mapping not under test")
    )
    return connection


@pytest.mark.asyncio
class TestBuiltinJsonbBinding:
    async def test_insert_binds_the_seeded_definition_as_a_dict(self, conn) -> None:
        skill = SkillCreate(name="my-skill", **_CONTENT.model_dump())

        with pytest.raises(RuntimeError):
            await PostgresSkillStore._insert(
                conn, skill, builtin=_CONTENT, updated_by=None
            )

        sql, *params = conn.fetchrow.call_args.args
        assert "$7::jsonb" in sql
        assert params[6] == _SEEDED

    async def test_insert_binds_null_for_a_custom_skill(self, conn) -> None:
        skill = SkillCreate(name="my-skill", **_CONTENT.model_dump())

        with pytest.raises(RuntimeError):
            await PostgresSkillStore._insert(conn, skill, builtin=None, updated_by="a")

        assert conn.fetchrow.call_args.args[7] is None

    @pytest.mark.parametrize("follow", [False, True])
    async def test_refresh_binds_the_seeded_definition_as_a_dict(
        self, conn, follow: bool
    ) -> None:
        definition = SkillDefinition(name="my-skill", **_CONTENT.model_dump())

        await PostgresSkillStore._refresh(conn, definition, follow=follow)

        sql, *params = conn.execute.call_args.args
        assert "builtin = $" in sql
        assert _SEEDED in params
