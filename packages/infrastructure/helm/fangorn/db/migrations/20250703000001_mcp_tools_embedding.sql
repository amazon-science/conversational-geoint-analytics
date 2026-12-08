-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Semantic tool search: store a text-embedding vector per tool so discovery
-- can match on meaning, not just lexical tsvector overlap (e.g. a query for
-- "earthquake" should find a tool whose description only says "seismic").
--
-- Stored as JSONB (a float array), NOT pgvector: the stock postgres:17-alpine
-- image has no `vector` extension, and the tool set is small (~100 rows), so
-- cosine similarity is computed in-process over the candidate set — no ANN
-- index is needed. embedding_text records exactly what was embedded so a
-- backfill can skip rows whose source text is unchanged.
ALTER TABLE mcp_tools
    ADD COLUMN IF NOT EXISTS embedding JSONB,
    ADD COLUMN IF NOT EXISTS embedding_text TEXT,
    ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(128);

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

ALTER TABLE mcp_tools
    DROP COLUMN IF EXISTS embedding,
    DROP COLUMN IF EXISTS embedding_text,
    DROP COLUMN IF EXISTS embedding_model;

RESET ROLE;
