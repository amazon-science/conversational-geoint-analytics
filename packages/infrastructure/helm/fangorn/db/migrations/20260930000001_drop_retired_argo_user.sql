-- migrate:up
-- Drop argo_user, the login role of the retired Argo Workflows subsystem.
--
-- Training runs as Kubernetes Jobs now, and nothing connects as argo_user, but
-- roles are cluster-wide, so the one earlier deploys created with a password
-- outlived the code. Under IAM database auth it was the last role that could
-- still log in with a password (found by verify-db-passwordless.sh on review3).
--
-- Same recipe as 20260805000002 (alerts_user): fangorn_admin is not a true
-- superuser on Aurora, so it must hold the role's privileges before it can
-- reassign and drop what the role owns. A from-scratch database never had the
-- role, and the guard skips the whole block.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'argo_user') THEN
        EXECUTE 'GRANT argo_user TO CURRENT_USER';
        EXECUTE 'REASSIGN OWNED BY argo_user TO CURRENT_USER';
        EXECUTE 'DROP OWNED BY argo_user';
        EXECUTE 'DROP ROLE argo_user';
    END IF;
END
$$;

-- migrate:down
-- Nothing to restore: no code uses argo_user, and recreating a password-capable
-- login role would undo the reason for dropping it. A rollback past this
-- migration leaves the role absent, which is the state every environment
-- created after the Argo removal already has.
SELECT 1;
