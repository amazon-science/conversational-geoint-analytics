-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Ordered listing of a workspace's objects, which is how the Explorer pages.
-- The table only had idx_dataset_metadata_workspace (workspace_id), so every
-- page sorted the workspace's entire row set before LIMIT — including the
-- bounded first page. This makes a page an index range scan instead.
--
-- Column order matches the query's ORDER BY created_at DESC, dataset_id DESC so
-- the index satisfies the sort as well as the workspace filter. dataset_id is
-- part of the key, not decoration: created_at defaults to NOW() and a burst of
-- agent-created objects shares a timestamp, so created_at alone is not a total
-- order and keyset seeks on (created_at, dataset_id) need the pair to be unique
-- — which it is, being the primary key.
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_workspace_created
    ON dataset_metadata (workspace_id, created_at DESC, dataset_id DESC);

-- Reset to the login role so dbmate's version-record INSERT into the
-- postgres-owned public.schema_migrations runs as the connection user, not
-- xylem_user (which lacks the grant → the whole migration transaction rolls
-- back). Matches the convention in 20260805000003.
RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP INDEX IF EXISTS idx_dataset_metadata_workspace_created;

RESET ROLE;
