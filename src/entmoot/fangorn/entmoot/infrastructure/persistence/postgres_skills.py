"""PostgreSQL skill store, backed by ``entmoot.skills``.

``builtin`` holds a built-in's last seeded definition (NULL for custom skills):
``origin`` and ``is_modified`` are derived from it, and reset copies it back.
"""

from __future__ import annotations

import json

import asyncpg
from asyncpg.pool import PoolAcquireContext

from fangorn.entmoot.domain.interfaces.skill_store import (
    BuiltinSkillError,
    ISkillStore,
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.models.skill import (
    BuiltinSyncReport,
    Skill,
    SkillContent,
    SkillCreate,
    SkillDefinition,
    SkillOrigin,
)
from fangorn.entmoot.domain.skill_sync import StoredSkillVersions, plan_builtin_sync
from fangorn.entmoot.infrastructure.persistence.revisioned_update import (
    NEXT_REVISION,
    update_at_revision,
)

SEED_ACTOR = "entmoot:skill-seed"

_CONTENT_COLUMNS = frozenset(SkillContent.model_fields)
_UPDATABLE_COLUMNS = frozenset({*_CONTENT_COLUMNS, "enabled"})
_SEED_LOCK_KEY = "entmoot.skills.seed_builtins"


def _seeded(row: asyncpg.Record) -> SkillContent | None:
    raw = row["builtin"]
    if raw is None:
        return None
    return SkillContent.model_validate(json.loads(raw) if isinstance(raw, str) else raw)


def _to_skill(row: asyncpg.Record) -> Skill:
    seeded = _seeded(row)
    fields = {key: row[key] for key in row.keys() if key != "builtin"}
    content = SkillContent.model_validate(fields)
    return Skill.model_validate({
        **fields,
        "origin": SkillOrigin.CUSTOM if seeded is None else SkillOrigin.BUILTIN,
        "is_modified": seeded is not None and content != seeded,
    })


class PostgresSkillStore(ISkillStore):
    """``ISkillStore`` over the process's shared pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Initialize the store.

        Args:
            pool: The process's shared pool on the ``entmoot`` schema.
        """
        self._pool = pool

    def _connection(self) -> PoolAcquireContext:
        return self._pool.acquire()

    async def list_all(self) -> list[Skill]:
        """Every skill, ordered by name."""
        async with self._connection() as conn:
            rows = await conn.fetch("SELECT * FROM skills ORDER BY name")
        return [_to_skill(row) for row in rows]

    async def list_enabled(self) -> list[Skill]:
        """The enabled skills, ordered by name."""
        async with self._connection() as conn:
            rows = await conn.fetch("SELECT * FROM skills WHERE enabled ORDER BY name")
        return [_to_skill(row) for row in rows]

    async def get(self, name: str) -> Skill | None:
        """One skill, or ``None``."""
        async with self._connection() as conn:
            row = await conn.fetchrow("SELECT * FROM skills WHERE name = $1", name)
        return _to_skill(row) if row else None

    async def create(self, skill: SkillCreate, *, updated_by: str | None) -> Skill:
        """Insert a custom skill at a fresh revision."""
        async with self._connection() as conn:
            return await self._insert(conn, skill, builtin=None, updated_by=updated_by)

    async def update(
        self,
        name: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        updated_by: str | None,
    ) -> Skill:
        """Apply ``fields`` and bump the revision, iff it is still current."""
        async with self._connection() as conn:
            return await self._update(
                conn,
                name,
                fields,
                expected_revision=expected_revision,
                updated_by=updated_by,
            )

    async def reset(
        self, name: str, *, expected_revision: int, updated_by: str | None
    ) -> Skill:
        """Restore a built-in's seeded content."""
        async with self._connection() as conn, conn.transaction():
            row = await conn.fetchrow(
                "SELECT * FROM skills WHERE name = $1 FOR UPDATE", name
            )
            if row is None:
                raise SkillNotFoundError(name)
            seeded = _seeded(row)
            if seeded is None:
                raise BuiltinSkillError(f"Only a built-in skill can be reset: {name}")
            return await self._update(
                conn,
                name,
                seeded.model_dump(),
                expected_revision=expected_revision,
                updated_by=updated_by,
            )

    async def delete(self, name: str) -> bool:
        """Delete a skill; ``False`` if it did not exist."""
        async with self._connection() as conn:
            status = await conn.execute("DELETE FROM skills WHERE name = $1", name)
        return status != "DELETE 0"

    async def seed_builtins(
        self, definitions: list[SkillDefinition]
    ) -> BuiltinSyncReport:
        """Converge built-in rows on the shipped set, atomically."""
        async with self._connection() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext($1))", _SEED_LOCK_KEY
            )
            rows = await conn.fetch("SELECT * FROM skills FOR UPDATE")
            plan = plan_builtin_sync(
                {
                    row["name"]: StoredSkillVersions(
                        live=_to_skill(row).content(), seeded=_seeded(row)
                    )
                    for row in rows
                },
                definitions,
            )
            for definition in plan.insert:
                await self._insert(
                    conn,
                    SkillCreate(**definition.model_dump()),
                    builtin=definition.content(),
                    updated_by=SEED_ACTOR,
                )
            for definition in plan.refresh:
                await self._refresh(conn, definition, follow=True)
            for definition in plan.rebase:
                await self._refresh(conn, definition, follow=False)
            for name in plan.orphan:
                await conn.execute(
                    f"""UPDATE skills SET builtin = NULL, revision = {NEXT_REVISION}
                       WHERE name = $1""",  # nosec B608 - a constant, no input
                    name,
                )
            if plan.prune:
                await conn.execute(
                    "DELETE FROM skills WHERE name = ANY($1::text[])", plan.prune
                )
        return plan.report()

    @staticmethod
    async def _update(
        conn: asyncpg.Connection,
        name: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        updated_by: str | None,
    ) -> Skill:
        row = await update_at_revision(
            conn,
            table="skills",
            key={"name": name},
            fields=fields,
            allowed=_UPDATABLE_COLUMNS,
            expected_revision=expected_revision,
            updated_by=updated_by,
        )
        if row is None:
            raise SkillNotFoundError(name)
        return _to_skill(row)

    @staticmethod
    async def _insert(
        conn: asyncpg.Connection,
        skill: SkillCreate,
        *,
        builtin: SkillContent | None,
        updated_by: str | None,
    ) -> Skill:
        try:
            row = await conn.fetchrow(
                """INSERT INTO skills
                   (name, description, instructions, sdk_scopes, lead_only,
                    enabled, builtin, updated_by)
                   VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8)
                   RETURNING *""",
                skill.name,
                skill.description,
                skill.instructions,
                skill.sdk_scopes,
                skill.lead_only,
                skill.enabled,
                builtin.model_dump(mode="json") if builtin else None,
                updated_by,
            )
        except asyncpg.UniqueViolationError as e:
            raise SkillAlreadyExistsError(skill.name) from e
        return _to_skill(row)

    @staticmethod
    async def _refresh(
        conn: asyncpg.Connection, definition: SkillDefinition, *, follow: bool
    ) -> None:
        """Record a new seeded version under a fresh revision; ``follow`` also
        moves the live content."""
        content = definition.content()
        if not follow:
            await conn.execute(
                f"""UPDATE skills SET builtin = $2::jsonb, revision = {NEXT_REVISION}
                   WHERE name = $1""",  # nosec B608 - a constant, no input
                definition.name,
                content.model_dump(mode="json"),
            )
            return
        await conn.execute(
            f"""UPDATE skills
               SET description = $2, instructions = $3, sdk_scopes = $4,
                   lead_only = $5, builtin = $6::jsonb,
                   revision = {NEXT_REVISION},
                   updated_by = $7, updated_at = NOW()
               WHERE name = $1""",  # nosec B608 - a constant, no input
            definition.name,
            content.description,
            content.instructions,
            content.sdk_scopes,
            content.lead_only,
            content.model_dump(mode="json"),
            SEED_ACTOR,
        )


__all__ = ["SEED_ACTOR", "PostgresSkillStore"]
