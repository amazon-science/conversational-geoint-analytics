-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- What a version was built from and runs on (artifacts, training run, serving
-- images, release), written once when it is registered; and who published it,
-- written once as a candidate becomes active.
ALTER TABLE capability_versions
    ADD COLUMN IF NOT EXISTS provenance JSONB,
    ADD COLUMN IF NOT EXISTS published_by TEXT;

CREATE OR REPLACE FUNCTION capability_versions_guard()
RETURNS TRIGGER AS $trig$
DECLARE
    moving CONSTANT TEXT[] := ARRAY[
        'state', 'activated_at', 'retired_at', 'evaluation', 'evaluated_at',
        'published_by'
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

    IF NEW.published_by IS DISTINCT FROM OLD.published_by
       AND (OLD.published_by IS NOT NULL
            OR (OLD.state, NEW.state) <> ('candidate', 'active')) THEN
        RAISE EXCEPTION 'who published a version is written once, as it is published'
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

ALTER TABLE capability_versions
    DROP COLUMN IF EXISTS published_by,
    DROP COLUMN IF EXISTS provenance;

RESET ROLE;
