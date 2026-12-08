-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Backfill the `arguments` column on clusters that applied
-- 20250603000001_tool_invocations_and_lineage_rework.sql before that
-- migration's CREATE TABLE included `arguments`. Idempotent on fresh
-- clusters (the column is already present from the rework migration).
ALTER TABLE tool_invocations
    ADD COLUMN IF NOT EXISTS arguments JSONB;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

ALTER TABLE tool_invocations
    DROP COLUMN IF EXISTS arguments;

RESET ROLE;
