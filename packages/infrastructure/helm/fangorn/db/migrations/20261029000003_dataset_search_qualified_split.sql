-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- PL/pgSQL resolves a function name against the search_path of the session
-- that fires the trigger, not the schema the trigger lives in. The split call
-- is schema-qualified so a write to xylem.dataset_metadata from any session
-- finds it, as SearchDatasets' call already is.
CREATE OR REPLACE FUNCTION update_dataset_search_terms()
RETURNS TRIGGER AS $trig$
DECLARE
    title_text TEXT;
BEGIN
    title_text := COALESCE(NEW.metadata->>'title', '');

    NEW.search_vector :=
        setweight(to_tsvector('english', title_text), 'A') ||
        setweight(to_tsvector('english', xylem.split_search_terms(title_text)), 'A') ||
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

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

CREATE OR REPLACE FUNCTION update_dataset_search_terms()
RETURNS TRIGGER AS $trig$
DECLARE
    title_text TEXT;
BEGIN
    title_text := COALESCE(NEW.metadata->>'title', '');

    NEW.search_vector :=
        setweight(to_tsvector('english', title_text), 'A') ||
        setweight(to_tsvector('english', split_search_terms(title_text)), 'A') ||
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

RESET ROLE;
