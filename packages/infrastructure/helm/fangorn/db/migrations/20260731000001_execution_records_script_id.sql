-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Persist which script a run belongs to. Script identity previously lived only
-- on the ephemeral Valkey execution hash (set by create_and_enqueue), so once
-- that TTL'd there was no way to list a script's run history from Postgres. The
-- scripts viewport needs "the last N runs of THIS script", so record it on the
-- durable execution row. NULL for non-script runs (chat).
ALTER TABLE execution_records ADD COLUMN IF NOT EXISTS script_id VARCHAR(255);

-- Partial index: the only query is "runs for a given script, newest first",
-- and only script runs carry a script_id — so index just those rows.
CREATE INDEX IF NOT EXISTS idx_executions_script_id
    ON execution_records (script_id, started_at DESC)
    WHERE script_id IS NOT NULL;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP INDEX IF EXISTS idx_executions_script_id;
ALTER TABLE execution_records DROP COLUMN IF EXISTS script_id;

RESET ROLE;
