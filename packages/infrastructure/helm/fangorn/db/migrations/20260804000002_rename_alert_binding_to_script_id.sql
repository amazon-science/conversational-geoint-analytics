-- migrate:up
SET ROLE alerts_user;
SET search_path TO alerts;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_rules'
          AND column_name = 'dataset_id'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_rules'
          AND column_name = 'script_id'
    ) THEN
        ALTER TABLE alert_rules RENAME COLUMN dataset_id TO script_id;
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_events'
          AND column_name = 'dataset_id'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_events'
          AND column_name = 'script_id'
    ) THEN
        ALTER TABLE alert_events RENAME COLUMN dataset_id TO script_id;
    END IF;
END $$;

DROP INDEX IF EXISTS idx_alert_rules_dataset;
CREATE INDEX IF NOT EXISTS idx_alert_rules_script ON alert_rules(script_id);

RESET ROLE;

-- migrate:down
SET ROLE alerts_user;
SET search_path TO alerts;

DROP INDEX IF EXISTS idx_alert_rules_script;

-- Guarded to mirror the UP so a partially applied migration or repeated manual
-- rollback cannot fail on a column name that is already in the requested state.
DO $$ BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_events'
          AND column_name = 'script_id'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_events'
          AND column_name = 'dataset_id'
    ) THEN
        ALTER TABLE alert_events RENAME COLUMN script_id TO dataset_id;
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_rules'
          AND column_name = 'script_id'
    ) AND NOT EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_rules'
          AND column_name = 'dataset_id'
    ) THEN
        ALTER TABLE alert_rules RENAME COLUMN script_id TO dataset_id;
    END IF;
END $$;

DO $$ BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'alerts'
          AND table_name = 'alert_rules'
          AND column_name = 'dataset_id'
    ) THEN
        CREATE INDEX IF NOT EXISTS idx_alert_rules_dataset ON alert_rules(dataset_id);
    END IF;
END $$;

RESET ROLE;
