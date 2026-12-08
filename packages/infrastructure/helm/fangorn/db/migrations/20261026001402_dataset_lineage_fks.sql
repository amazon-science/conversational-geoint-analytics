-- migrate:up
-- Referential integrity for the lineage graph.
--
-- dataset_lineage and dataset_reads point at datasets and invocations by bare
-- id, so deleting a dataset (catalogue.delete, the tool-result GC sweep, CI's
-- raw DELETE) left its edges and reads behind — rot the 20260810000002 backfill
-- already had to WHERE EXISTS around. After this, deleting a dataset_metadata
-- row cascades to every edge and read that names it.
--
-- WHICH WORKSPACE A DATASET LIVES IN. An edge's workspace_id is the workspace of
-- the call that made it, and a call may consume a dataset from a readable
-- (shared) workspace: "a report may draw on shared data". So (workspace_id,
-- dataset_id) does not identify the dataset, and an FK on it would purge every
-- legitimate cross-workspace input edge and read. Each row therefore gains
-- dataset_workspace_id — the workspace the dataset itself lives in — and the FK
-- runs on (dataset_workspace_id, dataset_id). The writer
-- (PostgresLineageStore.record_invocation) resolves it from the catalogue among
-- the writing workspace and the caller's readable workspaces, in that order, and
-- skips an id none of them holds.
--
-- BACKFILL. The readable set is per request (Warden: the caller's memberships
-- plus every public workspace) and is not stored, and dataset ids are not
-- globally unique (POST /documents and /object take a caller-chosen id). So a
-- row whose writing workspace does not hold its dataset is attributed only to a
-- holder the writer could have read: a public workspace, or one that shares a
-- member with the writing workspace (warden.user_workspace_memberships, read
-- once as warden_user into a transaction-local table). Several such holders:
-- the lowest-sorting one, counted. A dataset held only by unrelated workspaces
-- is a same-named copy, not the row's dataset, which is gone: the row is purged
-- and counted separately, so it is never attached to, and later cascade-deleted
-- with, another workspace's data.
--
-- RETENTION: tool_invocations is kept as the execution audit record. It has no
-- dataset FK and is not cascaded: a call happened whether or not what it
-- produced still exists, and failed or empty calls never had a dataset at all.
-- Edges and reads hang off an invocation, so they cascade from it too.
--
-- Every count goes to public.report_migration (00-bootstrap.sql), which db-init
-- prints after `dbmate up`. The four tables are locked up front so a writer on
-- the previous image cannot slip a dangling row in between the purge and the
-- constraints. Idempotent: the column, indexes and constraints are only added
-- when absent (the trigger is replaced), and a re-run's backfill and purges
-- match nothing. Constraints are added NOT VALID then validated, so one left
-- NOT VALID by an interrupted manual run is still validated here.
--
-- PREVIOUS-IMAGE WRITES: db-init runs pre-upgrade, so pods on the previous image
-- keep writing edges and reads without dataset_workspace_id until Helm replaces
-- them — and for as long as they run after a `helm rollback`
-- (helm-deploy-fangorn.sh rolls back a failed upgrade but never rolls the
-- schema down). That image writes the tool_invocations audit row, its edges and
-- its reads in one transaction, so a rejected edge would roll back the audit row
-- with it. A BEFORE INSERT trigger therefore fills a NULL dataset_workspace_id
-- with the writing workspace when it holds the dataset, and otherwise drops the
-- row (returns NULL). It cannot see the caller's readable set, so it never
-- guesses another workspace: a cross-workspace input the previous image records
-- loses its edge, rather than being attached to a same-named dataset. NOT NULL
-- is checked after BEFORE triggers, so the column can be NOT NULL and the
-- previous image's audit row still lands. The current writer always names the
-- home workspace, so for it the trigger is a NULL test; it can be dropped once
-- no previous-image pod can run.

-- Who could have read what, from Warden's tables: transaction-local, readable
-- by xylem_user for the backfill below, gone at commit.
SET ROLE warden_user;
SET search_path TO warden;

DROP TABLE IF EXISTS pg_temp.lineage_readable_holders;
CREATE TEMP TABLE lineage_readable_holders ON COMMIT DROP AS
    SELECT a.workspace_id AS writer, b.workspace_id AS holder
      FROM user_workspace_memberships a
      JOIN user_workspace_memberships b
        ON b.user_id = a.user_id AND b.workspace_id <> a.workspace_id
    UNION
    SELECT NULL::varchar, w.id FROM workspaces w WHERE w.workspace_type = 'public';
GRANT SELECT ON pg_temp.lineage_readable_holders TO xylem_user;

RESET ROLE;
SET ROLE xylem_user;
SET search_path TO xylem;

LOCK TABLE dataset_metadata, tool_invocations, dataset_lineage, dataset_reads
    IN SHARE ROW EXCLUSIVE MODE;

ALTER TABLE dataset_lineage ADD COLUMN IF NOT EXISTS dataset_workspace_id VARCHAR(255);
ALTER TABLE dataset_reads ADD COLUMN IF NOT EXISTS dataset_workspace_id VARCHAR(255);

DO $$
DECLARE
    tbl TEXT;
    attributed BIGINT;
    ambiguous BIGINT;
    unrelated BIGINT;
    no_dataset BIGINT;
    no_invocation BIGINT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['dataset_lineage', 'dataset_reads'] LOOP
        -- The writing workspace holds the dataset: the common case.
        EXECUTE format(
            'UPDATE %I r SET dataset_workspace_id = r.workspace_id
              WHERE r.dataset_workspace_id IS NULL
                AND EXISTS (SELECT 1 FROM dataset_metadata m
                             WHERE m.workspace_id = r.workspace_id
                               AND m.dataset_id = r.dataset_id)', tbl);

        -- Otherwise a holder the writer could read (see BACKFILL). Joined set
        -- to set, not a correlated scan of dataset_metadata per unresolved row:
        -- nothing indexes dataset_id alone, and the unresolved rows are mostly
        -- orphans of deleted datasets, the large population.
        EXECUTE format(
            'WITH candidates AS (
                 SELECT r.ctid AS row_id, min(m.workspace_id) AS home,
                        count(*) AS holders
                   FROM %I r
                   JOIN dataset_metadata m ON m.dataset_id = r.dataset_id
                  WHERE r.dataset_workspace_id IS NULL
                    AND EXISTS (SELECT 1 FROM pg_temp.lineage_readable_holders h
                                 WHERE h.holder = m.workspace_id
                                   AND (h.writer IS NULL
                                        OR h.writer = r.workspace_id))
                  GROUP BY r.ctid),
             resolved AS (
                 UPDATE %I r SET dataset_workspace_id = c.home
                   FROM candidates c
                  WHERE r.ctid = c.row_id
              RETURNING c.holders)
             SELECT count(*), count(*) FILTER (WHERE holders > 1) FROM resolved',
            tbl, tbl)
           INTO attributed, ambiguous;
        PERFORM public.report_migration('20261026001402', format(
            '%s: attributed %s cross-workspace rows to a workspace the writer '
            'shares a member with or a public one, %s of them matching several '
            '(the lowest-sorting one kept)', tbl, attributed, ambiguous));

        -- Still NULL but the id is catalogued: only unrelated workspaces hold
        -- a dataset of that name.
        EXECUTE format(
            'DELETE FROM %I r
              WHERE r.dataset_workspace_id IS NULL
                AND r.dataset_id IN (SELECT dataset_id FROM dataset_metadata)',
            tbl);
        GET DIAGNOSTICS unrelated = ROW_COUNT;
        PERFORM public.report_migration('20261026001402', format(
            '%s: purged %s rows whose dataset only unrelated workspaces hold',
            tbl, unrelated));

        -- Still NULL: the dataset exists nowhere.
        EXECUTE format(
            'DELETE FROM %I WHERE dataset_workspace_id IS NULL', tbl);
        GET DIAGNOSTICS no_dataset = ROW_COUNT;
        PERFORM public.report_migration('20261026001402', format(
            '%s: purged %s rows naming a dataset that no longer exists',
            tbl, no_dataset));

        EXECUTE format(
            'DELETE FROM %I r
              WHERE NOT EXISTS (SELECT 1 FROM tool_invocations i
                                 WHERE i.workspace_id = r.workspace_id
                                   AND i.id = r.invocation_id)', tbl);
        GET DIAGNOSTICS no_invocation = ROW_COUNT;
        PERFORM public.report_migration('20261026001402', format(
            '%s: purged %s rows naming an invocation that no longer exists',
            tbl, no_invocation));
    END LOOP;
END $$;

ALTER TABLE dataset_lineage ALTER COLUMN dataset_workspace_id SET NOT NULL;
ALTER TABLE dataset_reads ALTER COLUMN dataset_workspace_id SET NOT NULL;

-- See PREVIOUS-IMAGE WRITES above: a PK lookup in the writing workspace, and
-- the row is dropped when that workspace does not hold the dataset.
CREATE OR REPLACE FUNCTION fill_lineage_dataset_workspace()
RETURNS TRIGGER AS $trig$
BEGIN
    IF NEW.dataset_workspace_id IS NULL THEN
        SELECT m.workspace_id INTO NEW.dataset_workspace_id
          FROM xylem.dataset_metadata m
         WHERE m.workspace_id = NEW.workspace_id
           AND m.dataset_id = NEW.dataset_id;
        IF NEW.dataset_workspace_id IS NULL THEN
            RETURN NULL;
        END IF;
    END IF;
    RETURN NEW;
END;
$trig$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_dataset_lineage_fill_home ON dataset_lineage;
CREATE TRIGGER trg_dataset_lineage_fill_home
    BEFORE INSERT ON dataset_lineage
    FOR EACH ROW EXECUTE FUNCTION fill_lineage_dataset_workspace();
DROP TRIGGER IF EXISTS trg_dataset_reads_fill_home ON dataset_reads;
CREATE TRIGGER trg_dataset_reads_fill_home
    BEFORE INSERT ON dataset_reads
    FOR EACH ROW EXECUTE FUNCTION fill_lineage_dataset_workspace();

-- The cascade looks rows up by the referenced key; without these a dataset
-- delete scans both tables.
CREATE INDEX IF NOT EXISTS idx_lineage_dataset_home
    ON dataset_lineage (dataset_workspace_id, dataset_id);
CREATE INDEX IF NOT EXISTS idx_dataset_reads_dataset_home
    ON dataset_reads (dataset_workspace_id, dataset_id);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'fk_dataset_lineage_dataset'
                      AND conrelid = 'dataset_lineage'::regclass) THEN
        ALTER TABLE dataset_lineage
            ADD CONSTRAINT fk_dataset_lineage_dataset
            FOREIGN KEY (dataset_workspace_id, dataset_id)
            REFERENCES dataset_metadata (workspace_id, dataset_id)
            ON DELETE CASCADE NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'fk_dataset_lineage_invocation'
                      AND conrelid = 'dataset_lineage'::regclass) THEN
        ALTER TABLE dataset_lineage
            ADD CONSTRAINT fk_dataset_lineage_invocation
            FOREIGN KEY (workspace_id, invocation_id)
            REFERENCES tool_invocations (workspace_id, id)
            ON DELETE CASCADE NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'fk_dataset_reads_dataset'
                      AND conrelid = 'dataset_reads'::regclass) THEN
        ALTER TABLE dataset_reads
            ADD CONSTRAINT fk_dataset_reads_dataset
            FOREIGN KEY (dataset_workspace_id, dataset_id)
            REFERENCES dataset_metadata (workspace_id, dataset_id)
            ON DELETE CASCADE NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'fk_dataset_reads_invocation'
                      AND conrelid = 'dataset_reads'::regclass) THEN
        ALTER TABLE dataset_reads
            ADD CONSTRAINT fk_dataset_reads_invocation
            FOREIGN KEY (workspace_id, invocation_id)
            REFERENCES tool_invocations (workspace_id, id)
            ON DELETE CASCADE NOT VALID;
    END IF;
END $$;

ALTER TABLE dataset_lineage VALIDATE CONSTRAINT fk_dataset_lineage_dataset;
ALTER TABLE dataset_lineage VALIDATE CONSTRAINT fk_dataset_lineage_invocation;
ALTER TABLE dataset_reads VALIDATE CONSTRAINT fk_dataset_reads_dataset;
ALTER TABLE dataset_reads VALIDATE CONSTRAINT fk_dataset_reads_invocation;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

-- Restores the previous schema. The purged rows named datasets or invocations
-- that no longer existed, so there is nothing to put back; dropping the column
-- returns the tables to the shape the previous image writes.
ALTER TABLE dataset_reads DROP CONSTRAINT IF EXISTS fk_dataset_reads_invocation;
ALTER TABLE dataset_reads DROP CONSTRAINT IF EXISTS fk_dataset_reads_dataset;
ALTER TABLE dataset_lineage DROP CONSTRAINT IF EXISTS fk_dataset_lineage_invocation;
ALTER TABLE dataset_lineage DROP CONSTRAINT IF EXISTS fk_dataset_lineage_dataset;

DROP TRIGGER IF EXISTS trg_dataset_reads_fill_home ON dataset_reads;
DROP TRIGGER IF EXISTS trg_dataset_lineage_fill_home ON dataset_lineage;
DROP FUNCTION IF EXISTS fill_lineage_dataset_workspace();

DROP INDEX IF EXISTS idx_dataset_reads_dataset_home;
DROP INDEX IF EXISTS idx_lineage_dataset_home;

ALTER TABLE dataset_reads DROP COLUMN IF EXISTS dataset_workspace_id;
ALTER TABLE dataset_lineage DROP COLUMN IF EXISTS dataset_workspace_id;

RESET ROLE;
