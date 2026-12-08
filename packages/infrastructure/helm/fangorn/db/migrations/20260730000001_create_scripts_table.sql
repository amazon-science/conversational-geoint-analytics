-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Scripts: agent-authored plans-as-code. A script is a flat unit — metadata +
-- Python code + optional cron — that the ScriptExecutor runs in the sandbox.
-- This replaces the old dataset-per-plan storage (Plan serialized to S3/Iceberg
-- and registered in dataset_metadata): scripts no longer pollute the dataset
-- catalogue, delete is a cheap row delete, and scheduler discovery is a single
-- indexed query instead of a full catalogue scan (#700).
CREATE TABLE IF NOT EXISTS scripts (
    workspace_id      VARCHAR(255) NOT NULL,
    id                VARCHAR(255) NOT NULL,
    name              TEXT NOT NULL,
    description       TEXT NOT NULL DEFAULT '',
    code              TEXT NOT NULL,
    params            JSONB NOT NULL DEFAULT '{}'::jsonb,
    sdk_scopes        JSONB NOT NULL DEFAULT '[]'::jsonb,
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

-- The scheduler queries only schedule-enabled scripts every 60s. A partial
-- index turns that from a full-table scan (the #700 mirage) into an indexed
-- lookup over just the scheduled rows.
CREATE INDEX IF NOT EXISTS idx_scripts_schedule_enabled
    ON scripts (schedule_enabled)
    WHERE schedule_enabled;

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user, not
-- xylem_user (which lacks the grant → "permission denied for table
-- schema_migrations" → the whole migration transaction rolls back). Matches the
-- convention in 20260722000001.
RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP INDEX IF EXISTS idx_scripts_schedule_enabled;
DROP TABLE IF EXISTS scripts;

RESET ROLE;
