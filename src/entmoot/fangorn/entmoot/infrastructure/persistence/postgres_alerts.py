"""PostgreSQL implementation of AlertStore."""

from __future__ import annotations

from typing import Any

import asyncpg

from fangorn.entmoot.domain.interfaces.alert_store import AlertStore
from fangorn.entmoot.domain.models.alert import Alert, AlertState


class PostgresAlertStore(AlertStore):
    """asyncpg-backed store for monitors and per-user dismissals.

    One row per monitor in ``entmoot.alerts``, keyed by (workspace_id, id) and
    addressed by the script via (workspace_id, script_id, name). Dismissals live
    in ``entmoot.alert_acknowledgements``, one row per (user, alert), updated in
    place — so the notification feed is a join, not a log.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Create the store.

        Args:
            pool: The process's shared entmoot pool (``search_path=entmoot``).
                The entrypoint that built it owns its lifecycle.
        """
        self._pool = pool

    @property
    def pool(self) -> asyncpg.Pool:
        return self._pool

    @staticmethod
    def _parse_alert(row: asyncpg.Record) -> Alert:
        return Alert(
            id=row["id"],
            workspace_id=row["workspace_id"],
            name=row["name"],
            description=row["description"],
            script_id=row["script_id"],
            state=row["state"],
            reason=row["reason"],
            details=row["details"] or {},
            source_dataset_ids=row["source_dataset_ids"] or [],
            state_changed_at=row["state_changed_at"],
            last_execution_id=row["last_execution_id"],
            last_run_at=row["last_run_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def declare(
        self,
        workspace_id: str,
        script_id: str,
        name: str,
        *,
        state: AlertState,
        reason: str,
        details: dict[str, Any],
        source_dataset_ids: list[str],
        description: str,
        execution_id: str | None,
        alert_id: str,
    ) -> Alert:
        # `alerts.state` inside DO UPDATE is the pre-update value, so
        # state_changed_at advances only on a genuine change. That single column is
        # what makes the feed derivable and replaces cooldown_minutes: a monitor
        # reporting alarm on twenty consecutive runs changed once, so it produces
        # one feed entry — with no suppression window to tune and no missed
        # re-alarm after a recovery.
        #
        # It also lets the card say "alarming since 09:14" rather than restating
        # the last run's timestamp.
        row = await self.pool.fetchrow(
            """
            INSERT INTO alerts (
                workspace_id, id, name, description, script_id,
                state, reason, details, source_dataset_ids, state_changed_at,
                last_execution_id, last_run_at
            ) VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9, NOW(), $10, NOW()
            )
            ON CONFLICT (workspace_id, script_id, name) DO UPDATE SET
                state = EXCLUDED.state,
                reason = EXCLUDED.reason,
                details = EXCLUDED.details,
                source_dataset_ids = EXCLUDED.source_dataset_ids,
                description = CASE
                    WHEN EXCLUDED.description <> '' THEN EXCLUDED.description
                    ELSE alerts.description
                END,
                state_changed_at = CASE
                    WHEN alerts.state <> EXCLUDED.state THEN NOW()
                    ELSE alerts.state_changed_at
                END,
                last_execution_id = EXCLUDED.last_execution_id,
                last_run_at = NOW(),
                updated_at = NOW()
            RETURNING *
            """,
            workspace_id,
            alert_id,
            name,
            description,
            script_id,
            state,
            reason,
            details,
            source_dataset_ids,
            execution_id,
        )
        return self._parse_alert(row)

    async def get(self, workspace_id: str, alert_id: str) -> Alert | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM alerts WHERE workspace_id = $1 AND id = $2",
            workspace_id,
            alert_id,
        )
        return self._parse_alert(row) if row else None

    async def list(
        self,
        workspace_ids: list[str],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Alert]:
        if not workspace_ids:
            return []
        # Alarming first, then most-recently-changed. A monitoring wall is read for
        # what is wrong right now, so ordering is a DB decision and the card grid
        # stays a pure renderer.
        rows = await self.pool.fetch(
            """
            SELECT * FROM alerts
            WHERE workspace_id = ANY($1::text[])
            ORDER BY (state = 'alarm') DESC,
                     state_changed_at DESC NULLS LAST,
                     name ASC, workspace_id, id
            LIMIT $2 OFFSET $3
            """,
            workspace_ids,
            limit,
            offset,
        )
        return [self._parse_alert(r) for r in rows]

    async def list_for_script(
        self, workspace_id: str, script_id: str, name: str | None = None
    ) -> list[Alert]:
        rows = await self.pool.fetch(
            """
            SELECT * FROM alerts
            WHERE workspace_id = $1 AND script_id = $2
              AND ($3::text IS NULL OR name = $3)
            ORDER BY (state = 'alarm') DESC, name ASC, id
            """,
            workspace_id,
            script_id,
            name,
        )
        return [self._parse_alert(r) for r in rows]

    @staticmethod
    async def _delete_by_id(conn, workspace_id: str, alert_id: str) -> bool:
        # The ack-then-alert cascade, defined ONCE. Acknowledgements are keyed by
        # user while alerts are keyed by workspace, so no single-column FK spans
        # them and ON DELETE CASCADE cannot; deleting both together is what keeps a
        # dismissal from outliving its monitor and silently suppressing a later
        # monitor that reuses the id. Runs on the caller's connection so both
        # delete paths share one transaction — add a third dependent table here and
        # every caller inherits it, instead of one path silently drifting.
        await conn.execute(
            "DELETE FROM alert_acknowledgements "
            "WHERE workspace_id = $1 AND alert_id = $2",
            workspace_id,
            alert_id,
        )
        result = await conn.execute(
            "DELETE FROM alerts WHERE workspace_id = $1 AND id = $2",
            workspace_id,
            alert_id,
        )
        return result.split()[-1] != "0"

    async def delete(self, workspace_id: str, alert_id: str) -> bool:
        async with self.pool.acquire() as conn, conn.transaction():
            return await self._delete_by_id(conn, workspace_id, alert_id)

    async def delete_by_name(
        self, workspace_id: str, script_id: str, name: str
    ) -> bool:
        # Resolve the id from (workspace, script, name) — the tuple declare
        # upserts on — then delete through the same id-keyed cascade as delete().
        # One transaction so a concurrent re-declare can't slip a row between the
        # lookup and the delete.
        async with self.pool.acquire() as conn, conn.transaction():
            alert_id = await conn.fetchval(
                "SELECT id FROM alerts "
                "WHERE workspace_id = $1 AND script_id = $2 AND name = $3",
                workspace_id,
                script_id,
                name,
            )
            if alert_id is None:
                return False
            return await self._delete_by_id(conn, workspace_id, alert_id)

    async def list_feed(
        self,
        workspace_id: str,
        user_id: str,
        *,
        limit: int = 50,
    ) -> list[Alert]:
        # The whole notification system, in one query. An alarming monitor is in
        # this user's feed unless they acknowledged it at or after its current
        # state_changed_at — so a recovery-then-rebreak reappears for free, and
        # nothing is stored per firing.
        #
        # LEFT JOIN (not NOT EXISTS) because the common case is no ack row at all;
        # the join is served by the acknowledgements PK and the driving scan by the
        # partial index on alarming alerts.
        rows = await self.pool.fetch(
            """
            SELECT a.* FROM alerts a
            LEFT JOIN alert_acknowledgements ack
                   ON ack.workspace_id = a.workspace_id
                  AND ack.alert_id = a.id
                  AND ack.user_id = $2
            WHERE a.workspace_id = $1
              AND a.state = 'alarm'
              AND (
                  ack.acknowledged_at IS NULL
                  OR ack.acknowledged_at < a.state_changed_at
              )
            ORDER BY a.state_changed_at DESC NULLS LAST, a.id
            LIMIT $3
            """,
            workspace_id,
            user_id,
            limit,
        )
        return [self._parse_alert(r) for r in rows]

    async def acknowledge(self, workspace_id: str, user_id: str, alert_id: str) -> bool:
        # Upsert, so dismissing is idempotent and the table stays bounded by
        # users × monitors rather than growing per dismissal. The stored timestamp
        # is what a later state change is compared against.
        #
        # Each parameter carries an explicit ::text cast. In a bare
        # ``SELECT $2, $1, $3`` whose params ALSO appear in the WHERE EXISTS
        # subquery, asyncpg deduces each param's type from two positions and
        # rejects the mismatch with AmbiguousParameterError; the casts pin one
        # type per param so the prepared statement is unambiguous.
        result = await self.pool.execute(
            """
            INSERT INTO alert_acknowledgements (
                user_id, workspace_id, alert_id, acknowledged_at
            )
            SELECT $2::text, $1::text, $3::text, NOW()
            WHERE EXISTS (
                SELECT 1 FROM alerts
                WHERE workspace_id = $1::text AND id = $3::text
            )
            ON CONFLICT (user_id, workspace_id, alert_id) DO UPDATE SET
                acknowledged_at = NOW()
            """,
            workspace_id,
            user_id,
            alert_id,
        )
        return result.split()[-1] != "0"
