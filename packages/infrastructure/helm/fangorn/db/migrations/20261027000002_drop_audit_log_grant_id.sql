-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Drop authorization_audit_log.grant_id, left over from delegation grants.
--
-- Grants are retired (20261015000001 dropped their table) and Warden no longer
-- writes or reads this column. It was kept only so a rolled-back image, which
-- still names grant_id in its audit INSERT, could keep recording decisions.
--
-- BREAKING FOR ROLLBACK: after this runs, a Warden image that still writes
-- grant_id fails every audit INSERT with `column "grant_id" does not exist`.
-- The store swallows and logs audit failures, so authorization keeps working,
-- but those decisions go unrecorded. db-init is a pre-upgrade hook, so the same
-- applies to such pods for the rest of the rollout that applies this migration:
-- deploy it only once every running Warden image has stopped writing the column.
-- `helm rollback` does not run `dbmate down`, so the DOWN below never restores
-- the column for a rolled-back image.
--
-- The column's values go with it (decisions made under a grant lose the grant
-- id); the count is reported. DROP COLUMN is catalog-only — no table rewrite —
-- so the ACCESS EXCLUSIVE lock is brief; the count reads the table once.
DO $$
DECLARE
    with_grant BIGINT;
BEGIN
    SELECT count(*) INTO with_grant
      FROM authorization_audit_log
     WHERE grant_id IS NOT NULL;

    PERFORM public.report_migration('20261027000002', format(
        'authorization_audit_log: dropped grant_id, discarding %s non-null '
        'values', with_grant));
END $$;

ALTER TABLE authorization_audit_log DROP COLUMN IF EXISTS grant_id;

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

-- Restore the column's SHAPE only (nullable, as the baseline defined it). The
-- dropped values are gone; every row comes back with grant_id NULL.
ALTER TABLE authorization_audit_log ADD COLUMN IF NOT EXISTS grant_id VARCHAR(255);

RESET ROLE;
