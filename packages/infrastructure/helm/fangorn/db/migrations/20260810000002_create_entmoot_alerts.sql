-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Alerts: a monitor whose state its own script declares.
--
-- This replaces the alerts.alert_rules / subscriptions / alert_events triad and
-- the server-side condition evaluator. The old design asked a separate service to
-- re-derive "is this bad?" from a persisted artifact, which forced scripts to
-- leave evidence datasets behind (one catalogue row per run, per output) purely so
-- a threshold could be read off their row count. The script already holds the rows
-- and already knows the answer, so it declares it directly via the ``alerts`` SDK
-- namespace and this table stores the result.
--
-- It lives in entmoot, next to the script that owns it, for the same reason the
-- script row does: state is DECLARED BY A RUN. The writer is always the executor
-- mid-run, the state is meaningless without the execution that produced it, and
-- (workspace_id, script_id, name) is the identity — so a monitor is an aspect of a
-- script, not an independent resource. That co-location is what lets the
-- relationship below be a real foreign key instead of an id pointing hopefully
-- across a service boundary.
--
-- Consequences worth stating: ``state`` is server-authoritative (the UI card's
-- colour is this column, not a client-side derivation), and there is no
-- intermediate dataset to expire, so no TTL column and no reaper.
CREATE TABLE IF NOT EXISTS alerts (
    workspace_id      VARCHAR(255) NOT NULL,
    id                VARCHAR(255) NOT NULL,
    name              TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    script_id         VARCHAR(255) NOT NULL,
    state             TEXT NOT NULL DEFAULT 'unknown'
                          CHECK (state IN ('ok', 'alarm', 'unknown')),
    reason            TEXT NOT NULL DEFAULT '',
    -- The evidence that justified the current state, carried inline (bounded by
    -- the SDK) instead of persisted as a dataset. This is what the "why is this
    -- alarming?" card click renders.
    details           JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- The datasets the judgement was actually made about. Lineage is already
    -- traceable through last_execution_id, but a run may touch a dozen datasets
    -- and that alone doesn't say which ones the alarm was about. These ids are the
    -- entry points into the existing lineage graph.
    source_dataset_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- When the state last CHANGED, not when it was last written. A monitor that
    -- reports alarm on twenty consecutive runs changed once; that distinction is
    -- what makes notify-on-transition correct and replaces cooldown_minutes.
    state_changed_at  TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    last_execution_id VARCHAR(255),
    last_run_at       TIMESTAMP WITH TIME ZONE,
    created_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    PRIMARY KEY (workspace_id, id),
    -- Now expressible, and the point of the move: a monitor cannot outlive the
    -- script that declares it. While alerts lived in xylem, script_id was an
    -- unenforced string pointing at another service's table, so deleting a script
    -- left its monitors behind as permanently-stale cards that nothing would ever
    -- update again (the card would sit at its last declared state forever).
    -- ON DELETE CASCADE makes script deletion clean up its monitors in one step
    -- rather than needing a reaper or a cross-service cleanup call.
    CONSTRAINT fk_alerts_script
        FOREIGN KEY (workspace_id, script_id)
        REFERENCES scripts (workspace_id, id)
        ON DELETE CASCADE
);

-- The script's own state write resolves its alert by (workspace, script, name):
-- the SDK addresses a monitor by the name the author wrote, not by an id it would
-- have to thread through the code.
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_script_name
    ON alerts (workspace_id, script_id, name);

-- The monitoring viewport surfaces alarming cards first; a partial index keeps
-- that ordering cheap as ok monitors accumulate.
CREATE INDEX IF NOT EXISTS idx_alerts_alarming
    ON alerts (workspace_id, state_changed_at DESC)
    WHERE state = 'alarm';

-- Acknowledgements: the per-user half of the notification feed.
--
-- There is deliberately NO notifications table. A notification is not a thing that
-- happens, it is a *view*: "monitors in alarm that I haven't dismissed since they
-- last changed". The alerts table above already records state and
-- state_changed_at, so storing a row per firing would duplicate that — and would
-- grow without bound, which is exactly what the old alert_events table did.
--
-- The only genuinely per-user fact is the dismissal, so that is the only thing
-- stored. One row per (user, alert) — updated in place, never appended — so this
-- table is bounded by users × monitors, not by time. The feed is a LEFT JOIN
-- against it (see AlertStore.list_feed).
--
-- Dismissal is remembered as a TIMESTAMP rather than a boolean so a monitor that
-- recovers and breaks again re-notifies for free: the new state_changed_at is
-- simply later than the old acknowledgement.
CREATE TABLE IF NOT EXISTS alert_acknowledgements (
    user_id         VARCHAR(255) NOT NULL,
    workspace_id    VARCHAR(255) NOT NULL,
    alert_id        VARCHAR(255) NOT NULL,
    acknowledged_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, workspace_id, alert_id)
);

-- The feed query drives from alarming alerts and joins acknowledgements by
-- (workspace, alert, user); this index serves that join and the cascade delete
-- when a monitor is removed.
--
-- Note this is NOT an FK to alerts: acknowledgements are keyed by user while
-- alerts are keyed by workspace, and a dismissal must be deletable independently.
-- AlertStore._delete_by_id performs that cascade in one transaction.
CREATE INDEX IF NOT EXISTS idx_alert_acks_alert
    ON alert_acknowledgements (workspace_id, alert_id);

-- Reset to the login role for the copy below, and so dbmate's version-record
-- INSERT into the postgres-owned public.schema_migrations runs as the connection
-- user rather than entmoot_user (which lacks the grant → the whole migration
-- rolls back). The copy needs it too: bootstrap grants entmoot_user USAGE on
-- schema entmoot only, so reading xylem.alerts as that role fails with
-- "permission denied for schema xylem".
RESET ROLE;

-- Carry over live monitors and their dismissals.
--
-- Runs AFTER 20260810000001, so entmoot.scripts is already populated and the FK
-- above can resolve.
--
-- Filtered on the script existing, which is the one thing a straight copy cannot
-- do: xylem.alerts.script_id was an unenforced string, so it may point at a
-- script that no longer exists. Those rows are exactly the permanently-stale
-- cards the FK exists to make impossible — the FK would reject them and roll the
-- whole migration back, so they are dropped deliberately rather than carried into
-- a table whose whole point is that they cannot be represented. They are counted
-- in the NOTICE rather than discarded silently.
--
-- Monitor state is re-declared by the next run of its script, so a missed row
-- self-heals. Acknowledgements do NOT: a dismissal is the only genuinely per-user
-- fact here, and losing it makes every dismissed card re-notify at once.
--
-- Guarded on the source existing (no-op on a fresh cluster) and ON CONFLICT DO
-- NOTHING so a re-run is idempotent.
DO $$
DECLARE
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
        ON CONFLICT (workspace_id, id) DO NOTHING;

        RAISE NOTICE
            'Copied % monitor(s) from xylem.alerts (% orphaned row(s) skipped)',
            (SELECT count(*) FROM entmoot.alerts), orphaned;
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'alert_acknowledgements'
    ) THEN
        -- Only dismissals whose monitor came across; the rest have nothing left
        -- to dismiss.
        INSERT INTO entmoot.alert_acknowledgements (
            user_id, workspace_id, alert_id, acknowledged_at
        )
        SELECT k.user_id, k.workspace_id, k.alert_id, k.acknowledged_at
        FROM xylem.alert_acknowledgements k
        WHERE EXISTS (
            SELECT 1 FROM entmoot.alerts e
            WHERE e.workspace_id = k.workspace_id AND e.id = k.alert_id
        )
        ON CONFLICT (user_id, workspace_id, alert_id) DO NOTHING;
    END IF;
END $$;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP INDEX IF EXISTS idx_alert_acks_alert;
DROP TABLE IF EXISTS alert_acknowledgements;
DROP INDEX IF EXISTS idx_alerts_alarming;
DROP INDEX IF EXISTS idx_alerts_script_name;
DROP TABLE IF EXISTS alerts;

RESET ROLE;
