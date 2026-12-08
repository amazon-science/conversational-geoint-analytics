-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- The active version a candidate was compared against when it was registered.
-- Publishing the candidate replaces exactly that version, so a version that
-- became active in between is never replaced unseen. NULL when the capability
-- had no active version, and on candidates recorded before this column was.
-- Like the rest of a version it is written once.
ALTER TABLE capability_versions
    ADD COLUMN IF NOT EXISTS base_active_version_id UUID;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_capability_versions_base_active_version'
          AND conrelid = 'capabilities.capability_versions'::regclass
    ) THEN
        ALTER TABLE capability_versions
            ADD CONSTRAINT fk_capability_versions_base_active_version
            FOREIGN KEY (capability_id, base_active_version_id)
            REFERENCES capability_versions (capability_id, id);
    END IF;
END $$;

-- A published candidate retires the version it replaces, whose endpoint keeps
-- serving in-flight calls for a drain period. The endpoint reaper asks which
-- endpoints were retired recently.
CREATE INDEX IF NOT EXISTS idx_capability_versions_retired_at
    ON capability_versions(retired_at) WHERE state = 'retired';

RESET ROLE;

-- migrate:down
SET ROLE capabilities_user;
SET search_path TO capabilities;

DROP INDEX IF EXISTS idx_capability_versions_retired_at;
ALTER TABLE capability_versions
    DROP CONSTRAINT IF EXISTS fk_capability_versions_base_active_version;
ALTER TABLE capability_versions
    DROP COLUMN IF EXISTS base_active_version_id;

RESET ROLE;
