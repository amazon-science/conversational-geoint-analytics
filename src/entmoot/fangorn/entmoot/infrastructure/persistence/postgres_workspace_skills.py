"""PostgreSQL workspace skill store, backed by ``entmoot.workspace_skills``.

Every statement is filtered on ``workspace_id``, so one workspace's rows are
never read or written on another's behalf.
"""

from __future__ import annotations

import asyncpg
from asyncpg.pool import PoolAcquireContext

from fangorn.entmoot.domain.interfaces.skill_store import (
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.interfaces.workspace_skill_store import (
    IWorkspaceSkillStore,
    WorkspaceSkillLimitError,
)
from fangorn.entmoot.domain.models.skill import SkillContent
from fangorn.entmoot.domain.models.workspace_skill import (
    WorkspaceSkill,
    WorkspaceSkillCreate,
)
from fangorn.entmoot.infrastructure.persistence.revisioned_update import (
    update_at_revision,
)

_UPDATABLE_COLUMNS = frozenset({*SkillContent.model_fields, "enabled"})
_CREATE_LOCK_PREFIX = "entmoot.workspace_skills.create:"


def _to_skill(row: asyncpg.Record) -> WorkspaceSkill:
    return WorkspaceSkill.model_validate(dict(row))


class PostgresWorkspaceSkillStore(IWorkspaceSkillStore):
    """``IWorkspaceSkillStore`` over the process's shared pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Initialize the store.

        Args:
            pool: The process's shared pool on the ``entmoot`` schema.
        """
        self._pool = pool

    def _connection(self) -> PoolAcquireContext:
        return self._pool.acquire()

    async def list_all(self, workspace_id: str) -> list[WorkspaceSkill]:
        """Every skill of the workspace, ordered by name."""
        async with self._connection() as conn:
            rows = await conn.fetch(
                "SELECT * FROM workspace_skills WHERE workspace_id = $1 ORDER BY name",
                workspace_id,
            )
        return [_to_skill(row) for row in rows]

    async def list_enabled(self, workspace_id: str) -> list[WorkspaceSkill]:
        """The workspace's enabled skills, ordered by name."""
        async with self._connection() as conn:
            rows = await conn.fetch(
                """SELECT * FROM workspace_skills
                   WHERE workspace_id = $1 AND enabled ORDER BY name""",
                workspace_id,
            )
        return [_to_skill(row) for row in rows]

    async def get(self, workspace_id: str, name: str) -> WorkspaceSkill | None:
        """One skill, or ``None``."""
        async with self._connection() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM workspace_skills WHERE workspace_id = $1 AND name = $2",
                workspace_id,
                name,
            )
        return _to_skill(row) if row else None

    async def create(
        self,
        workspace_id: str,
        skill: WorkspaceSkillCreate,
        *,
        actor: str | None,
        max_skills: int,
    ) -> WorkspaceSkill:
        """Insert a skill at a fresh revision, iff the workspace is under the cap.

        A per-workspace advisory lock serializes creates, so the count it reads
        is still true when the row goes in.
        """
        async with self._connection() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1))",
                _CREATE_LOCK_PREFIX + workspace_id,
            )
            count = await conn.fetchval(
                "SELECT count(*) FROM workspace_skills WHERE workspace_id = $1",
                workspace_id,
            )
            if count >= max_skills:
                raise WorkspaceSkillLimitError(max_skills)
            try:
                row = await conn.fetchrow(
                    """INSERT INTO workspace_skills
                       (workspace_id, name, description, instructions, sdk_scopes,
                        lead_only, enabled, created_by, updated_by)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8)
                       RETURNING *""",
                    workspace_id,
                    skill.name,
                    skill.description,
                    skill.instructions,
                    skill.sdk_scopes,
                    skill.lead_only,
                    skill.enabled,
                    actor,
                )
            except asyncpg.UniqueViolationError as e:
                raise SkillAlreadyExistsError(skill.name) from e
        return _to_skill(row)

    async def update(
        self,
        workspace_id: str,
        name: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        actor: str | None,
    ) -> WorkspaceSkill:
        """Apply ``fields`` and take a new revision, iff it is still current."""
        async with self._connection() as conn:
            row = await update_at_revision(
                conn,
                table="workspace_skills",
                key={"workspace_id": workspace_id, "name": name},
                fields=fields,
                allowed=_UPDATABLE_COLUMNS,
                expected_revision=expected_revision,
                updated_by=actor,
            )
        if row is None:
            raise SkillNotFoundError(name)
        return _to_skill(row)

    async def delete(self, workspace_id: str, name: str) -> bool:
        """Delete a skill; ``False`` if the workspace had none by that name."""
        async with self._connection() as conn:
            status = await conn.execute(
                "DELETE FROM workspace_skills WHERE workspace_id = $1 AND name = $2",
                workspace_id,
                name,
            )
        return status != "DELETE 0"


__all__ = ["PostgresWorkspaceSkillStore"]
