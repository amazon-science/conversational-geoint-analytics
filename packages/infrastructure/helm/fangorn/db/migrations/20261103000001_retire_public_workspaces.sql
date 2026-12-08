-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Public workspaces are retired: a workspace's data is readable only by
-- its members, and sharing is done by copying. Every public row becomes a team
-- workspace. It keeps its members and their roles and loses only the implicit
-- viewer access non-members had. Archived rows stay archived; archived_at is
-- not touched.
UPDATE workspaces
SET workspace_type = 'team'
WHERE workspace_type = 'public';

-- Then tighten the CHECK. The baseline declared it inline on the column, so
-- PostgreSQL named it workspaces_workspace_type_check; the replacement keeps
-- that name so the down migration (and any later one) finds it the same way.
--
-- ROLLOUT WINDOW: db-init runs as a pre-upgrade hook, so this commits before
-- Helm replaces the Warden Deployment. Until it does, the previous image can
-- still try to create a public workspace (platform admins only) and gets a
-- CHECK violation. Accepted: every environment has publicWorkspaces: [].
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_workspace_type_check;
ALTER TABLE workspaces
    ADD CONSTRAINT workspaces_workspace_type_check
    CHECK (workspace_type IN ('personal', 'team'));

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

-- Widen the CHECK back to the baseline set. Converted rows are NOT turned back
-- into public workspaces: doing that would open their data to every signed-in
-- user again, which is the access this migration exists to remove.
ALTER TABLE workspaces DROP CONSTRAINT IF EXISTS workspaces_workspace_type_check;
ALTER TABLE workspaces
    ADD CONSTRAINT workspaces_workspace_type_check
    CHECK (workspace_type IN ('personal', 'team', 'public'));

RESET ROLE;
