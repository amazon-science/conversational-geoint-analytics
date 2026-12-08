-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Bind deferred-execution grants to the exact durable resource they authorize.
-- Resource-less grants created before the flat-script cutover cannot be proven
-- to authorize a particular script, so revoke them instead of carrying broad
-- authority into the new scheduler.

ALTER TABLE delegation_grants
    ADD COLUMN IF NOT EXISTS resource_type VARCHAR(100),
    ADD COLUMN IF NOT EXISTS resource_id VARCHAR(255);

UPDATE delegation_grants
SET revoked_at = NOW()
WHERE revoked_at IS NULL
  AND resource_type IS NULL
  AND resource_id IS NULL;

DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conrelid = 'delegation_grants'::regclass
          AND conname = 'delegation_grants_resource_binding_complete'
    ) THEN
        ALTER TABLE delegation_grants
            ADD CONSTRAINT delegation_grants_resource_binding_complete
            CHECK ((resource_type IS NULL) = (resource_id IS NULL));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_delegation_grants_resource
    ON delegation_grants(workspace_id, resource_type, resource_id)
    WHERE revoked_at IS NULL AND resource_id IS NOT NULL;

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

-- The baseline predates these columns, so this migration owns the index,
-- constraint, and columns on both fresh and existing databases. IF EXISTS keeps
-- a manually repeated rollback harmless.
DROP INDEX IF EXISTS idx_delegation_grants_resource;

ALTER TABLE delegation_grants
    DROP CONSTRAINT IF EXISTS delegation_grants_resource_binding_complete,
    DROP COLUMN IF EXISTS resource_id,
    DROP COLUMN IF EXISTS resource_type;

-- Revocation is intentionally not reversed: restoring broad authorization
-- during a rollback would be less safe than requiring explicit re-delegation.
RESET ROLE;
