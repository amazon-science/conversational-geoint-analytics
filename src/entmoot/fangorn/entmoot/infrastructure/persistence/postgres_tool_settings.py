"""PostgreSQL store for the singleton platform tool controls.

One row in ``entmoot.tool_settings`` (id pinned to 1) holds the live controls and
is revisioned for optimistic concurrency; ``entmoot.tool_settings_history`` is an
append-only log of every mutation. It takes the process's shared pool, so the
feature adds no connections to the database budget.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import asyncpg
from asyncpg.pool import PoolAcquireContext

from fangorn.entmoot.domain.interfaces.tool_settings_store import RevisionConflictError
from fangorn.entmoot.domain.models.tool_controls import (
    DEFAULT_TOOL_CALLS_PER_MINUTE,
    ToolControlHistoryEntry,
    ToolControlSettings,
    ToolControlUpdateRequest,
    ToolRateLimit,
    ToolRateLimitDefaults,
)


def _limits(value: Any) -> dict[str, int]:
    """Read a JSONB limits column (the pool's codec decodes it; text tolerated)."""
    decoded = json.loads(value) if isinstance(value, str) else value
    return dict(decoded or {})


def _to_history(row: asyncpg.Record) -> ToolControlHistoryEntry:
    return ToolControlHistoryEntry(
        id=row["id"],
        revision=row["revision"],
        rate_limit=ToolRateLimit(calls_per_minute=row["calls_per_minute"]),
        server_rate_limits=_limits(row["server_rate_limits"]),
        tool_rate_limits=_limits(row["tool_rate_limits"]),
        action=row["action"],
        changed_at=row["changed_at"],
        changed_by=row["changed_by"],
    )


class PostgresToolSettingsStore:
    """``IToolSettingsStore`` over the process's shared pool."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        *,
        defaults: ToolRateLimitDefaults | None = None,
    ) -> None:
        """Initialize the store.

        Args:
            pool: The process's shared pool on the ``entmoot`` schema.
            defaults: The per-tool and per-server ceilings in force where an
                admin stored none, reported on every read as
                ``rate_limit_defaults``. Not persisted: a deployment sets them
                through ``EntmootConfig``.
        """
        self._pool = pool
        self._defaults = defaults or ToolRateLimitDefaults()

    def _connection(self) -> PoolAcquireContext:
        return self._pool.acquire()

    def _to_settings(self, row: asyncpg.Record) -> ToolControlSettings:
        return ToolControlSettings(
            rate_limit=ToolRateLimit(calls_per_minute=row["calls_per_minute"]),
            server_rate_limits=_limits(row["server_rate_limits"]),
            tool_rate_limits=_limits(row["tool_rate_limits"]),
            rate_limit_defaults=self._defaults,
            revision=row["revision"],
            updated_at=row["updated_at"],
            updated_by=row["updated_by"],
        )

    async def get(self) -> ToolControlSettings:
        """Return the stored settings, or defaults at revision 0 when unset."""
        async with self._connection() as conn:
            row = await conn.fetchrow("SELECT * FROM tool_settings WHERE id = 1")
        if row is None:
            return ToolControlSettings(rate_limit_defaults=self._defaults)
        return self._to_settings(row)

    async def update(
        self, request: ToolControlUpdateRequest, *, changed_by: str
    ) -> ToolControlSettings:
        """Replace the settings iff ``expected_revision`` is the stored revision.

        ``server_rate_limits`` and ``tool_rate_limits`` are retain-on-omit: an
        absent map keeps the stored one, so a client editing one scope cannot
        wipe the other; an empty map clears it.

        Raises:
            RevisionConflictError: If the stored revision differs.
        """
        async with self._connection() as conn, conn.transaction():
            current = await conn.fetchrow(
                "SELECT * FROM tool_settings WHERE id = 1 FOR UPDATE"
            )
            current_settings = (
                self._to_settings(current)
                if current
                else ToolControlSettings(rate_limit_defaults=self._defaults)
            )
            current_revision = current_settings.revision
            if current_revision != request.expected_revision:
                raise RevisionConflictError(request.expected_revision, current_revision)
            new_revision = current_revision + 1
            now = datetime.now(UTC)
            server_limits = _json_limits(
                request.server_rate_limits, current_settings.server_rate_limits
            )
            tool_limits = _json_limits(
                request.tool_rate_limits, current_settings.tool_rate_limits
            )
            row = await conn.fetchrow(
                """INSERT INTO tool_settings
                       (id, calls_per_minute, server_rate_limits,
                        tool_rate_limits, revision, updated_at, updated_by)
                   VALUES (1, $1, $2::jsonb, $3::jsonb, $4, $5, $6)
                   ON CONFLICT (id) DO UPDATE
                   SET calls_per_minute = EXCLUDED.calls_per_minute,
                       server_rate_limits = EXCLUDED.server_rate_limits,
                       tool_rate_limits = EXCLUDED.tool_rate_limits,
                       revision = EXCLUDED.revision,
                       updated_at = EXCLUDED.updated_at,
                       updated_by = EXCLUDED.updated_by
                   WHERE tool_settings.revision = $7
                   RETURNING *""",
                request.calls_per_minute,
                server_limits,
                tool_limits,
                new_revision,
                now,
                changed_by,
                current_revision,
            )
            if row is None:
                # Two first writes raced past the empty-table read; the loser
                # sees the winner's revision.
                actual = await conn.fetchval(
                    "SELECT revision FROM tool_settings WHERE id = 1"
                )
                raise RevisionConflictError(request.expected_revision, int(actual))
            await conn.execute(
                """INSERT INTO tool_settings_history
                       (revision, calls_per_minute, server_rate_limits,
                        tool_rate_limits, action, changed_by)
                   VALUES ($1, $2, $3::jsonb, $4::jsonb, $5, $6)""",
                new_revision,
                request.calls_per_minute,
                server_limits,
                tool_limits,
                _action(request.calls_per_minute, server_limits, tool_limits),
                changed_by,
            )
        return self._to_settings(row)

    async def history(
        self, *, limit: int, offset: int
    ) -> list[ToolControlHistoryEntry]:
        """Return audit history entries newest-first."""
        async with self._connection() as conn:
            rows = await conn.fetch(
                """SELECT id, revision, calls_per_minute, server_rate_limits,
                          tool_rate_limits, action, changed_by, changed_at
                   FROM tool_settings_history
                   ORDER BY id DESC
                   LIMIT $1 OFFSET $2""",
                limit,
                offset,
            )
        return [_to_history(row) for row in rows]


def _json_limits(
    requested: dict[str, int] | None, stored: dict[str, int]
) -> dict[str, int]:
    """The limits to store: the request's, else the stored ones.

    Bound as a dict: the shared pool's jsonb codec encodes it. A ``json.dumps``
    string would land as a jsonb string scalar.
    """
    return dict(stored if requested is None else requested)


def _action(
    calls_per_minute: int, server_limits: dict[str, int], tool_limits: dict[str, int]
) -> str:
    """Name the write for the audit log: a reset to defaults, or an update."""
    is_default = (
        calls_per_minute == DEFAULT_TOOL_CALLS_PER_MINUTE
        and server_limits == {}
        and tool_limits == {}
    )
    return "reset" if is_default else "update"


__all__ = ["PostgresToolSettingsStore"]
