-- migrate:up
-- Drop ui_user, the login role of the UI's former auth schema.
--
-- The UI stopped keeping its own database when Warden took over identity data
-- (1b9fc7999), but roles are cluster-wide, so the one earlier deploys created
-- with a password outlived the code. Under IAM database auth it can still log
-- in with that password (found by verify-db-passwordless.sh on review6).
--
-- Same recipe as 20260930000001 (argo_user): fangorn_admin is not a true
-- superuser on Aurora, so it must hold the role's privileges before it can
-- reassign and drop what the role owns. Anything ui_user owned is reassigned
-- to the migrating user, not deleted. A database that never had the role skips
-- the whole block.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ui_user') THEN
        EXECUTE 'GRANT ui_user TO CURRENT_USER';
        EXECUTE 'REASSIGN OWNED BY ui_user TO CURRENT_USER';
        EXECUTE 'DROP OWNED BY ui_user';
        EXECUTE 'DROP ROLE ui_user';
    END IF;
END
$$;

-- migrate:down
-- Nothing to restore: no code uses ui_user, and recreating a password-capable
-- login role would undo the reason for dropping it.
SELECT 1;
