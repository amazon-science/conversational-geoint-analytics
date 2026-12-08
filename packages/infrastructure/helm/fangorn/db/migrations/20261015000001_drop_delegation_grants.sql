-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- ROLLOUT WINDOW: db-init is a `pre-install,pre-upgrade` hook at weight -5, so
-- this DROP commits BEFORE Helm replaces any Deployment. For the rest of the
-- rollout the previous image's grant paths meet `relation "delegation_grants"
-- does not exist` — /grants*, /executions/delegated, the old scheduler's
-- per-tick grant validation (fail-closed, so due scripts are skipped) and the
-- still-running reaper CronJob. Accepted: the blast radius is one rollout of a
-- feature being deleted, and a run landing in the window fails and retries on
-- the next tick. Roll Warden first to shorten it.
--
-- FORWARD-ONLY: rolling back past this migration is unsafe. Nothing here reads
-- delegation_grants, but a `helm rollback` restores old images that DO — without
-- the table — so they fail closed silently. Roll forward (re-deploy), never back.
-- Note `helm rollback` does not run `dbmate down`, so the DOWN below never
-- executes on one: a rolled-back image gets NO table, not the empty table the
-- DOWN would create.
-- Authority is now derived live from the owner's membership; no grant is stored,
-- so the table is read/write-free and safe to drop. CASCADE resolves only
-- warden.delegation_grants (no migrated-schema FK references it).
DROP TABLE IF EXISTS delegation_grants CASCADE;

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

-- Restore the pre-drop table SHAPE only (baseline + 20260804000001 binding).
-- Rows are not restored: reviving stale authority is less safe than requiring
-- re-delegation, and nothing issues grants now anyway.
CREATE TABLE IF NOT EXISTS delegation_grants (
    id VARCHAR(255) PRIMARY KEY,
    delegator_id VARCHAR(255) NOT NULL,
    delegate_id VARCHAR(255) NOT NULL,
    delegate_type VARCHAR(50) NOT NULL CHECK (delegate_type IN ('agent', 'service')),
    workspace_id VARCHAR(255) NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    scopes TEXT[] DEFAULT '{}',
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    revoked_at TIMESTAMP WITH TIME ZONE,
    max_executions INTEGER,
    execution_count INTEGER DEFAULT 0,
    resource_type VARCHAR(100),
    resource_id VARCHAR(255),
    CONSTRAINT delegation_grants_resource_binding_complete
        CHECK ((resource_type IS NULL) = (resource_id IS NULL))
);

CREATE INDEX IF NOT EXISTS idx_delegation_grants_delegator ON delegation_grants(delegator_id);
CREATE INDEX IF NOT EXISTS idx_delegation_grants_delegate ON delegation_grants(delegate_id);
CREATE INDEX IF NOT EXISTS idx_delegation_grants_workspace ON delegation_grants(workspace_id);
CREATE INDEX IF NOT EXISTS idx_delegation_grants_active ON delegation_grants(expires_at) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_delegation_grants_resource
    ON delegation_grants(workspace_id, resource_type, resource_id)
    WHERE revoked_at IS NULL AND resource_id IS NOT NULL;

RESET ROLE;
