-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Save-by-name lookup: SaveScript resolves an existing script by
-- (workspace_id, name) when the agent saves without an id, and
-- scripts.list(name=...) filters the same way, so a follow-up save updates in
-- place instead of minting a duplicate/orphaned card. Without this index that
-- lookup is a full-table scan (the scripts table only had the PK on
-- (workspace_id, id) and the partial schedule index); this turns it into an
-- indexed probe as the table grows, mirroring capabilities' idx_capabilities_name.
--
-- Deliberately a plain index, NOT UNIQUE (workspace_id, name): existing
-- workspaces already carry duplicate-named scripts (from before name-based
-- resolution), so a unique constraint would fail to create. Name-based reuse is
-- a de-duplication convenience, not an invariant — the id remains the identity.
CREATE INDEX IF NOT EXISTS idx_scripts_workspace_name
    ON scripts (workspace_id, name);

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user, not
-- xylem_user (which lacks the grant → the whole migration transaction rolls
-- back). Matches the convention in 20260730000001.
RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP INDEX IF EXISTS idx_scripts_workspace_name;

RESET ROLE;
