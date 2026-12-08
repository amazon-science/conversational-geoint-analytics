-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

ALTER TABLE execution_records
    ADD COLUMN IF NOT EXISTS resolved_model_ref JSONB,
    ADD COLUMN IF NOT EXISTS attempted_model_refs JSONB NOT NULL DEFAULT '[]'::jsonb;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

ALTER TABLE execution_records
    DROP COLUMN IF EXISTS attempted_model_refs,
    DROP COLUMN IF EXISTS resolved_model_ref;

RESET ROLE;
