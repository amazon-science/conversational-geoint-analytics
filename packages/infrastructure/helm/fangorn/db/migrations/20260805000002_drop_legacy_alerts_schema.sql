-- migrate:up
-- Retire the alerts schema, its three tables, and its role.
--
-- Superseded by xylem.alerts + xylem.alert_acknowledgements (20260805000001).
-- The whole premise of these tables was server-side condition evaluation:
-- alert_rules held
-- a condition DSL, alert_events was its append-only output (with a standing TODO
-- about retention), and subscriptions fanned that output to webhook/queue/in_app
-- channels. The in_app channel published to a Valkey key nothing ever subscribed
-- to, so the fan-out delivered nothing the UI observed.
--
-- Dropping the schema also removes a Postgres role and a Kubernetes DB
-- credential secret from the deployment.
--
-- Data: alert_events was a firing log, not a system of record; alert_rules and
-- subscriptions describe an evaluation model that no longer exists and cannot be
-- mechanically translated into declared state (a threshold on a dataset's row
-- count is a decision the script must now make in code). Nothing is migrated
-- forward, deliberately.
DROP SCHEMA IF EXISTS alerts CASCADE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'alerts_user') THEN
        -- REASSIGN/DROP OWNED require the executor to hold alerts_user's
        -- privileges. On managed Postgres (Aurora) the migration runs as
        -- fangorn_admin, which is NOT a true superuser and so does not have
        -- them implicitly — it must grant itself membership first, or the
        -- REASSIGN fails with "permission denied to reassign objects". This is
        -- invisible on a from-scratch CI database (the role is never created
        -- there, so this whole block is skipped); it only bites an existing
        -- cluster whose Aurora still carries the role from a prior deploy.
        EXECUTE 'GRANT alerts_user TO CURRENT_USER';
        -- Privileges outside the dropped schema (e.g. the update_updated_at
        -- grant) would otherwise block DROP ROLE.
        EXECUTE 'REASSIGN OWNED BY alerts_user TO CURRENT_USER';
        EXECUTE 'DROP OWNED BY alerts_user';
        EXECUTE 'DROP ROLE alerts_user';
    END IF;
END
$$;

-- migrate:down
-- Recreate the schema and role, but NOT the tables. This down runs BEFORE the
-- older alerts down-migrations (dbmate rolls back newest-first), and those need
-- the role to exist: 20260804000002's down opens with SET ROLE alerts_user and
-- would fail hard if the role were gone. The tables are deliberately left out —
-- 20260804000002's down and 20250526000005's down are both guarded / DROP-IF-
-- EXISTS, so they run cleanly against an empty schema. The only cost is that a
-- rollback that STOPS at an intermediate version (rather than continuing down to
-- the baseline) leaves an empty alerts schema; acceptable for a subsystem being
-- retired, and avoided entirely by rolling forward or all the way down.
CREATE SCHEMA IF NOT EXISTS alerts;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'alerts_user') THEN
        EXECUTE 'CREATE ROLE alerts_user LOGIN';
    END IF;
END
$$;

GRANT USAGE, CREATE ON SCHEMA alerts TO alerts_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA alerts GRANT ALL ON TABLES TO alerts_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA alerts GRANT ALL ON SEQUENCES TO alerts_user;
GRANT EXECUTE ON FUNCTION public.update_updated_at() TO alerts_user;
