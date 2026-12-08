-- migrate:up
-- Migration 20250526000004 was originally introduced with table name
-- ``object_metadata`` and later edited in-place to ``dataset_metadata``
-- (same version number). Clusters whose PVC pre-dates that edit have
-- the migration recorded as applied but the wrong table name, causing
-- 500s on all /datasets endpoints. This migration fixes those clusters
-- idempotently: rename if old name exists, create if neither exists.
SET ROLE xylem_user;
SET search_path TO xylem;

DO $$
BEGIN
    -- Case 1: old name exists, new name does not — rename
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'object_metadata'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'dataset_metadata'
    ) THEN
        ALTER TABLE object_metadata RENAME TO dataset_metadata;
        -- Rename indexes (IF EXISTS guards handle partially-renamed states)
        ALTER INDEX IF EXISTS idx_object_metadata_workspace RENAME TO idx_dataset_metadata_workspace;
        ALTER INDEX IF EXISTS idx_object_metadata_search RENAME TO idx_dataset_metadata_search;
    END IF;

    -- Case 2: neither exists — create fresh (e.g. PVC wiped between
    -- 0004-object_metadata and 0004-dataset_metadata eras)
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'xylem' AND table_name = 'dataset_metadata'
    ) THEN
        CREATE TABLE dataset_metadata (
            workspace_id  VARCHAR(255) NOT NULL,
            dataset_id    VARCHAR(255) NOT NULL,
            metadata      JSONB        NOT NULL,
            created_at    TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            updated_at    TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            search_vector TSVECTOR,
            PRIMARY KEY (workspace_id, dataset_id)
        );
        CREATE INDEX idx_dataset_metadata_workspace ON dataset_metadata(workspace_id);
        CREATE INDEX idx_dataset_metadata_search    ON dataset_metadata USING GIN(search_vector);
    END IF;
END $$;

RESET ROLE;

-- migrate:down
-- Intentionally a no-op: reverting a rename after data may have been
-- written under the new name would cause data loss.
