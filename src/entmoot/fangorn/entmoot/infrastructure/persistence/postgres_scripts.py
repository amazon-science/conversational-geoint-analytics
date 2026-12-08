"""PostgreSQL implementation of ScriptStore."""

from __future__ import annotations

from datetime import datetime

import asyncpg

from fangorn.entmoot.domain.interfaces.script_store import ScriptStore
from fangorn.entmoot.domain.models.script import Script


class PostgresScriptStore(ScriptStore):
    """asyncpg-backed store for scripts (plans-as-code).

    One row per script in ``entmoot.scripts``, keyed by (workspace_id, id). The
    ``schedule_enabled`` partial index makes scheduler discovery an indexed
    lookup instead of a catalogue scan.

    ``schedule_context`` is the declared owner, stored opaquely. No statement here
    filters on a key inside it: the scheduler stands on real columns
    (``schedule_enabled``, the ``updated_at`` CAS). It carries no credential:
    a scheduled run's authority is derived from the owner's live membership.

    Runs reference their script through ``fk_execution_records_script``
    (``ON DELETE SET NULL``), so deleting a script here keeps its run history but
    unlinks it.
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
    def _parse_row(row: asyncpg.Record) -> Script:
        return Script(
            id=row["id"],
            workspace_id=row["workspace_id"],
            name=row["name"],
            description=row["description"],
            code=row["code"],
            params=row["params"] or {},
            sdk_scopes=row["sdk_scopes"] or [],
            version=row["version"],
            cron_schedule=row["cron_schedule"],
            schedule_timezone=row["schedule_timezone"],
            schedule_enabled=row["schedule_enabled"],
            schedule_context=row["schedule_context"],
            provenance=row["provenance"],
            last_execution_id=row["last_execution_id"],
            last_run_at=row["last_run_at"],
            schedule_consecutive_failures=row["schedule_consecutive_failures"],
            schedule_suspended_at=row["schedule_suspended_at"],
            schedule_suspend_reason=row["schedule_suspend_reason"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    async def put(self, script: Script) -> None:
        # Content-only upsert. Schedule columns (cron/enabled/timezone/context)
        # are owned by update_schedule() and are intentionally NOT in the
        # ON CONFLICT set — so editing a script's code never resets a live
        # schedule or its derived owner context. On first insert they take
        # their table defaults (unscheduled).
        await self.pool.execute(
            """
            INSERT INTO scripts (
                workspace_id, id, name, description, code, params, sdk_scopes,
                version, provenance
            ) VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9
            )
            ON CONFLICT (workspace_id, id) DO UPDATE SET
                name = EXCLUDED.name,
                description = EXCLUDED.description,
                code = EXCLUDED.code,
                params = EXCLUDED.params,
                sdk_scopes = EXCLUDED.sdk_scopes,
                version = EXCLUDED.version,
                provenance = EXCLUDED.provenance,
                updated_at = NOW()
            """,
            script.workspace_id,
            script.id,
            script.name,
            script.description,
            script.code,
            script.params,
            script.sdk_scopes,
            script.version,
            script.provenance or None,
        )

    async def get(self, workspace_id: str, script_id: str) -> Script | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM scripts WHERE workspace_id = $1 AND id = $2",
            workspace_id,
            script_id,
        )
        return self._parse_row(row) if row else None

    async def get_by_name(self, workspace_id: str, name: str) -> Script | None:
        # Most-recently-EDITED match wins if names collide, so a save-by-name
        # reuses the version the user is actually authoring. Ordering by
        # last_run_at instead would be wrong: if a user saves a new version of a
        # script while an older namesake is mid-run, the old one still has the
        # newer last_run_at and would shadow the just-saved version. updated_at is
        # bumped by save/edit (mark_run touches only last_run_at), so it tracks
        # authoring order — the identity a save-by-name should resolve to.
        row = await self.pool.fetchrow(
            "SELECT * FROM scripts WHERE workspace_id = $1 AND name = $2 "
            "ORDER BY updated_at DESC NULLS LAST, id LIMIT 1",
            workspace_id,
            name,
        )
        return self._parse_row(row) if row else None

    async def list(
        self,
        workspace_ids: list[str],
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Script]:
        if not workspace_ids:
            return []
        # Most-recently-run first, then never-run by name — the analyst's mental
        # model is "what ran lately". Sorting here (not in the UI) keeps the
        # frontend a pure renderer and makes order a single indexed DB decision.
        rows = await self.pool.fetch(
            "SELECT * FROM scripts WHERE workspace_id = ANY($1::text[]) "
            "ORDER BY last_run_at DESC NULLS LAST, name ASC, workspace_id, id "
            "LIMIT $2 OFFSET $3",
            workspace_ids,
            limit,
            offset,
        )
        return [self._parse_row(r) for r in rows]

    async def list_scheduled(
        self,
        workspace_ids: list[str] | None = None,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Script]:
        if workspace_ids is None:
            rows = await self.pool.fetch(
                "SELECT * FROM scripts WHERE schedule_enabled "
                "ORDER BY created_at DESC, workspace_id, id LIMIT $1 OFFSET $2",
                limit,
                offset,
            )
        elif not workspace_ids:
            return []
        else:
            rows = await self.pool.fetch(
                "SELECT * FROM scripts WHERE schedule_enabled "
                "AND workspace_id = ANY($1::text[]) "
                "ORDER BY created_at DESC, workspace_id, id LIMIT $2 OFFSET $3",
                workspace_ids,
                limit,
                offset,
            )
        return [self._parse_row(r) for r in rows]

    async def update_schedule(
        self,
        workspace_id: str,
        script_id: str,
        *,
        cron_schedule: str | None,
        schedule_timezone: str,
        schedule_enabled: bool,
        schedule_context: dict | None,
        expected_updated_at: datetime | None,
    ) -> bool:
        # Optimistic concurrency: the write only lands if the row's updated_at
        # still equals the value the caller observed. IS NOT DISTINCT FROM, not
        # `=`: updated_at is nullable (the column defaults NOW() but is not
        # NOT NULL, and a backfilled row may carry NULL), so a plain `= $7` with
        # an observed None becomes `= NULL`, matches nothing, and wedges the row
        # permanently unschedulable/undeletable. The null-safe operator matches
        # None-to-None while still comparing real timestamps otherwise.
        #
        # This statement itself sets updated_at = NOW(), so every schedule write
        # moves the token — two concurrent reconfigurations read the same
        # updated_at, the first wins and advances it, and the second's predicate
        # no longer matches (0 rows → the caller reports a conflict). A SUCCESSFUL
        # run (mark_run) deliberately does NOT touch updated_at; but a FAILED
        # scheduled run (record_scheduled_failure, below) and a code re-save (put
        # on conflict) DO advance it, so a reconfiguration that races one of those
        # loses the swap and retries.
        #
        # Reconfiguring a schedule is also the resume path: clear the auto-suspend
        # markers and the failure streak so re-enabling a plan (or editing its
        # cron) starts from a clean slate rather than tripping the backstop again
        # on a single stale count.
        result = await self.pool.execute(
            """
            UPDATE scripts SET
                cron_schedule = $3,
                schedule_timezone = $4,
                schedule_enabled = $5,
                schedule_context = $6,
                schedule_consecutive_failures = 0,
                schedule_suspended_at = NULL,
                schedule_suspend_reason = NULL,
                updated_at = NOW()
            WHERE workspace_id = $1
              AND id = $2
              AND updated_at IS NOT DISTINCT FROM $7
            """,
            workspace_id,
            script_id,
            cron_schedule,
            schedule_timezone,
            schedule_enabled,
            schedule_context or None,
            expected_updated_at,
        )
        return result.split()[-1] != "0"

    async def mark_run(
        self, workspace_id: str, script_id: str, execution_id: str
    ) -> bool:
        # A successful run resets the auto-suspend failure streak: a script that
        # runs clean is healthy, so a run of transient failures before it must not
        # accumulate toward suspension. mark_run is called only on success (the
        # worker's failure path routes to record_scheduled_failure instead), so
        # this is the single reset point. The suspend markers are deliberately NOT
        # cleared here — re-enabling is an explicit user action (update_schedule),
        # and a suspended plan does not fire, so it cannot reach a success anyway.
        result = await self.pool.execute(
            "UPDATE scripts SET last_execution_id = $3, last_run_at = NOW(), "
            "schedule_consecutive_failures = 0 "
            "WHERE workspace_id = $1 AND id = $2",
            workspace_id,
            script_id,
            execution_id,
        )
        return result.split()[-1] != "0"

    async def record_scheduled_failure(
        self,
        workspace_id: str,
        script_id: str,
        *,
        threshold: int,
        reason: str,
        permanent: bool = False,
    ) -> bool:
        """Count a failed scheduled run and auto-suspend it.

        Increments ``schedule_consecutive_failures`` and, in the same statement,
        trips the backstop when the run is ``permanent`` (a referenced tool/server
        that no longer resolves — no retry can succeed, so suspend on the first
        occurrence) OR the incremented count reaches ``threshold``. Tripping sets
        ``schedule_enabled`` FALSE (so the scheduler stops firing it) and stamps
        ``schedule_suspended_at``/``schedule_suspend_reason`` so the suspension is
        an inspectable plan status rather than a silent stop.

        The trip is guarded on the plan not being already suspended, so a repeat
        failure never re-stamps the reason or re-notifies. Notify-once is then a
        transition test — was-active-now-suspended — computed from the prior
        ``schedule_suspended_at`` captured by the CTE. That CTE takes ``FOR
        UPDATE`` so two concurrent finalizations of the same plan serialize: the
        second re-reads the now-suspended row and reports no transition, rather
        than both racing on a stale NULL and double-notifying.

        Args:
            workspace_id: Owning workspace.
            script_id: Script whose scheduled run failed.
            threshold: Consecutive-failure count at which to suspend (K).
            reason: Human-readable suspension reason, stored when it trips.
            permanent: When True, suspend on this failure regardless of the count.

        Returns:
            True only on the transition into suspension, so the caller emits
            exactly one notification. False otherwise, including a repeat failure
            of an already-suspended plan or when the script row does not exist.
        """
        row = await self.pool.fetchrow(
            """
            WITH prev AS (
                SELECT schedule_suspended_at AS old_suspended_at
                FROM scripts
                WHERE workspace_id = $1 AND id = $2
                FOR UPDATE
            )
            UPDATE scripts AS s SET
                schedule_consecutive_failures = s.schedule_consecutive_failures + 1,
                schedule_enabled = CASE
                    WHEN prev.old_suspended_at IS NULL
                         AND ($5 OR s.schedule_consecutive_failures + 1 >= $3)
                    THEN FALSE ELSE s.schedule_enabled END,
                schedule_suspended_at = CASE
                    WHEN prev.old_suspended_at IS NULL
                         AND ($5 OR s.schedule_consecutive_failures + 1 >= $3)
                    THEN NOW() ELSE s.schedule_suspended_at END,
                schedule_suspend_reason = CASE
                    WHEN prev.old_suspended_at IS NULL
                         AND ($5 OR s.schedule_consecutive_failures + 1 >= $3)
                    THEN $4 ELSE s.schedule_suspend_reason END,
                updated_at = NOW()
            FROM prev
            WHERE s.workspace_id = $1 AND s.id = $2
            RETURNING (
                prev.old_suspended_at IS NULL
                AND s.schedule_suspended_at IS NOT NULL
            ) AS just_suspended
            """,
            workspace_id,
            script_id,
            threshold,
            reason,
            permanent,
        )
        if row is None:
            return False
        return bool(row["just_suspended"])

    async def delete(
        self,
        workspace_id: str,
        script_id: str,
        *,
        expected_updated_at: datetime | None,
    ) -> bool:
        # Compare-and-swap on updated_at: the delete only lands if the row still
        # carries the updated_at the caller observed, so a concurrent reschedule
        # (which advances updated_at) cannot slip between the read and the delete.
        # IS NOT DISTINCT FROM, not `=`: updated_at is nullable, so a `= NULL`
        # for a NULL-updated_at row would match nothing and make the script
        # permanently undeletable (see update_schedule).
        result = await self.pool.execute(
            """
            DELETE FROM scripts
            WHERE workspace_id = $1
              AND id = $2
              AND updated_at IS NOT DISTINCT FROM $3
            """,
            workspace_id,
            script_id,
            expected_updated_at,
        )
        return result.split()[-1] != "0"
