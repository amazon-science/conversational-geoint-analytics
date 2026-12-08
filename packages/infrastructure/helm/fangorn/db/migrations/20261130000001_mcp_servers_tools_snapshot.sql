-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Orders concurrent re-introspections of one server across Xylem processes.
-- A refresh draws a claim from the sequence before it reads the server and
-- commits only if no later claim has committed, so a stale read can't replace a
-- newer projection. One sequence for every server keeps claims increasing even
-- if a server is unregistered and registered again.
CREATE SEQUENCE IF NOT EXISTS mcp_tools_snapshot_seq;

ALTER TABLE mcp_servers
    ADD COLUMN IF NOT EXISTS tools_snapshot_committed BIGINT NOT NULL DEFAULT 0;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

ALTER TABLE mcp_servers
    DROP COLUMN IF EXISTS tools_snapshot_committed;

DROP SEQUENCE IF EXISTS mcp_tools_snapshot_seq;

RESET ROLE;
