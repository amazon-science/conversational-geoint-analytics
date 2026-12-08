-- migrate:up
SET ROLE warden_user;
SET search_path TO warden;

-- Warden's pool registered an asyncpg jsonb codec AND the audit store dumped
-- metadata before binding it, so the value was encoded twice: every row holds a
-- jsonb *string scalar* ('"{}"') rather than an object ('{}'). `metadata->>'k'`
-- is NULL on all of them and the reader had to json.loads its own column.
--
-- NOT REPAIRED HERE. Every row is affected, and authorization_audit_log has no
-- retention (one row per /authorize decision and per proxied /ext-authz
-- request), so an UPDATE in this pre-upgrade hook would rewrite the whole table
-- in one transaction: 43 s and +60% on disk for 2M rows, every row re-indexed
-- six times, racing Helm's hook timeout — and repeated in full by the next
-- deploy if it overran. Warden repairs the rows itself after startup, in
-- id-keyed batches of a thousand (PostgresAuditStore.repair_legacy_metadata),
-- and its reader unwraps any row the repair has not reached yet. That also
-- covers rows previous-image pods keep writing through the rollout window and
-- after a `helm rollback`: the next start picks them up.
--
-- What this migration adds is the index that repair walks: a partial index on
-- id over the string-scalar rows only. Building it reads the table once
-- (2.1 s at 2M rows) and rewrites nothing; once the repair has run it is empty,
-- so a start with nothing to repair costs one index probe. New rows are objects
-- and never enter it. The count of rows left for the repair is reported.
--
-- Idempotent: IF NOT EXISTS.
CREATE INDEX IF NOT EXISTS idx_audit_log_string_metadata
    ON authorization_audit_log (id)
    WHERE jsonb_typeof(metadata) = 'string';

DO $$
DECLARE
    double_encoded BIGINT;
BEGIN
    SELECT count(*) INTO double_encoded
      FROM authorization_audit_log
     WHERE jsonb_typeof(metadata) = 'string';

    PERFORM public.report_migration('20261026001201', format(
        'authorization_audit_log: %s string-scalar metadata rows left for '
        'warden''s batched startup repair', double_encoded));
END $$;

RESET ROLE;

-- migrate:down
SET ROLE warden_user;
SET search_path TO warden;

-- Rows the repair already unwrapped stay objects: re-encoding them would put
-- back the corruption, and the previous image reads objects fine.
DROP INDEX IF EXISTS idx_audit_log_string_metadata;

RESET ROLE;
