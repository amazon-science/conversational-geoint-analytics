-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- One owner for the file-name split rule. The search trigger and the
-- SearchDatasets query both call this function, so the index and the query
-- cannot disagree on how a title's separators split.
CREATE OR REPLACE FUNCTION split_search_terms(input_text TEXT)
RETURNS TEXT AS $func$
BEGIN
    RETURN regexp_replace(
        input_text, '([[:alnum:]])[._/-]+(?=[[:alnum:]])', '\1 ', 'g'
    );
END;
$func$ LANGUAGE plpgsql IMMUTABLE;

GRANT EXECUTE ON FUNCTION split_search_terms(TEXT) TO PUBLIC;

-- Same vector as before; the split now comes from the shared function.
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

DROP FUNCTION IF EXISTS split_search_terms(TEXT);

RESET ROLE;
