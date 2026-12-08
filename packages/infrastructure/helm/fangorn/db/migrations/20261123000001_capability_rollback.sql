-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

-- A version registered to roll its capability back names the earlier version
-- of the same capability it restores, and why. Both are written once, when the
-- version is inserted: they are not in the version guard's list of columns that
-- may move, so the guard refuses any later change to them.
ALTER TABLE capability_versions
    ADD COLUMN IF NOT EXISTS rolled_back_from UUID,
    ADD COLUMN IF NOT EXISTS rollback_reason TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_capability_versions_rolled_back_from'
          AND conrelid = 'capabilities.capability_versions'::regclass
    ) THEN
        ALTER TABLE capability_versions
            ADD CONSTRAINT fk_capability_versions_rolled_back_from
            FOREIGN KEY (capability_id, rolled_back_from)
            REFERENCES capability_versions (capability_id, id);
    END IF;
    -- A rollback always says why, and never names the version itself.
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'ck_capability_versions_rollback'
          AND conrelid = 'capabilities.capability_versions'::regclass
    ) THEN
        ALTER TABLE capability_versions
            ADD CONSTRAINT ck_capability_versions_rollback CHECK (
                (rolled_back_from IS NULL AND rollback_reason IS NULL)
                OR (
                    rolled_back_from IS NOT NULL
                    AND rolled_back_from <> id
                    AND rollback_reason IS NOT NULL
                    AND btrim(rollback_reason) <> ''
                )
            );
    END IF;
END $$;

RESET ROLE;

-- migrate:down
SET ROLE capabilities_user;
SET search_path TO capabilities;

ALTER TABLE capability_versions
    DROP CONSTRAINT IF EXISTS ck_capability_versions_rollback,
    DROP CONSTRAINT IF EXISTS fk_capability_versions_rolled_back_from;
ALTER TABLE capability_versions
    DROP COLUMN IF EXISTS rollback_reason,
    DROP COLUMN IF EXISTS rolled_back_from;

RESET ROLE;
