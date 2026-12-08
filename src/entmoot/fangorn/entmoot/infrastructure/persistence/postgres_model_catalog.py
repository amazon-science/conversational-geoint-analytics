"""PostgreSQL persistence for the discovered LLM model catalog.

The catalog is a discovery snapshot, not authoritative policy: refresh
write-throughs replace the row for a scope, and reads return the last retained
snapshot so the platform survives restarts without re-hitting every region on
boot. It is keyed by discovery scope (partition, region scope, default region)
so one deployment can retain distinct catalogs for distinct IAM postures.

Every writer that derives its write from the current snapshot (a probe's
verified mark, a refresh that must not clobber one) goes through ``update``,
which holds the row lock across the read and the write so replicas sharing the
row serialize rather than last-write-wins.
"""

from collections.abc import Callable

import asyncpg
from pydantic import ValidationError

from fangorn.entmoot.domain.models.llm import ModelCatalog
from fangorn.heartwood.logging import logger

# A missing row is claimed by INSERT ... ON CONFLICT DO NOTHING; losing that
# race to a concurrent first insert re-reads the winner's row under FOR UPDATE.
# One retry suffices (the row then exists); the bound only guards a pathological
# concurrent delete loop.
_MAX_UPDATE_ATTEMPTS = 3


class PostgresModelCatalogStore:
    """PostgreSQL-backed durable store for discovered model catalogs."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Create the store.

        Args:
            pool: The process's shared entmoot pool (``search_path=entmoot``).
                The entrypoint that built it owns its lifecycle.
        """
        self._pool = pool

    def _ensure_pool(self) -> asyncpg.Pool:
        return self._pool

    async def load(self, scope_key: str) -> ModelCatalog | None:
        """Return the retained catalog for a scope, or None when absent."""
        async with self._ensure_pool().acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT catalog
                FROM llm_model_catalog
                WHERE scope_key = $1
                """,
                scope_key,
            )
        if row is None:
            return None
        return ModelCatalog.model_validate(row["catalog"])

    async def save(self, scope_key: str, catalog: ModelCatalog) -> None:
        """Persist the catalog for a scope, replacing any prior snapshot."""
        async with self._ensure_pool().acquire() as conn:
            await conn.execute(
                """
                INSERT INTO llm_model_catalog (scope_key, catalog, refreshed_at)
                VALUES ($1, $2::jsonb, NOW())
                ON CONFLICT (scope_key)
                DO UPDATE SET catalog = EXCLUDED.catalog,
                              refreshed_at = EXCLUDED.refreshed_at
                """,
                scope_key,
                catalog.model_dump(mode="json"),
            )

    async def update(
        self,
        scope_key: str,
        fn: Callable[[ModelCatalog | None], ModelCatalog | None],
    ) -> ModelCatalog | None:
        """Atomically read-modify-write the catalog for a scope.

        Runs in one transaction: ``SELECT ... FOR UPDATE`` locks the row, ``fn``
        derives the new snapshot from it, and the write lands before the lock
        is released — so a concurrent ``update`` on another replica waits and
        then sees this write. When the row is absent there is nothing to lock,
        so the insert uses ``ON CONFLICT DO NOTHING``; if a concurrent first
        insert won, the loop re-reads that row under the lock and re-applies
        ``fn`` to it rather than overwriting it. A locked row that no longer
        validates (schema drift, a corrupt write) is logged and handed to
        ``fn`` as ``None``, and the write replaces it under the lock — as the
        prior blind ``save`` did — rather than failing every future write.

        Args:
            scope_key: Discovery scope of the snapshot row.
            fn: Pure transform from the current snapshot (or ``None``) to the
                snapshot to persist, or ``None`` to leave the row unchanged.

        Returns:
            The persisted catalog, or ``None`` when ``fn`` declined to write.

        Raises:
            RuntimeError: If the row could not be claimed within the bound.
        """
        async with self._ensure_pool().acquire() as conn, conn.transaction():
            for _ in range(_MAX_UPDATE_ATTEMPTS):
                row = await conn.fetchrow(
                    """
                    SELECT catalog
                    FROM llm_model_catalog
                    WHERE scope_key = $1
                    FOR UPDATE
                    """,
                    scope_key,
                )
                current = (
                    None
                    if row is None
                    else _parse_locked_snapshot(scope_key, row["catalog"])
                )
                updated = fn(current)
                if updated is None:
                    return None
                payload = updated.model_dump(mode="json")
                if row is not None:
                    await conn.execute(
                        """
                        UPDATE llm_model_catalog
                        SET catalog = $2::jsonb, refreshed_at = NOW()
                        WHERE scope_key = $1
                        """,
                        scope_key,
                        payload,
                    )
                    return updated
                inserted = await conn.fetchval(
                    """
                    INSERT INTO llm_model_catalog (scope_key, catalog, refreshed_at)
                    VALUES ($1, $2::jsonb, NOW())
                    ON CONFLICT (scope_key) DO NOTHING
                    RETURNING scope_key
                    """,
                    scope_key,
                    payload,
                )
                if inserted is not None:
                    return updated
            # Raised inside the transaction so it rolls back, not commits.
            raise RuntimeError(
                f"Could not claim model catalog row {scope_key!r} after "
                f"{_MAX_UPDATE_ATTEMPTS} attempts"
            )


def _parse_locked_snapshot(scope_key: str, raw: object) -> ModelCatalog | None:
    """Validate a locked snapshot row, treating an unparsable one as absent.

    Args:
        scope_key: Discovery scope of the row, for the log line.
        raw: The row's decoded ``catalog`` JSONB.

    Returns:
        The parsed catalog, or ``None`` when the row no longer validates.
    """
    try:
        return ModelCatalog.model_validate(raw)
    except ValidationError as exc:
        fields = sorted({".".join(map(str, err["loc"])) for err in exc.errors()})
        logger.warning(
            "Model catalog snapshot {} no longer validates ({} errors in {}); "
            "replacing it on write",
            scope_key,
            exc.error_count(),
            fields,
        )
        return None


__all__ = ["PostgresModelCatalogStore"]
