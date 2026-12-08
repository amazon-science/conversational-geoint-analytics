"""PostgreSQL context block store, backed by ``entmoot.context_blocks``."""

from __future__ import annotations

import uuid

import asyncpg
from asyncpg.pool import PoolAcquireContext

from fangorn.entmoot.domain.content_limits import ContentTooLargeError
from fangorn.entmoot.domain.interfaces.context_block_store import (
    ContextBlockNotFoundError,
    IContextBlockStore,
)
from fangorn.entmoot.domain.models.context_block import ContextBlock, ContextBlockCreate
from fangorn.entmoot.infrastructure.persistence.revisioned_update import (
    update_at_revision,
)

_UPDATABLE_COLUMNS = frozenset({"title", "body", "position", "enabled"})
_BUDGET_LOCK_KEY = "entmoot.context_blocks.budget"


def _to_block(row: asyncpg.Record) -> ContextBlock:
    return ContextBlock.model_validate({**dict(row), "id": str(row["id"])})


class PostgresContextBlockStore(IContextBlockStore):
    """``IContextBlockStore`` over the process's shared pool.

    Ids are UUID strings; the API rejects malformed ones before they get here.
    A write that leaves a block enabled sums the enabled total and writes under
    one advisory lock, so two concurrent saves cannot both pass the budget.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Initialize the store.

        Args:
            pool: The process's shared pool on the ``entmoot`` schema.
        """
        self._pool = pool

    def _connection(self) -> PoolAcquireContext:
        return self._pool.acquire()

    async def list_all(self) -> list[ContextBlock]:
        """Every block, in prompt order."""
        async with self._connection() as conn:
            rows = await conn.fetch(
                "SELECT * FROM context_blocks ORDER BY position, created_at, id"
            )
        return [_to_block(row) for row in rows]

    async def list_enabled(self) -> list[ContextBlock]:
        """The enabled blocks, in prompt order."""
        async with self._connection() as conn:
            rows = await conn.fetch(
                "SELECT * FROM context_blocks WHERE enabled"
                " ORDER BY position, created_at, id"
            )
        return [_to_block(row) for row in rows]

    async def get(self, block_id: str) -> ContextBlock | None:
        """One block, or ``None``."""
        async with self._connection() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM context_blocks WHERE id = $1", uuid.UUID(block_id)
            )
        return _to_block(row) if row else None

    async def create(
        self,
        block: ContextBlockCreate,
        *,
        updated_by: str | None,
        max_enabled_chars: int,
    ) -> ContextBlock:
        """Insert a block at a fresh revision with a fresh id, within budget."""
        async with self._connection() as conn, conn.transaction():
            if block.enabled:
                await self._check_budget(
                    conn,
                    exclude_id=None,
                    added=len(block.body),
                    max_enabled_chars=max_enabled_chars,
                )
            row = await conn.fetchrow(
                """INSERT INTO context_blocks
                   (id, title, body, position, enabled, updated_by)
                   VALUES ($1, $2, $3, $4, $5, $6)
                   RETURNING *""",
                uuid.uuid4(),
                block.title,
                block.body,
                block.position,
                block.enabled,
                updated_by,
            )
        return _to_block(row)

    async def update(
        self,
        block_id: str,
        fields: dict[str, object],
        *,
        expected_revision: int,
        updated_by: str | None,
        max_enabled_chars: int,
    ) -> ContextBlock:
        """Apply ``fields`` and bump the revision, iff current and within budget."""
        key = uuid.UUID(block_id)
        async with self._connection() as conn, conn.transaction():
            current = await conn.fetchrow(
                "SELECT enabled, body FROM context_blocks WHERE id = $1", key
            )
            if current is None:
                raise ContextBlockNotFoundError(block_id)
            if fields.get("enabled", current["enabled"]):
                body = str(fields.get("body", current["body"]))
                await self._check_budget(
                    conn,
                    exclude_id=key,
                    added=len(body),
                    max_enabled_chars=max_enabled_chars,
                )
            row = await update_at_revision(
                conn,
                table="context_blocks",
                key={"id": key},
                fields=fields,
                allowed=_UPDATABLE_COLUMNS,
                expected_revision=expected_revision,
                updated_by=updated_by,
            )
        if row is None:
            raise ContextBlockNotFoundError(block_id)
        return _to_block(row)

    async def delete(self, block_id: str) -> bool:
        """Delete a block; ``False`` if it did not exist."""
        async with self._connection() as conn:
            status = await conn.execute(
                "DELETE FROM context_blocks WHERE id = $1", uuid.UUID(block_id)
            )
        return status != "DELETE 0"

    @staticmethod
    async def _check_budget(
        conn: asyncpg.Connection,
        *,
        exclude_id: uuid.UUID | None,
        added: int,
        max_enabled_chars: int,
    ) -> None:
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext($1))", _BUDGET_LOCK_KEY
        )
        others = await conn.fetchval(
            """SELECT COALESCE(SUM(char_length(body)), 0) FROM context_blocks
               WHERE enabled AND id IS DISTINCT FROM $1""",
            exclude_id,
        )
        if others + added > max_enabled_chars:
            raise ContentTooLargeError(
                f"Enabled context would total {others + added} chars; "
                f"the limit is {max_enabled_chars}"
            )


__all__ = ["PostgresContextBlockStore"]
