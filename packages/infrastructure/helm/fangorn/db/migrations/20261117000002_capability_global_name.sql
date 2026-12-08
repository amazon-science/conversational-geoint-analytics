-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- Capability tools are globally keyed by their canonical name in the MCP
-- gateway, so names cannot be reused in another workspace. RegisterCapability
-- canonicalizes '-' to '_'; match that rule at the database boundary to close
-- the race between workspace registrations.
--
-- Rows that already collide keep serving: the oldest keeps the name, and each
-- newer one (whose tool the gateway already shadowed) is renamed to
-- <canonical name, cut to 38>_<6 hex of its id>, within the 45-character limit.
DO $$
DECLARE
    dup RECORD;
BEGIN
    FOR dup IN
        SELECT id, workspace_id, name,
               left(replace(name, '-', '_'), 38) || '_' || left(md5(id::text), 6)
                   AS new_name
        FROM (
            SELECT id, workspace_id, name, row_number() OVER (
                PARTITION BY replace(name, '-', '_') ORDER BY created_at, id
            ) AS rank
            FROM capabilities
        ) ranked
        WHERE rank > 1
    LOOP
        PERFORM public.report_migration('20261117000002', format(
            'capability %s/%s renamed to %s (name taken)',
            dup.workspace_id, dup.name, dup.new_name));
        UPDATE capabilities SET name = dup.new_name WHERE id = dup.id;
    END LOOP;
END
$$;

CREATE UNIQUE INDEX IF NOT EXISTS uq_capabilities_canonical_name
    ON capabilities (replace(name, '-', '_'));

RESET ROLE;

-- migrate:down
-- Renamed rows keep their new names.
SET ROLE capabilities_user;
SET search_path TO capabilities;

DROP INDEX IF EXISTS uq_capabilities_canonical_name;

RESET ROLE;
