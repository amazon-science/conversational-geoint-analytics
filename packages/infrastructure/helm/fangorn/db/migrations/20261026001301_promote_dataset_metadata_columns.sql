-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Promote the four dataset_metadata fields the store filters on out of the
-- JSONB blob and into real, indexable columns.
--
-- Every listing, count and search filtered on `metadata->>'status'`,
-- `(metadata->>'data_expired')::boolean`, `metadata->>'source'` and
-- `metadata->>'structure'` — probes no index could serve, so hiding expired /
-- EMPTY rows and the source/structure facets cost a filter over every row of
-- the workspace.
--
-- SOURCE OF TRUTH: the blob stays authoritative; the columns are derived from
-- it by PostgreSQL. They are STORED generated columns, so:
--   * existing rows are backfilled by the ALTER itself (no UPDATE pass);
--   * every INSERT/UPDATE of `metadata` recomputes them in the same statement,
--     so the write path (PostgresMetadataStore._write_meta / put_dataset) keeps
--     writing only the blob and the two cannot drift;
--   * nothing can write the columns directly (PostgreSQL rejects it).
--
-- Derivations mirror the predicates they replace:
--   status       metadata->>'status'     (NULL for a blob without the key; the
--                                          store compares IS DISTINCT FROM)
--   data_expired the old `(…)::boolean` cast accepted any PostgreSQL boolean
--                spelling and *raised* on anything else, which in a generated
--                column would abort this migration on one malformed legacy row.
--                So it is the same spellings matched as text (a JSON true and a
--                string "true" both read 'true' through ->>), and anything
--                else — absent, null, false, garbage — is false. The report
--                below counts the rows that are not a JSON boolean.
--   source       metadata->>'source'
--   structure    metadata->>'structure'
--
-- TABLE REWRITE: adding a STORED generated column rewrites the table under an
-- ACCESS EXCLUSIVE lock. dataset_metadata holds thousands of rows, so the
-- rewrite (and the index builds below) completes in well under a second inside
-- the migration transaction; no CONCURRENTLY dance is warranted.
--
-- Idempotent: ADD COLUMN / CREATE INDEX use IF NOT EXISTS.
DO $$
DECLARE
    total BIGINT;
    non_boolean_expired BIGINT;
BEGIN
    SELECT count(*),
           count(*) FILTER (
               WHERE metadata ? 'data_expired'
                 AND jsonb_typeof(metadata->'data_expired') <> 'boolean'
           )
      INTO total, non_boolean_expired
      FROM dataset_metadata;

    PERFORM public.report_migration('20261026001301', format(
        'dataset_metadata: %s rows, %s with a non-boolean data_expired',
        total, non_boolean_expired));
END $$;

ALTER TABLE dataset_metadata
    ADD COLUMN IF NOT EXISTS status TEXT
        GENERATED ALWAYS AS (metadata->>'status') STORED,
    ADD COLUMN IF NOT EXISTS data_expired BOOLEAN
        GENERATED ALWAYS AS (
            COALESCE(
                lower(btrim(metadata->>'data_expired'))
                    IN ('t', 'true', 'y', 'yes', 'on', '1'),
                false
            )
        ) STORED,
    ADD COLUMN IF NOT EXISTS source TEXT
        GENERATED ALWAYS AS (metadata->>'source') STORED,
    ADD COLUMN IF NOT EXISTS structure TEXT
        GENERATED ALWAYS AS (metadata->>'structure') STORED;

-- The default (visible-only) listing: same key and order as
-- idx_dataset_metadata_workspace_created (20260814000001), restricted to the
-- rows a listing returns. The predicate text matches the store's
-- _VISIBLE_ONLY_SQL so the planner can prove the query implies it. The
-- unrestricted index stays for include_hidden reads and the GC sweep.
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_visible
    ON dataset_metadata (workspace_id, created_at DESC, dataset_id DESC)
    WHERE NOT data_expired AND status IS DISTINCT FROM 'empty';

-- Source / structure facets within a workspace.
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_workspace_source
    ON dataset_metadata (workspace_id, source);
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_workspace_structure
    ON dataset_metadata (workspace_id, structure);

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user.
RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

-- The blob was never stopped from carrying these fields, so dropping the
-- derived columns loses nothing; the previous image filters the blob directly.
DROP INDEX IF EXISTS idx_dataset_metadata_workspace_structure;
DROP INDEX IF EXISTS idx_dataset_metadata_workspace_source;
DROP INDEX IF EXISTS idx_dataset_metadata_visible;

ALTER TABLE dataset_metadata
    DROP COLUMN IF EXISTS structure,
    DROP COLUMN IF EXISTS source,
    DROP COLUMN IF EXISTS data_expired,
    DROP COLUMN IF EXISTS status;

RESET ROLE;
