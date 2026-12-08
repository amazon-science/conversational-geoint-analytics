-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Promote the curation "withhold this tool" flag out of override_definition
-- (20260822000001) into a real column. Every agent-facing tool read —
-- list_tools, count_tools_by_server, search_tools / enumerate_tools and the
-- semantic blend — excluded withheld tools with a
-- `override_definition->>'hidden' IS DISTINCT FROM 'true'` probe.
--
-- SOURCE OF TRUTH: override_definition stays authoritative; `hidden` is a
-- STORED generated column derived from it by PostgreSQL, so existing rows are
-- backfilled by the ALTER, the curation write path keeps writing only the JSONB
-- document, and the two cannot drift. put_tools carries override_definition
-- across its delete/reinsert, and the column is recomputed on that INSERT.
--
-- The derivation is exactly the predicate it replaces: hidden when the key's
-- text is 'true' (a JSON true, or a string "true"), otherwise — no override,
-- key absent, false, or a malformed value — not hidden. The COALESCE makes it
-- NULL-free, and the column is declared NOT NULL so the store can filter with
-- `NOT hidden`: that is the partial index's own predicate, which the planner
-- can match. A NULL-safe `hidden IS NOT TRUE` also matches NULL, so it does not
-- imply `NOT hidden` on a nullable column and could never use the index.
--
-- The effective-definition search trigger (update_effective_tool_search_vector)
-- reads override_definition, not this column, so it is unaffected. A BEFORE
-- trigger could not see a generated column's new value anyway.
--
-- TABLE REWRITE: adding a STORED generated column rewrites mcp_tools under an
-- ACCESS EXCLUSIVE lock; the table holds one row per advertised tool (hundreds),
-- so it completes in the migration transaction in milliseconds.
DO $$
DECLARE
    total BIGINT;
    withheld BIGINT;
BEGIN
    SELECT count(*),
           count(*) FILTER (WHERE override_definition->>'hidden' = 'true')
      INTO total, withheld
      FROM mcp_tools;

    PERFORM public.report_migration('20261026001302', format(
        'mcp_tools: %s rows, %s withheld by curation', total, withheld));
END $$;

ALTER TABLE mcp_tools
    ADD COLUMN IF NOT EXISTS hidden BOOLEAN
        GENERATED ALWAYS AS (
            COALESCE(override_definition->>'hidden' = 'true', false)
        ) STORED NOT NULL;

-- Agent-facing reads enumerate a server's visible tools.
CREATE INDEX IF NOT EXISTS idx_mcp_tools_visible_server
    ON mcp_tools (server_id)
    WHERE NOT hidden;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

-- Derived only, so dropping it loses nothing: the previous image probes
-- override_definition directly.
DROP INDEX IF EXISTS idx_mcp_tools_visible_server;
ALTER TABLE mcp_tools DROP COLUMN IF EXISTS hidden;

RESET ROLE;
