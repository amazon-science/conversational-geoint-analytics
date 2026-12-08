-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Per-server and per-tool calls-per-minute ceilings, as {key: calls} objects.
-- Keys are server ids and qualified tool names (server-id_ToolName). Empty means
-- "no limit of its own", so existing rows keep their behaviour.
ALTER TABLE IF EXISTS tool_settings
    ADD COLUMN IF NOT EXISTS server_rate_limits JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS tool_rate_limits JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE IF EXISTS tool_settings_history
    ADD COLUMN IF NOT EXISTS server_rate_limits JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS tool_rate_limits JSONB NOT NULL DEFAULT '{}'::jsonb;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

ALTER TABLE IF EXISTS tool_settings_history
    DROP COLUMN IF EXISTS tool_rate_limits,
    DROP COLUMN IF EXISTS server_rate_limits;

ALTER TABLE IF EXISTS tool_settings
    DROP COLUMN IF EXISTS tool_rate_limits,
    DROP COLUMN IF EXISTS server_rate_limits;

RESET ROLE;
