-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Two integrity fixes on entmoot's script tables.
--
-- 1. scripts.schedule_context->>'grant_id'
--
-- The key named a Warden delegation grant. Scheduled runs now derive their
-- authority from the owner's live membership at mint time, and 20261015000001
-- dropped warden.delegation_grants, so the key can only ever hold null — and no
-- statement reads it (the scheduler's predicates stand on schedule_enabled and
-- the CAS on updated_at). A real grant_id column, as first proposed, would index
-- a reference to a table that no longer exists, so instead the writer stops
-- emitting the key (ScriptScheduler.schedule) and this strips it from rows
-- written before. DelegatedRequestContext defaults grant_id to None, so rows with
-- and without the key both validate on read. Only objects are touched: `-` raises
-- on a scalar, and a scalar was never a context the scheduler could parse.
DO $$
DECLARE
    stripped BIGINT;
BEGIN
    UPDATE scripts
       SET schedule_context = schedule_context - 'grant_id'
     WHERE jsonb_typeof(schedule_context) = 'object'
       AND schedule_context ? 'grant_id';
    GET DIAGNOSTICS stripped = ROW_COUNT;

    PERFORM public.report_migration('20261026001401', format(
        'scripts: stripped grant_id from %s schedule_context rows', stripped));
END $$;

-- 2. execution_records.script_id -> scripts
--
-- Both tables have lived in this schema since 20260810000001, yet nothing tied a
-- run to its script: deleting a script left its runs pointing at an id that no
-- longer resolves. The FK is composite because scripts is keyed by
-- (workspace_id, id) — an id alone is not unique across workspaces. Deleting a
-- script nulls only script_id (the column-list form of SET NULL, PostgreSQL 15+;
-- Aurora runs 17): workspace_id is NOT NULL and the run itself is an audit
-- record that outlives its script. The writer (PostgresAgentStore.log_execution)
-- records a run unlinked if its script was deleted mid-run.
--
-- Both tables are locked first so no writer on the previous image can insert a
-- dangling id between the cleanup and the constraint. Idempotent: the cleanup
-- matches nothing on a re-run and the constraint is only added when absent. It
-- is added NOT VALID then validated, so a NOT VALID constraint left behind by an
-- interrupted manual run is still validated here.
LOCK TABLE scripts, execution_records IN SHARE ROW EXCLUSIVE MODE;

DO $$
DECLARE
    dangling BIGINT;
BEGIN
    UPDATE execution_records e
       SET script_id = NULL
     WHERE e.script_id IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM scripts s
            WHERE s.workspace_id = e.workspace_id AND s.id = e.script_id
       );
    GET DIAGNOSTICS dangling = ROW_COUNT;

    PERFORM public.report_migration('20261026001401', format(
        'execution_records: nulled %s dangling script_id values', dangling));

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'fk_execution_records_script'
           AND conrelid = 'execution_records'::regclass
    ) THEN
        ALTER TABLE execution_records
            ADD CONSTRAINT fk_execution_records_script
            FOREIGN KEY (workspace_id, script_id)
            REFERENCES scripts (workspace_id, id)
            ON DELETE SET NULL (script_id)
            NOT VALID;
    END IF;
END $$;

ALTER TABLE execution_records VALIDATE CONSTRAINT fk_execution_records_script;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Drops the constraint only. The nulled script_ids named scripts that no longer
-- existed, and the stripped grant_id was always null (grants are retired), so
-- neither has anything to restore; the previous image reads both shapes.
ALTER TABLE execution_records DROP CONSTRAINT IF EXISTS fk_execution_records_script;

RESET ROLE;
