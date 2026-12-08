-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- PostgreSQL's parser reads "quarterly report.pdf" as the word "quarterly" and
-- one file token "report.pdf", and "IR-2026-0417.pdf" as a single file token,
-- so an uploaded document was unreachable by any word of its own name. The
-- title is now also indexed with the separators between its word characters
-- split out. SearchDatasets splits the query the same way.
--
-- A new service-owned function rather than CREATE OR REPLACE of
-- update_dataset_search_vector(): on older clusters the bootstrap superuser
-- still owns that one, and replacing it fails with 42501.
CREATE OR REPLACE FUNCTION update_dataset_search_terms()
RETURNS TRIGGER AS $trig$
DECLARE
    title_text TEXT;
BEGIN
    title_text := COALESCE(NEW.metadata->>'title', '');

    NEW.search_vector :=
        setweight(to_tsvector('english', title_text), 'A') ||
        setweight(
            to_tsvector(
                'english',
                regexp_replace(
                    title_text, '([[:alnum:]])[._/-]+(?=[[:alnum:]])', '\1 ', 'g'
                )
            ),
            'A'
        ) ||
        setweight(
            to_tsvector('english', COALESCE(NEW.metadata->>'description', '')),
            'B'
        ) ||
        setweight(
            to_tsvector('english', COALESCE(NEW.metadata->>'source', '')),
            'C'
        ) ||
        setweight(to_tsvector('english', COALESCE(NEW.dataset_id, '')), 'C');
    RETURN NEW;
END;
$trig$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_update_dataset_search_vector ON dataset_metadata;
CREATE TRIGGER trg_update_dataset_search_vector
    BEFORE INSERT OR UPDATE ON dataset_metadata
    FOR EACH ROW EXECUTE FUNCTION update_dataset_search_terms();

-- Re-derive every existing row's vector without touching its updated_at. A
-- table that came through the object_metadata rename may have no such trigger.
DO $$
DECLARE
    has_stamp BOOLEAN := EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgrelid = 'xylem.dataset_metadata'::regclass
          AND tgname = 'dataset_metadata_updated_at'
    );
BEGIN
    IF has_stamp THEN
        ALTER TABLE dataset_metadata DISABLE TRIGGER dataset_metadata_updated_at;
    END IF;
    UPDATE dataset_metadata SET metadata = metadata;
    IF has_stamp THEN
        ALTER TABLE dataset_metadata ENABLE TRIGGER dataset_metadata_updated_at;
    END IF;
END $$;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP TRIGGER IF EXISTS trg_update_dataset_search_vector ON dataset_metadata;
DO $$
BEGIN
    IF to_regprocedure('xylem.update_dataset_search_vector()') IS NOT NULL THEN
        CREATE TRIGGER trg_update_dataset_search_vector
            BEFORE INSERT OR UPDATE ON dataset_metadata
            FOR EACH ROW EXECUTE FUNCTION update_dataset_search_vector();
    END IF;
END $$;
DROP FUNCTION IF EXISTS update_dataset_search_terms();

DO $$
DECLARE
    has_stamp BOOLEAN := EXISTS (
        SELECT 1 FROM pg_trigger
        WHERE tgrelid = 'xylem.dataset_metadata'::regclass
          AND tgname = 'dataset_metadata_updated_at'
    );
BEGIN
    IF has_stamp THEN
        ALTER TABLE dataset_metadata DISABLE TRIGGER dataset_metadata_updated_at;
    END IF;
    UPDATE dataset_metadata SET metadata = metadata;
    IF has_stamp THEN
        ALTER TABLE dataset_metadata ENABLE TRIGGER dataset_metadata_updated_at;
    END IF;
END $$;

RESET ROLE;
