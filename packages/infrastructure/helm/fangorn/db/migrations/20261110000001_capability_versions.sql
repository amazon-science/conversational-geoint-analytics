-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- Each registration of a capability becomes a version: a copy of what was
-- registered, kept after a retrain replaces it. The capabilities row keeps its
-- columns as a copy of the active version, so its readers are unchanged, and
-- names that version in active_version_id.
--
-- A version's content never changes; only its state moves, from candidate to
-- active or failed, and from active to retired. The trigger refuses any other
-- update and stamps the time of each move. Versions go when their capability
-- is deleted.
CREATE TABLE IF NOT EXISTS capability_versions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    capability_id UUID NOT NULL REFERENCES capabilities(id) ON DELETE CASCADE,
    version INT NOT NULL,
    state VARCHAR(16) NOT NULL,
    endpoint_name VARCHAR(255) NOT NULL,
    model_name VARCHAR(255) NOT NULL,
    model_ref TEXT,
    description TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    input_schema JSONB NOT NULL DEFAULT '{}',
    output_schema JSONB NOT NULL DEFAULT '{}',
    dataset_ids TEXT[] NOT NULL DEFAULT '{}',
    kind VARCHAR(32) NOT NULL DEFAULT 'tabular',
    sample_input JSONB,
    eval_metrics JSONB,
    smoke_test JSONB,
    backfilled BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    activated_at TIMESTAMPTZ,
    retired_at TIMESTAMPTZ,
    UNIQUE (capability_id, version),
    -- Lets the capability's pointer require a version of that capability.
    UNIQUE (capability_id, id),
    CONSTRAINT chk_capability_version_number CHECK (version >= 1),
    CONSTRAINT chk_capability_version_state CHECK (
        state IN ('candidate', 'active', 'failed', 'retired')
    ),
    CONSTRAINT chk_capability_version_kind CHECK (
        kind IN ('tabular', 'tensor', 'text', 'bytes', 'compute')
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_capability_versions_one_active
    ON capability_versions(capability_id) WHERE state = 'active';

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

DROP TRIGGER IF EXISTS capability_versions_guard ON capability_versions;
CREATE TRIGGER capability_versions_guard
    BEFORE INSERT OR UPDATE ON capability_versions
    FOR EACH ROW EXECUTE FUNCTION capability_versions_guard();

ALTER TABLE capabilities ADD COLUMN IF NOT EXISTS active_version_id UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_capabilities_active_version'
          AND conrelid = 'capabilities.capabilities'::regclass
    ) THEN
        ALTER TABLE capabilities ADD CONSTRAINT fk_capabilities_active_version
            FOREIGN KEY (id, active_version_id)
            REFERENCES capability_versions (capability_id, id);
    END IF;
END $$;

-- Every existing capability becomes its own v1, active since it was last
-- registered. Nothing recorded how it was smoke-tested or who measured its
-- metrics, so it is marked backfilled.
INSERT INTO capability_versions (
    capability_id, version, state, endpoint_name, model_name, model_ref,
    description, instructions, input_schema, output_schema, dataset_ids,
    kind, sample_input, eval_metrics, backfilled, created_at
)
SELECT
    c.id, 1, 'active', c.endpoint_name, c.model_name, c.model_ref,
    c.description, c.instructions, c.input_schema, c.output_schema,
    c.dataset_ids, c.kind, c.sample_input, c.eval_metrics, TRUE, c.updated_at
FROM capabilities c
WHERE NOT EXISTS (
    SELECT 1 FROM capability_versions v WHERE v.capability_id = c.id
);

-- Point each row at its v1 without moving its updated_at, which says when it
-- was last registered. A table created before the baseline may lack the stamp
-- trigger.
DO $$
DECLARE
    has_stamp BOOLEAN := EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgrelid = 'capabilities.capabilities'::regclass
          AND tgname = 'capabilities_updated_at'
    );
BEGIN
    IF has_stamp THEN
        ALTER TABLE capabilities DISABLE TRIGGER capabilities_updated_at;
    END IF;
    UPDATE capabilities c SET active_version_id = v.id
    FROM capability_versions v
    WHERE v.capability_id = c.id
      AND v.state = 'active'
      AND c.active_version_id IS NULL;
    IF has_stamp THEN
        ALTER TABLE capabilities ENABLE TRIGGER capabilities_updated_at;
    END IF;
END $$;

-- ROLLOUT WINDOW: db-init applies this before the roots-capabilities pods are
-- replaced, so the old image keeps writing for a while. Its re-registrations
-- change a row without writing a version, its first registrations leave
-- active_version_id NULL, and its deletes cascade to the versions. The new
-- code compares a row with its active version, so either kind of row gets a
-- version on its next registration.

RESET ROLE;

-- migrate:down
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- Each row keeps its active version's content; the history goes. Dropping the
-- column drops its foreign key.
ALTER TABLE capabilities DROP COLUMN IF EXISTS active_version_id;
DROP TABLE IF EXISTS capability_versions;
DROP FUNCTION IF EXISTS capability_versions_guard();

RESET ROLE;
