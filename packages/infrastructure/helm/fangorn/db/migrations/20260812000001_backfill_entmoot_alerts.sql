-- migrate:up

-- Backfill the monitors and dismissals that 20260810000002 copies.
--
-- Why this exists as a SEPARATE migration rather than a fix to that one: dbmate
-- records a migration as applied and never runs it again, so EDITING an applied
-- migration is a silent no-op. 20260810000002 shipped mid-development without a
-- copy block; every environment that deployed the branch before the copy was added
-- has it recorded as applied, and would therefore never carry the rows over.
-- Verified on the dev cluster: 33 monitors whose script resolved and all 3
-- acknowledgements were still only in xylem, while the migration sat recorded as
-- applied.
--
-- On a FRESH database 20260810000002 does the copy and this is a no-op; on an
-- already-migrated one that migration is skipped and this does the work. Both
-- paths converge, which is the point — the outcome must not depend on which
-- revision of the branch an environment happened to deploy first.
--
-- Deliberately re-runnable: every insert is ON CONFLICT DO NOTHING and every
-- source is existence-guarded, so applying it on a database that already has the
-- rows changes nothing.
--
-- Same FK-safe filter as the original: only monitors whose script resolves in
-- entmoot.scripts. xylem.alerts.script_id was an unenforced string, so a live row
-- may point at a deleted script — exactly what the new foreign key cannot
-- represent. An unfiltered INSERT would violate the constraint and abort the
-- migration.

SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Reset before the cross-schema read: entmoot_user has USAGE on schema entmoot
-- only, so reading xylem.* as that role fails with "permission denied for schema
-- xylem". Also required for dbmate's own version-record INSERT.
RESET ROLE;

DO $$
DECLARE
    copied_alerts bigint := 0;
    copied_acks bigint := 0;
    orphaned bigint := 0;
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'alerts'
    ) THEN
        SELECT count(*) INTO orphaned
        FROM xylem.alerts a
        WHERE NOT EXISTS (
            SELECT 1 FROM entmoot.scripts s
            WHERE s.workspace_id = a.workspace_id AND s.id = a.script_id
        );

        WITH moved AS (
            INSERT INTO entmoot.alerts (
                workspace_id, id, name, description, script_id, state, reason,
                details, source_dataset_ids, state_changed_at, last_execution_id,
                last_run_at, created_at, updated_at
            )
            SELECT
                a.workspace_id, a.id, a.name, a.description, a.script_id, a.state,
                a.reason, a.details, a.source_dataset_ids, a.state_changed_at,
                a.last_execution_id, a.last_run_at, a.created_at, a.updated_at
            FROM xylem.alerts a
            WHERE EXISTS (
                SELECT 1 FROM entmoot.scripts s
                WHERE s.workspace_id = a.workspace_id AND s.id = a.script_id
            )
              -- A monitor is addressed by its NATURAL key (workspace, script,
              -- name) — there is a unique index on it. A script that has run since
              -- the table was created has already re-declared its monitors under
              -- NEW ids, so the stale xylem row would collide on that index even
              -- though its id is free. Skip it: the live declared state is newer
              -- and authoritative, and overwriting it with a pre-move snapshot
              -- would resurrect a state the script no longer reports.
              AND NOT EXISTS (
                SELECT 1 FROM entmoot.alerts e
                WHERE e.workspace_id = a.workspace_id
                  AND e.script_id = a.script_id
                  AND e.name = a.name
            )
            ON CONFLICT (workspace_id, id) DO NOTHING
            RETURNING 1
        )
        SELECT count(*) INTO copied_alerts FROM moved;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'alert_acknowledgements'
    ) THEN
        -- A lost dismissal is the one non-self-healing loss here —
        -- monitor STATE is re-declared by the next run of its script, but an
        -- acknowledgement is the only genuinely per-user fact, and losing it
        -- re-notifies every previously-dismissed card at once.
        WITH moved AS (
            INSERT INTO entmoot.alert_acknowledgements (
                user_id, workspace_id, alert_id, acknowledged_at
            )
            -- Joined through the NATURAL key, not the id. A monitor the alert
            -- copy skipped (because the script re-declared it under a new id)
            -- still EXISTS live — under that new id. Matching on the old id would
            -- silently drop its dismissal, which is the one loss here that does
            -- not self-heal: the card would re-notify every user who had
            -- dismissed it.
            SELECT k.user_id, k.workspace_id, e.id, k.acknowledged_at
            FROM xylem.alert_acknowledgements k
            JOIN xylem.alerts xa
              ON xa.workspace_id = k.workspace_id AND xa.id = k.alert_id
            JOIN entmoot.alerts e
              ON e.workspace_id = xa.workspace_id
             AND e.script_id = xa.script_id
             AND e.name = xa.name
            ON CONFLICT (user_id, workspace_id, alert_id) DO NOTHING
            RETURNING 1
        )
        SELECT count(*) INTO copied_acks FROM moved;
    END IF;

    RAISE NOTICE
        'Backfill: % monitor(s), % dismissal(s); % orphaned row(s) skipped',
        copied_alerts, copied_acks, orphaned;
END $$;

-- migrate:down

-- Intentionally empty. This migration only ever ADDS rows that already exist in
-- xylem, so there is nothing to undo that would not also destroy monitors a
-- script has since re-declared. 20260810000002's own down migration drops the
-- tables outright, which is the real rollback.
SELECT 1;
