-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Tool grants: who can execute and read tools
INSERT INTO resource_permissions
    (id, workspace_id, subject_id, subject_type, action, resource_type, resource_id, granted_by)
VALUES
    -- Owners: full tool access
    ('seed-role-owner-execute-tool', NULL, 'owner', 'role', 'execute', 'tool', '*', 'system'),
    ('seed-role-owner-read-tool', NULL, 'owner', 'role', 'read', 'tool', '*', 'system'),
    -- Members: full tool access
    ('seed-role-member-execute-tool', NULL, 'member', 'role', 'execute', 'tool', '*', 'system'),
    ('seed-role-member-read-tool', NULL, 'member', 'role', 'read', 'tool', '*', 'system'),
    -- Viewers: read-only tool access
    ('seed-role-viewer-read-tool', NULL, 'viewer', 'role', 'read', 'tool', '*', 'system')
ON CONFLICT DO NOTHING;

-- Dataset grants: who can read and write datasets
INSERT INTO resource_permissions
    (id, workspace_id, subject_id, subject_type, action, resource_type, resource_id, granted_by)
VALUES
    -- Owners: full dataset access
    ('seed-role-owner-write-dataset', NULL, 'owner', 'role', 'write', 'dataset', '*', 'system'),
    ('seed-role-owner-read-dataset', NULL, 'owner', 'role', 'read', 'dataset', '*', 'system'),
    -- Members: full dataset access
    ('seed-role-member-write-dataset', NULL, 'member', 'role', 'write', 'dataset', '*', 'system'),
    ('seed-role-member-read-dataset', NULL, 'member', 'role', 'read', 'dataset', '*', 'system'),
    -- Viewers: read-only dataset access
    ('seed-role-viewer-read-dataset', NULL, 'viewer', 'role', 'read', 'dataset', '*', 'system')
ON CONFLICT DO NOTHING;

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

DELETE FROM resource_permissions WHERE id IN (
    'seed-role-owner-execute-tool',
    'seed-role-owner-read-tool',
    'seed-role-member-execute-tool',
    'seed-role-member-read-tool',
    'seed-role-viewer-read-tool',
    'seed-role-owner-write-dataset',
    'seed-role-owner-read-dataset',
    'seed-role-member-write-dataset',
    'seed-role-member-read-dataset',
    'seed-role-viewer-read-dataset'
);

RESET ROLE;
