"""PostgreSQL store for base prompt overrides, backed by ``entmoot.system_prompts``."""

from __future__ import annotations

import asyncpg
from asyncpg.pool import PoolAcquireContext

from fangorn.entmoot.domain.interfaces.system_prompt_store import ISystemPromptStore
from fangorn.entmoot.domain.models.system_prompt import SystemPromptOverride
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.entmoot.infrastructure.persistence.revisioned_update import (
    update_at_revision,
)

_UPDATABLE_COLUMNS = frozenset({"template", "based_on_sha256"})


def _to_override(row: asyncpg.Record) -> SystemPromptOverride:
    return SystemPromptOverride.model_validate(dict(row))


class PostgresSystemPromptStore(ISystemPromptStore):
    """``ISystemPromptStore`` over the process's shared pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Initialize the store.

        Args:
            pool: The process's shared pool on the ``entmoot`` schema.
        """
        self._pool = pool

    def _connection(self) -> PoolAcquireContext:
        return self._pool.acquire()

    async def get(self, agent_id: str) -> SystemPromptOverride | None:
        """The override, or ``None``."""
        async with self._connection() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM system_prompts WHERE agent_id = $1", agent_id
            )
        return _to_override(row) if row else None

    async def put(
        self,
        agent_id: str,
        template: str,
        *,
        based_on_sha256: str,
        expected_revision: int,
        updated_by: str | None,
    ) -> SystemPromptOverride:
        """Insert the override (revision 0 expected) or replace it at its revision."""
        async with self._connection() as conn:
            if expected_revision != 0:
                row = await update_at_revision(
                    conn,
                    table="system_prompts",
                    key={"agent_id": agent_id},
                    fields={"template": template, "based_on_sha256": based_on_sha256},
                    allowed=_UPDATABLE_COLUMNS,
                    expected_revision=expected_revision,
                    updated_by=updated_by,
                )
                if row is None:
                    raise RevisionConflictError(expected=expected_revision, actual=0)
                return _to_override(row)
            row = await conn.fetchrow(
                """INSERT INTO system_prompts
                   (agent_id, template, based_on_sha256, updated_by)
                   VALUES ($1, $2, $3, $4)
                   ON CONFLICT (agent_id) DO NOTHING
                   RETURNING *""",
                agent_id,
                template,
                based_on_sha256,
                updated_by,
            )
            if row is None:
                raise RevisionConflictError(
                    expected=0, actual=await self._revision(conn, agent_id)
                )
        return _to_override(row)

    async def delete(self, agent_id: str, *, expected_revision: int) -> None:
        """Remove the override iff it is at ``expected_revision``."""
        async with self._connection() as conn:
            status = await conn.execute(
                "DELETE FROM system_prompts WHERE agent_id = $1 AND revision = $2",
                agent_id,
                expected_revision,
            )
            if status == "DELETE 0":
                raise RevisionConflictError(
                    expected=expected_revision,
                    actual=await self._revision(conn, agent_id),
                )

    @staticmethod
    async def _revision(conn: asyncpg.Connection, agent_id: str) -> int:
        current = await conn.fetchval(
            "SELECT revision FROM system_prompts WHERE agent_id = $1", agent_id
        )
        return current or 0


__all__ = ["PostgresSystemPromptStore"]
