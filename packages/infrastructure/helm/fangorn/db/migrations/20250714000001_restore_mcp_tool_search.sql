-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Restore the mcp_tools search machinery (lexical tsvector + semantic embedding
-- columns) that the never-merged 20250709000001_drop_mcp_tool_search migration
-- removed on any cluster that ran it.
--
-- Why a NEW forward migration rather than reverting the drop: reverting only
-- DELETED the drop file (commit 5a8ff180). dbmate is forward-only — a deleted
-- migration is never run "down", so a shared/long-lived cluster (the review
-- pool RDS instances persist across MRs) that already applied 20250709000001
-- keeps the columns dropped forever, while the restored code needs them:
-- put_tools ALWAYS INSERTs embedding/embedding_text/embedding_model, and the
-- ranked search path reads search_vector. Missing columns => 500 on every
-- server registration and on SearchTools. This migration puts them back.
--
-- MUST be a true no-op on a healthy cluster (baseline 20250526000004 +
-- 20250703000001 already created these). Two subtleties make a naive
-- CREATE OR REPLACE unsafe there:
--   1. On a fresh cluster the baseline ran the functions as the bootstrap
--      SUPERUSER (postgres), so they are owned by postgres — a
--      CREATE OR REPLACE as xylem_user fails with "must be owner" (42501).
--   2. We therefore create every object (functions, trigger, columns, index)
--      ONLY when it is absent, leaving the baseline-owned copies untouched.
--
-- The absence-guard is required for the columns/index too, not just the
-- functions: `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` and
-- `CREATE INDEX IF NOT EXISTS` run PostgreSQL's ownership check
-- (ATSimplePermissions) in the ALTER *prep* phase, BEFORE the IF-NOT-EXISTS
-- no-op is evaluated — so on a healthy cluster where mcp_tools is
-- postgres-owned and the column already exists, a bare ADD COLUMN would still
-- 42501. Gating each add on an information_schema existence check means the
-- ownership-requiring statement only executes on the wedged cluster, where
-- mcp_tools is provably xylem_user-owned (the never-merged drop migration ran
-- `ALTER TABLE mcp_tools DROP COLUMN` there as xylem_user and succeeded), so
-- the re-add succeeds. Net: a true no-op on a healthy cluster regardless of
-- table owner, and a working repair on the wedged one.

-- split_camel_case + the search-vector trigger: create only if missing.
-- Bodies are copied verbatim from the 20250526000004 baseline, so a wedged
-- cluster gets exactly the baseline definition back.
DO $do$
BEGIN
    IF to_regprocedure('xylem.split_camel_case(text)') IS NULL THEN
        CREATE FUNCTION split_camel_case(input_text TEXT)
        RETURNS TEXT AS $func$
        DECLARE
            result TEXT;
        BEGIN
            IF input_text IS NULL OR input_text = '' THEN
                RETURN '';
            END IF;
            result := regexp_replace(input_text, '([a-z])([A-Z])', '\1 \2', 'g');
            result := regexp_replace(result, '([A-Z]+)([A-Z][a-z])', '\1 \2', 'g');
            result := regexp_replace(result, '([a-zA-Z])([0-9])', '\1 \2', 'g');
            result := regexp_replace(result, '([0-9])([a-zA-Z])', '\1 \2', 'g');
            RETURN result;
        END;
        $func$ LANGUAGE plpgsql IMMUTABLE;
    END IF;

    IF to_regprocedure('xylem.update_tool_search_vector()') IS NULL THEN
        CREATE FUNCTION update_tool_search_vector()
        RETURNS TRIGGER AS $trig$
        BEGIN
            NEW.search_vector :=
                setweight(to_tsvector('english', COALESCE(split_camel_case(NEW.title), '')), 'A') ||
                setweight(to_tsvector('english', COALESCE(split_camel_case(NEW.name), '')), 'A') ||
                setweight(to_tsvector('english', COALESCE(NEW.description, '')), 'B') ||
                setweight(to_tsvector('english', COALESCE(NEW.input_schema::text, '')), 'C');
            RETURN NEW;
        END;
        $trig$ LANGUAGE plpgsql;
    END IF;
END
$do$;

-- Lexical full-text column + GIN index. Guarded on absence (see header): a
-- bare ADD COLUMN / CREATE INDEX runs the ownership check before the
-- IF-NOT-EXISTS no-op, so on a healthy postgres-owned table it would 42501
-- even though the object already exists. Gating on information_schema /
-- pg_class means the ownership-requiring DDL only fires where the object is
-- genuinely missing (the wedged, xylem_user-owned cluster).
DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'xylem'
          AND table_name = 'mcp_tools'
          AND column_name = 'search_vector'
    ) THEN
        ALTER TABLE mcp_tools ADD COLUMN search_vector TSVECTOR;
    END IF;

    IF to_regclass('xylem.idx_mcp_tools_search') IS NULL THEN
        CREATE INDEX idx_mcp_tools_search ON mcp_tools USING GIN(search_vector);
    END IF;
END
$do$;

-- Attach the trigger only when it is absent (the wedged-cluster case). On a
-- healthy cluster the baseline trigger already exists and is owned by postgres,
-- so we leave it alone rather than DROP/CREATE (which would need ownership).
DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgname = 'trg_update_tool_search_vector'
          AND tgrelid = 'xylem.mcp_tools'::regclass
    ) THEN
        CREATE TRIGGER trg_update_tool_search_vector
            BEFORE INSERT OR UPDATE ON mcp_tools
            FOR EACH ROW EXECUTE FUNCTION update_tool_search_vector();
    END IF;
END
$do$;

-- Backfill search_vector for rows registered while the column was absent
-- (a no-op on a healthy cluster where the trigger has always populated it).
UPDATE mcp_tools SET search_vector =
    setweight(to_tsvector('english', COALESCE(split_camel_case(title), '')), 'A') ||
    setweight(to_tsvector('english', COALESCE(split_camel_case(name), '')), 'A') ||
    setweight(to_tsvector('english', COALESCE(description, '')), 'B') ||
    setweight(to_tsvector('english', COALESCE(input_schema::text, '')), 'C')
WHERE search_vector IS NULL;

-- Semantic-search columns (JSONB embedding + provenance), from 20250703000001.
-- Same absence-guard rationale as the search_vector column above: each ADD is
-- gated on information_schema so the ownership-checked DDL never runs on a
-- healthy cluster where the column already exists.
DO $do$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'xylem' AND table_name = 'mcp_tools'
          AND column_name = 'embedding'
    ) THEN
        ALTER TABLE mcp_tools ADD COLUMN embedding JSONB;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'xylem' AND table_name = 'mcp_tools'
          AND column_name = 'embedding_text'
    ) THEN
        ALTER TABLE mcp_tools ADD COLUMN embedding_text TEXT;
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'xylem' AND table_name = 'mcp_tools'
          AND column_name = 'embedding_model'
    ) THEN
        ALTER TABLE mcp_tools ADD COLUMN embedding_model VARCHAR(128);
    END IF;
END
$do$;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

-- Symmetric teardown. Only meaningful if this migration is rolled back in
-- isolation; the columns/functions otherwise belong to the baseline +
-- 20250703000001, so we intentionally do NOT drop them here — a down of this
-- repair must not re-break a healthy cluster whose baseline owns them. No-op.

RESET ROLE;
