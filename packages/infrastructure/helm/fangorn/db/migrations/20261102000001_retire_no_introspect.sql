-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- A server's tools are what its endpoint answers, so the no_introspect metadata
-- flag, which froze a row's tools as planted, is retired. Each row that carried
-- it is introspected on its next refresh, like every other. Which rows carried
-- it, and its value, are kept so the down migration restores them exactly.
CREATE TABLE IF NOT EXISTS retired_no_introspect (
    server_id VARCHAR(64) PRIMARY KEY,
    flag JSONB NOT NULL
);

INSERT INTO retired_no_introspect (server_id, flag)
SELECT id, metadata -> 'no_introspect'
FROM mcp_servers
WHERE metadata ? 'no_introspect'
ON CONFLICT (server_id) DO NOTHING;

UPDATE mcp_servers
SET metadata = metadata - 'no_introspect'
WHERE metadata ? 'no_introspect';

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DO $$
BEGIN
    IF to_regclass('xylem.retired_no_introspect') IS NOT NULL THEN
        UPDATE xylem.mcp_servers AS s
        SET metadata = COALESCE(s.metadata, '{}'::jsonb)
            || jsonb_build_object('no_introspect', r.flag)
        FROM xylem.retired_no_introspect AS r
        WHERE r.server_id = s.id;
    END IF;
END $$;

DROP TABLE IF EXISTS retired_no_introspect;

RESET ROLE;
