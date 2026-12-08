-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

ALTER TABLE mcp_servers
    ADD COLUMN IF NOT EXISTS auth_strategy TEXT NOT NULL DEFAULT 'service'
        CHECK (auth_strategy IN ('on_behalf_of_forwarded', 'service', 'mtls_on_behalf_of_forwarded', 'mtls_service')),
    ADD COLUMN IF NOT EXISTS user_identity_header TEXT NOT NULL DEFAULT 'X-Fangorn-User-Identity';

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

ALTER TABLE mcp_servers
    DROP COLUMN IF EXISTS user_identity_header,
    DROP COLUMN IF EXISTS auth_strategy;

RESET ROLE;
