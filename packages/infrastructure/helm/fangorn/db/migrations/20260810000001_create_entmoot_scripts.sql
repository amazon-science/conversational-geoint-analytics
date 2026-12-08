-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Scripts move from xylem to entmoot: a script is an execution concern.
--
-- Every reader of this row is an execution component — the executor that runs the
-- code, the scheduler that decides when, the viewport that reports what happened.
-- Its run history already lives here (execution_records.script_id), so the row was
-- the only part of a script that lived elsewhere, and the worker paid a
-- GET /api/v1/scripts/{id} on every single run to fetch it. Co-located, that hop
-- is a local query and a script can be joined to its runs instead of stitched to
-- them across a service boundary.
--
-- Shape is otherwise carried over verbatim from xylem.scripts (20260730000001) so
-- the copy below is a straight column-for-column INSERT ... SELECT.
CREATE TABLE IF NOT EXISTS scripts (
    workspace_id      VARCHAR(255) NOT NULL,
    id                VARCHAR(255) NOT NULL,
    name              TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    code              TEXT NOT NULL,
    params            JSONB NOT NULL DEFAULT '{}'::jsonb,
    sdk_scopes        JSONB NOT NULL DEFAULT '[]'::jsonb,
    -- Revision of this script's CONTENT, bumped when the body is edited. Distinct
    -- from provenance->>'sdk_version' (the SDK surface the code was authored
    -- against). The model carried this field but no column existed, so it could
    -- never round-trip; the scheduler needs it persisted to answer "does this
    -- script predate the change that would break it?" rather than surfacing an
    -- opaque 3am failure.
    version           TEXT NOT NULL DEFAULT '0.0.1',
    cron_schedule     TEXT,
    schedule_timezone TEXT NOT NULL DEFAULT 'UTC',
    schedule_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
    schedule_context  JSONB,
    provenance        JSONB,
    last_execution_id VARCHAR(255),
    last_run_at       TIMESTAMP WITH TIME ZONE,
    created_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at        TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    PRIMARY KEY (workspace_id, id)
);

-- The scheduler queries only schedule-enabled scripts every 60s. A partial index
-- turns that from a full-table scan into an indexed lookup over just the
-- scheduled rows.
CREATE INDEX IF NOT EXISTS idx_scripts_schedule_enabled
    ON scripts (schedule_enabled)
    WHERE schedule_enabled;

-- Save-by-name lookup: a save without an id resolves an existing script by
-- (workspace_id, name) so a follow-up save updates in place instead of minting a
-- duplicate card. Deliberately NOT UNIQUE — existing workspaces already carry
-- duplicate-named scripts from before name-based resolution, so a unique
-- constraint would fail to create. The id remains the identity.
CREATE INDEX IF NOT EXISTS idx_scripts_workspace_name
    ON scripts (workspace_id, name);

-- Reset to the login role BEFORE the copy below — one reset serves both the copy
-- (which reads schema xylem, see below) and dbmate's version-record INSERT into
-- the postgres-owned public.schema_migrations, which must run as the connection
-- user rather than entmoot_user (which lacks the grant → the whole migration
-- transaction rolls back). Matches the convention in 20260730000001.
RESET ROLE;

-- Carry over any live scripts, ids and schedules intact.
--
-- Preserving the id is what makes this safe to run while scripts are scheduled: a
-- delegation grant is bound to resource_id = the script id (20260804000001), so a
-- new id would silently orphan every grant and every scheduled script would stop
-- firing. Ids, cron, timezone, and schedule_context (which carries the grant id)
-- all move verbatim.
--
-- Runs as the migration's login role (superuser), NOT entmoot_user, which is why
-- the RESET ROLE above comes first: bootstrap grants entmoot_user USAGE on schema
-- entmoot only, so reading xylem.scripts as that role fails outright with
-- "permission denied for schema xylem". Widening entmoot_user's grants to reach
-- into xylem would be the wrong fix — it would leave a standing cross-schema
-- privilege behind purely to serve a one-time copy.
--
-- Guarded on the source table existing so this is a no-op on a fresh cluster.
-- ON CONFLICT DO NOTHING makes a re-run idempotent.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'scripts'
    ) THEN
        INSERT INTO entmoot.scripts (
            workspace_id, id, name, description, code, params, sdk_scopes,
            cron_schedule, schedule_timezone, schedule_enabled, schedule_context,
            provenance, last_execution_id, last_run_at, created_at, updated_at
        )
        SELECT
            workspace_id, id, name, description, code, params, sdk_scopes,
            cron_schedule, schedule_timezone, schedule_enabled, schedule_context,
            provenance, last_execution_id, last_run_at, created_at, updated_at
        FROM xylem.scripts
        ON CONFLICT (workspace_id, id) DO NOTHING;

        RAISE NOTICE 'Copied % script(s) from xylem.scripts',
            (SELECT count(*) FROM xylem.scripts);
    END IF;
END $$;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- xylem.scripts is deliberately NOT restored here: this DOWN only removes what
-- the UP created. The source table is left in place by the UP (its drop is a
-- separate, later migration) precisely so a rollback has somewhere to fall back
-- to.
DROP INDEX IF EXISTS idx_scripts_workspace_name;
DROP INDEX IF EXISTS idx_scripts_schedule_enabled;
DROP TABLE IF EXISTS scripts;

RESET ROLE;
