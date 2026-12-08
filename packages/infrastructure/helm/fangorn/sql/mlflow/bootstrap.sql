-- =============================================================================
-- MLflow Database Bootstrap
-- =============================================================================
-- Creates the mlflow schema and user. MLflow manages its own tables
-- via Alembic migrations on first startup — no table DDL needed here.
--
-- Variables substituted by psql -v flag:
--   iam_auth (optional, default false) — authentication mode for mlflow_user
--   mlflow_password — required in password mode only
--
-- With iam_auth=true, mlflow_user has no password: MLflow reaches the RDS Proxy
-- through the `rds_iam` SQLAlchemy plugin, which mints a token per connection.
-- =============================================================================

\if :{?iam_auth}
\else
\set iam_auth false
\endif

-- Re-create helpers (dropped by 00-bootstrap.sql)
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

CREATE SCHEMA IF NOT EXISTS mlflow;

\if :iam_auth
SELECT create_iam_user('mlflow_user', 'mlflow');
\else
SELECT create_or_update_user('mlflow_user', :'mlflow_password');
\endif

-- MLflow gets full access to its own schema only.
-- With search_path=mlflow, Alembic's alembic_version table also
-- lands in the mlflow schema — no public schema access needed.
GRANT USAGE, CREATE ON SCHEMA mlflow TO mlflow_user;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA mlflow TO mlflow_user;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA mlflow TO mlflow_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA mlflow GRANT ALL ON TABLES TO mlflow_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA mlflow GRANT ALL ON SEQUENCES TO mlflow_user;

DROP FUNCTION IF EXISTS create_or_update_user(TEXT, TEXT);
DROP FUNCTION IF EXISTS create_iam_user(TEXT, TEXT);
