-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Constrain mcp_servers.tool_group to the known structural groups.
--
-- tool_group is now typed as heartwood's ServerToolGroup(StrEnum) and is
-- deserialized straight off this column with no tolerance (ServerRegistration
-- in _row_to_server / _row_to_search_result), matching the strict-coercion
-- pattern transport/health_status already use. Unlike those columns, tool_group
-- had a prior free-string history (unconstrained VARCHAR(255) + a str request
-- field), so a legacy row could hold a value the enum rejects — which would
-- raise ValidationError on read and break list_servers/search_tools/
-- enumerate_tools for the whole result set, not just that row.
--
-- This constraint makes the strict read provably safe: the DB can only hold a
-- value the enum accepts. It also converts that latent runtime read-crash into
-- a loud failure at write time and at migration time — if any legacy row holds
-- an out-of-band value, THIS migration fails on an environment with persisted
-- RDS state, surfacing the problem before it can brick reads.
--
-- SOURCE OF TRUTH: heartwood.models.ServerToolGroup. Adding a real server group
-- means updating that enum AND this list (a deliberate, reviewed change — the
-- classifier crosses heartwood → xylem SQL → the helm configmap). NULL is the
-- globally-visible / in-platform-compute case and stays permitted.
--
-- Guarded with the pg_constraint existence check (Postgres has no
-- ``ADD CONSTRAINT IF NOT EXISTS``) so the statement is re-run-safe and
-- symmetric with the DOWN's ``DROP ... IF EXISTS`` — matching the guarded-DDL
-- convention the other migrations use (e.g. 20250526000007). This guards only
-- the *statement*, not the data: if a legacy row violates the CHECK the
-- ``ADD CONSTRAINT`` inside the block still aborts loudly, as intended. It
-- protects against the constraint-exists-but-version-unrecorded state (snapshot
-- restore, out-of-band DDL, or schema_migrations seed-drift) that would
-- otherwise fail the pre-upgrade hook and block every deploy on the cluster.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_tool_group_valid'
          AND conrelid = 'xylem.mcp_servers'::regclass
    ) THEN
        ALTER TABLE mcp_servers
            ADD CONSTRAINT chk_tool_group_valid
            CHECK (tool_group IS NULL OR tool_group IN ('data-layers', 'capabilities'));
    END IF;
END $$;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

ALTER TABLE mcp_servers
    DROP CONSTRAINT IF EXISTS chk_tool_group_valid;

RESET ROLE;
