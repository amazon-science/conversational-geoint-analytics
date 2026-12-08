-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Role-level grants for resource_type='script'.
--
-- The flat-script cutover authorizes scripts as their own resource type — they
-- live in xylem.scripts and are no longer catalogue entries, so reusing
-- 'dataset' would conflate two different things. But the seeded role grants only
-- covered 'tool' and 'dataset', so the role-level check found nothing for
-- 'script' and every write failed closed with
-- "No write grant for script <id>" — a 403 on the happy path for a workspace
-- member. This migration is authoritative for fresh and existing databases.
--
-- Idempotent via ON CONFLICT DO NOTHING (unique partial index on active rows).
INSERT INTO resource_permissions
    (id, workspace_id, subject_id, subject_type, action, resource_type, resource_id, granted_by)
VALUES
    -- Owners: full script access
    ('seed-role-owner-write-script', NULL, 'owner', 'role', 'write', 'script', '*', 'system'),
    ('seed-role-owner-read-script', NULL, 'owner', 'role', 'read', 'script', '*', 'system'),
    ('seed-role-owner-execute-script', NULL, 'owner', 'role', 'execute', 'script', '*', 'system'),
    -- Members: full script access
    ('seed-role-member-write-script', NULL, 'member', 'role', 'write', 'script', '*', 'system'),
    ('seed-role-member-read-script', NULL, 'member', 'role', 'read', 'script', '*', 'system'),
    ('seed-role-member-execute-script', NULL, 'member', 'role', 'execute', 'script', '*', 'system'),
    -- Viewers: read-only
    ('seed-role-viewer-read-script', NULL, 'viewer', 'role', 'read', 'script', '*', 'system')
ON CONFLICT DO NOTHING;

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

-- Remove only the rows this migration added, by their deterministic ids.
DELETE FROM resource_permissions
WHERE id IN (
    'seed-role-owner-write-script',
    'seed-role-owner-read-script',
    'seed-role-owner-execute-script',
    'seed-role-member-write-script',
    'seed-role-member-read-script',
    'seed-role-member-execute-script',
    'seed-role-viewer-read-script'
);

RESET ROLE;
