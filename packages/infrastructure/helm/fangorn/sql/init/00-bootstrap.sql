-- =============================================================================
-- Fangorn Database Bootstrap
-- =============================================================================
-- This script runs as superuser to set up schemas, users, and grants.
-- Service-specific tables are in separate schema files.
--
-- Variables are substituted by psql -v flag:
--   iam_auth (optional, default false) — authentication mode for the login roles
--   warden_password, xylem_password, entmoot_password, capabilities_password
--     — required in password mode only
--
-- With iam_auth=true (AWS environments behind the RDS Proxy) the login roles
-- have no password at all: each is created without one, any password a previous
-- password-mode deploy left is removed, and the role is granted `rds_iam` so
-- Aurora authenticates it from an IAM token. `rds_iam` exists only on RDS/
-- Aurora, which is why the branch is off by default.
--
-- IDEMPOTENT: Safe to run multiple times. Creates users if missing,
-- updates passwords if users exist. Does NOT drop users to avoid
-- breaking active connections during upgrades.
-- =============================================================================

-- Password mode unless the caller says otherwise. `\if` needs a value, so an
-- unset variable has to become one before it is read.
\if :{?iam_auth}
\else
\set iam_auth false
\endif

-- =============================================================================
-- Shared utilities in public schema
-- =============================================================================
CREATE OR REPLACE FUNCTION update_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- =============================================================================
-- Helper function to create or update service users idempotently
-- =============================================================================
CREATE OR REPLACE FUNCTION create_or_update_user(
    p_username TEXT,
    p_password TEXT
) RETURNS VOID AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = p_username) THEN
        EXECUTE format('CREATE USER %I WITH PASSWORD %L', p_username, p_password);
        RAISE NOTICE 'Created user: %', p_username;
    ELSE
        EXECUTE format('ALTER USER %I WITH PASSWORD %L', p_username, p_password);
        RAISE NOTICE 'Updated password for user: %', p_username;
    END IF;
END;
$$ LANGUAGE plpgsql;

-- =============================================================================
-- Helper function for the IAM-auth mode: a login role with no password that
-- Aurora authenticates from an IAM token. Removing the password on an existing
-- role matters — a role converted from password mode would otherwise keep a
-- usable password, and `rds_iam` membership is what makes Postgres reject it.
-- =============================================================================
CREATE OR REPLACE FUNCTION create_iam_user(
    p_username TEXT,
    p_schema TEXT
) RETURNS VOID AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = p_username) THEN
        EXECUTE format('CREATE USER %I', p_username);
        RAISE NOTICE 'Created passwordless user: %', p_username;
    END IF;
    EXECUTE format('ALTER ROLE %I PASSWORD NULL', p_username);
    EXECUTE format('GRANT rds_iam TO %I', p_username);
    -- These users connect through RDS Proxy, which rejects the libpq `options`
    -- startup parameter, so a DSN cannot carry `-csearch_path`. The role
    -- default puts every session in the service's schema instead.
    EXECUTE format('ALTER ROLE %I SET search_path = %I', p_username, p_schema);
    RAISE NOTICE 'User % authenticates with IAM tokens', p_username;
END;
$$ LANGUAGE plpgsql;

-- =============================================================================
-- Warden schema and user
-- =============================================================================
CREATE SCHEMA IF NOT EXISTS warden;

\if :iam_auth
SELECT create_iam_user('warden_user', 'warden');
\else
SELECT create_or_update_user('warden_user', :'warden_password');
\endif

GRANT USAGE, CREATE ON SCHEMA warden TO warden_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA warden TO warden_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA warden TO warden_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA warden GRANT ALL ON TABLES TO warden_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA warden GRANT ALL ON SEQUENCES TO warden_user;
GRANT EXECUTE ON FUNCTION public.update_updated_at() TO warden_user;


-- =============================================================================
-- Xylem schema and user
-- =============================================================================
CREATE SCHEMA IF NOT EXISTS xylem;

\if :iam_auth
SELECT create_iam_user('xylem_user', 'xylem');
\else
SELECT create_or_update_user('xylem_user', :'xylem_password');
\endif

GRANT USAGE, CREATE ON SCHEMA xylem TO xylem_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA xylem TO xylem_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA xylem TO xylem_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA xylem GRANT ALL ON TABLES TO xylem_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA xylem GRANT ALL ON SEQUENCES TO xylem_user;
GRANT EXECUTE ON FUNCTION public.update_updated_at() TO xylem_user;

-- =============================================================================
-- Entmoot schema and user
-- =============================================================================
CREATE SCHEMA IF NOT EXISTS entmoot;

\if :iam_auth
SELECT create_iam_user('entmoot_user', 'entmoot');
\else
SELECT create_or_update_user('entmoot_user', :'entmoot_password');
\endif

GRANT USAGE, CREATE ON SCHEMA entmoot TO entmoot_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA entmoot TO entmoot_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA entmoot TO entmoot_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA entmoot GRANT ALL ON TABLES TO entmoot_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA entmoot GRANT ALL ON SEQUENCES TO entmoot_user;
GRANT EXECUTE ON FUNCTION public.update_updated_at() TO entmoot_user;


-- =============================================================================
-- Capabilities schema and user (roots-mlops-capabilities)
-- =============================================================================
CREATE SCHEMA IF NOT EXISTS capabilities;

\if :iam_auth
SELECT create_iam_user('capabilities_user', 'capabilities');
\else
SELECT create_or_update_user('capabilities_user', :'capabilities_password');
\endif

GRANT USAGE, CREATE ON SCHEMA capabilities TO capabilities_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA capabilities TO capabilities_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA capabilities TO capabilities_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA capabilities
    GRANT ALL ON TABLES TO capabilities_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA capabilities
    GRANT ALL ON SEQUENCES TO capabilities_user;
GRANT EXECUTE ON FUNCTION public.update_updated_at() TO capabilities_user;

-- =============================================================================
-- Migration reports: counts a migration owes the operator
-- =============================================================================
-- A migration that deletes, nulls or rewrites existing rows reports how many
-- through public.report_migration(version, message). dbmate prints no server
-- messages, and NOTICE sits below the server's default log_min_messages, so a
-- RAISE NOTICE count reaches neither the db-init log nor the database log. The
-- function stores the message here and raises it as a WARNING (which does reach
-- the server log); db-init prints this run's rows after `dbmate up`. A
-- migration that fails rolls back its report rows with its changes, which is
-- correct: nothing it counted happened.
--
-- SECURITY DEFINER so the service roles a migration SETs ROLE to can append a
-- report without being able to rewrite or delete earlier ones.
CREATE TABLE IF NOT EXISTS public.migration_reports (
    id          BIGSERIAL PRIMARY KEY,
    version     VARCHAR(14) NOT NULL,
    message     TEXT NOT NULL,
    reported_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE OR REPLACE FUNCTION public.report_migration(p_version TEXT, p_message TEXT)
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
BEGIN
    INSERT INTO public.migration_reports (version, message)
    VALUES (p_version, p_message);
    RAISE WARNING '%', p_message;
END;
$$;

REVOKE ALL ON FUNCTION public.report_migration(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.report_migration(TEXT, TEXT)
    TO warden_user, xylem_user, entmoot_user, capabilities_user;

-- =============================================================================
-- Transfer ownership of existing objects to their service users.
-- Needed for clusters where tables were created by the superuser before
-- SET ROLE was introduced in dbmate migrations.
-- =============================================================================
DO $$
DECLARE
    r RECORD;
    schemas TEXT[] := ARRAY['warden', 'xylem', 'entmoot', 'capabilities'];
    owners TEXT[] := ARRAY['warden_user', 'xylem_user', 'entmoot_user', 'capabilities_user'];
    i INT;
BEGIN
    FOR i IN 1..array_length(schemas, 1) LOOP
        FOR r IN
            SELECT tablename FROM pg_tables
            WHERE schemaname = schemas[i] AND tableowner != owners[i]
        LOOP
            EXECUTE format('ALTER TABLE %I.%I OWNER TO %I', schemas[i], r.tablename, owners[i]);
        END LOOP;
        FOR r IN
            SELECT sequencename FROM pg_sequences
            WHERE schemaname = schemas[i] AND sequenceowner != owners[i]
        LOOP
            EXECUTE format('ALTER SEQUENCE %I.%I OWNER TO %I', schemas[i], r.sequencename, owners[i]);
        END LOOP;
    END LOOP;
END $$;

-- =============================================================================
-- Cleanup helper function (not needed at runtime)
-- =============================================================================
DROP FUNCTION IF EXISTS create_or_update_user(TEXT, TEXT);
DROP FUNCTION IF EXISTS create_iam_user(TEXT, TEXT);
