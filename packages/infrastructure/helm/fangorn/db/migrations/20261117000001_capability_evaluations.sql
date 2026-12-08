-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;
-- A candidate is scored against its holdout before publication. The JSON record
-- holds the endpoint and exact scoring inputs/results; evaluated_at is the
-- database timestamp. Both are written once while the version is a candidate.
ALTER TABLE capability_versions
    ADD COLUMN IF NOT EXISTS evaluation JSONB,
    ADD COLUMN IF NOT EXISTS evaluated_at TIMESTAMPTZ;

CREATE OR REPLACE FUNCTION capability_versions_guard()
RETURNS TRIGGER AS $trig$
DECLARE
    moving CONSTANT TEXT[] := ARRAY[
        'state', 'activated_at', 'retired_at', 'evaluation', 'evaluated_at'
    ];
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state NOT IN ('candidate', 'active') THEN
            RAISE EXCEPTION 'a capability version starts as candidate or active, not %',
                NEW.state USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.evaluation IS NOT NULL OR NEW.evaluated_at IS NOT NULL THEN
            RAISE EXCEPTION 'a capability version is evaluated after registration'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.activated_at := CASE WHEN NEW.state = 'active' THEN NEW.created_at END;
        NEW.retired_at := NULL;
        RETURN NEW;
    END IF;

    IF NEW.evaluation IS DISTINCT FROM OLD.evaluation THEN
        IF OLD.evaluation IS NOT NULL OR NEW.evaluation IS NULL
           OR OLD.state <> 'candidate' OR NEW.state <> 'candidate' THEN
            RAISE EXCEPTION 'only an unevaluated candidate can record an evaluation'
                USING ERRCODE = 'check_violation';
        END IF;
        NEW.evaluated_at := NOW();
    ELSIF NEW.evaluated_at IS DISTINCT FROM OLD.evaluated_at THEN
        RAISE EXCEPTION 'a capability evaluation timestamp is immutable'
            USING ERRCODE = 'check_violation';
    END IF;

    IF to_jsonb(NEW) - moving IS DISTINCT FROM to_jsonb(OLD) - moving THEN
        RAISE EXCEPTION 'version % of capability % cannot change; only its state moves',
            OLD.version, OLD.capability_id USING ERRCODE = 'check_violation';
    END IF;
    IF OLD.state <> NEW.state
       AND (OLD.state, NEW.state) NOT IN (
           ('candidate', 'active'), ('candidate', 'failed'), ('active', 'retired')
       ) THEN
        RAISE EXCEPTION 'a capability version cannot move from % to %',
            OLD.state, NEW.state USING ERRCODE = 'check_violation';
    END IF;
    NEW.activated_at := CASE
        WHEN NEW.state = 'active' THEN NOW() ELSE OLD.activated_at END;
    NEW.retired_at := CASE
        WHEN NEW.state = 'retired' THEN NOW() ELSE OLD.retired_at END;
    RETURN NEW;
END;
$trig$ LANGUAGE plpgsql;
RESET ROLE;

-- migrate:down
SET ROLE capabilities_user;
SET search_path TO capabilities;
ALTER TABLE capability_versions
    DROP COLUMN IF EXISTS evaluated_at,
    DROP COLUMN IF EXISTS evaluation;

CREATE OR REPLACE FUNCTION capability_versions_guard()
RETURNS TRIGGER AS $trig$
DECLARE
    moving CONSTANT TEXT[] := ARRAY['state', 'activated_at', 'retired_at'];
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.state NOT IN ('candidate', 'active') THEN
            RAISE EXCEPTION 'a capability version starts as candidate or active, not %',
                NEW.state USING ERRCODE = 'check_violation';
        END IF;
        NEW.activated_at := CASE WHEN NEW.state = 'active' THEN NEW.created_at END;
        NEW.retired_at := NULL;
        RETURN NEW;
    END IF;
    IF to_jsonb(NEW) - moving IS DISTINCT FROM to_jsonb(OLD) - moving THEN
        RAISE EXCEPTION 'version % of capability % cannot change; only its state moves',
            OLD.version, OLD.capability_id USING ERRCODE = 'check_violation';
    END IF;
    IF (OLD.state, NEW.state) NOT IN (
        ('candidate', 'active'), ('candidate', 'failed'), ('active', 'retired')
    ) THEN
        RAISE EXCEPTION 'a capability version cannot move from % to %',
            OLD.state, NEW.state USING ERRCODE = 'check_violation';
    END IF;
    NEW.activated_at := CASE
        WHEN NEW.state = 'active' THEN NOW() ELSE OLD.activated_at END;
    NEW.retired_at := CASE
        WHEN NEW.state = 'retired' THEN NOW() ELSE OLD.retired_at END;
    RETURN NEW;
END;
$trig$ LANGUAGE plpgsql;
RESET ROLE;
