-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Two indexes keep dataset search's cost tied to the rows it returns rather
-- than the rows it looks at.

-- 1. Full-text search over visible rows only. Search always hides expired and
--    EMPTY datasets, so with the plain GIN index every match had its row read
--    just to be filtered out or kept. A partial index whose predicate is the
--    same expression as PostgresMetadataStore._VISIBLE_ONLY_SQL (over the
--    promoted columns of 20261026001301, as idx_dataset_metadata_visible)
--    lets the planner drop that filter. The predicate must stay textually
--    equivalent to the query's, or the planner stops choosing this index.
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_search_visible
    ON dataset_metadata USING GIN (search_vector)
    WHERE NOT data_expired AND status IS DISTINCT FROM 'empty';

-- 2. Browse-mode search filtered by source and structure, which the UI fires
--    on workspace entry. Without it Postgres read and sorted the whole
--    workspace to find the few matching rows. The promoted source and
--    structure columns (20261026001301) are the keys; source leads structure because
--    it is the more selective key and a source-only filter can still use the
--    prefix; created_at / dataset_id follow the browse ORDER BY.
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_workspace_source_structure
    ON dataset_metadata (
        workspace_id,
        source,
        structure,
        created_at DESC,
        dataset_id DESC
    );

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user.
RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP INDEX IF EXISTS idx_dataset_metadata_workspace_source_structure;
DROP INDEX IF EXISTS idx_dataset_metadata_search_visible;

RESET ROLE;
