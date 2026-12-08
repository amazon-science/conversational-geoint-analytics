-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Alerts: a monitor whose state its own script declares.
--
-- This replaces the alerts.alert_rules / subscriptions / alert_events triad and
-- the server-side condition evaluator. The old design asked a separate service
-- to re-derive "is this bad?" from a persisted artifact, which forced scripts to
-- leave evidence datasets behind (one catalogue row per run, per output) purely
-- so a threshold could be read off their row count. The script already holds the
-- rows and already knows the answer, so it declares it directly via the
-- ``alerts`` SDK namespace and this table stores the result.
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
    -- traceable through last_execution_id (tool_invocations records every call of
    -- that run with its input/output dataset edges), but a run may touch a dozen
    -- datasets and that alone doesn't say which ones the alarm was about. These
    -- ids are the entry points into the existing lineage graph, so "why is this
    -- alarming, and where did that number come from?" is answerable without
    -- persisting an evidence dataset to stand in for the answer.
    source_dataset_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- When the state last CHANGED, not when it was last written. A monitor that
    -- reports alarm on twenty consecutive runs changed once; that distinction is
    -- what makes notify-on-transition correct and replaces cooldown_minutes.
    state_changed_at  TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    last_execution_id VARCHAR(255),
    last_run_at       TIMESTAMP WITH TIME ZONE,
    created_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    PRIMARY KEY (workspace_id, id)
);

-- The script's own state write resolves its alert by (workspace, script, name):
-- the SDK addresses a monitor by the name the author wrote, not by an id it
-- would have to thread through the code.
CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_script_name
    ON alerts (workspace_id, script_id, name);

-- The monitoring viewport surfaces alarming cards first; a partial index keeps
-- that ordering cheap as ok monitors accumulate.
CREATE INDEX IF NOT EXISTS idx_alerts_alarming
    ON alerts (workspace_id, state_changed_at DESC)
    WHERE state = 'alarm';

-- Acknowledgements: the per-user half of the notification feed.
--
-- There is deliberately NO notifications table. A notification is not a thing
-- that happens, it is a *view*: "monitors in alarm that I haven't dismissed since
-- they last changed". The alerts table above already records state and
-- state_changed_at, so storing a row per firing would duplicate that — and would
-- grow without bound, which is exactly what the old alert_events table did (it
-- shipped with a standing "consider partitioning or periodic DELETE for
-- retention" comment, i.e. a reaper waiting to be written).
--
-- The only genuinely per-user fact is the dismissal, so that is the only thing
-- stored. One row per (user, alert) — updated in place, never appended — so this
-- table is bounded by users × monitors, not by time. The feed is a LEFT JOIN
-- against it (see AlertStore.list_feed).
--
-- Dismissal is remembered as a TIMESTAMP rather than a boolean so a monitor that
-- recovers and breaks again re-notifies for free: the new state_changed_at is
-- simply later than the old acknowledgement. That is the same comparison that
-- makes cooldown_minutes unnecessary.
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
CREATE INDEX IF NOT EXISTS idx_alert_acks_alert
    ON alert_acknowledgements (workspace_id, alert_id);

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user rather
-- than xylem_user (which lacks the grant → the whole migration rolls back).
-- Matches the convention in 20260730000001.
RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP INDEX IF EXISTS idx_alert_acks_alert;
DROP TABLE IF EXISTS alert_acknowledgements;
DROP INDEX IF EXISTS idx_alerts_alarming;
DROP INDEX IF EXISTS idx_alerts_script_name;
DROP TABLE IF EXISTS alerts;

RESET ROLE;
