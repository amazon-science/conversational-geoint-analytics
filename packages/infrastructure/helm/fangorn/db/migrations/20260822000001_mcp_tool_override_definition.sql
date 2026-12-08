-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Curated tool definitions, held apart from the introspected ones.
--
-- Every other column on this table is *observed state*: refresh_server and
-- heartbeat re-introspection both call put_tools, which deletes a server's rows
-- and reinserts whatever the MCP server currently advertises. Anything an
-- operator edited in those columns would survive until the next refresh and
-- then vanish, which is why tool curation had nowhere to live.
--
-- override_definition is *desired state* and is carried across that
-- delete/reinsert by put_tools. The tool an agent sees is the introspected row
-- with any non-null override keys applied on top, so an operator can reword a
-- description an agent keeps misreading, narrow an input schema, or withhold a
-- tool entirely — without editing the upstream server and without the edit
-- being clobbered.
--
-- Shape (all keys optional; a present key overrides that field):
--   {
--     "hidden":       bool,        -- withhold from agent-facing enumeration
--     "title":        str,
--     "description":  str,
--     "input_schema": object,
--     "capabilities": [str],
--     "updated_by":   str,         -- principal_id, for the audit trail
--     "updated_at":   timestamptz  -- ISO 8601
--   }
--
-- NULL means "no override" and is the default, so an untouched deployment
-- behaves exactly as before.
ALTER TABLE mcp_tools
    ADD COLUMN IF NOT EXISTS override_definition JSONB DEFAULT NULL;

-- Full-text search is agent-facing, so both the returned definition and the
-- terms that locate it must use the effective fields.
--
-- Do not replace update_tool_search_vector(): on older clusters the bootstrap
-- superuser still owns that function, even though 00-bootstrap.sql transfers
-- table ownership to xylem_user before dbmate runs. A distinct service-owned
-- function avoids a 42501 while preserving the old function for rollback.
-- OR REPLACE below does not conflict with that note: it replaces only this
-- new, service-owned name, and makes the one statement PostgreSQL gives no
-- IF NOT EXISTS for match the rest of the file's replay-safety.
CREATE OR REPLACE FUNCTION update_effective_tool_search_vector()
RETURNS TRIGGER AS $trig$
BEGIN
    NEW.search_vector :=
        setweight(
            to_tsvector(
                'english',
                COALESCE(
                    split_camel_case(
                        COALESCE(
                            NEW.override_definition->>'title',
                            NEW.title
                        )
                    ),
                    ''
                )
            ),
            'A'
        ) ||
        setweight(
            to_tsvector(
                'english',
                COALESCE(split_camel_case(NEW.name), '')
            ),
            'A'
        ) ||
        setweight(
            to_tsvector(
                'english',
                COALESCE(
                    NEW.override_definition->>'description',
                    NEW.description,
                    ''
                )
            ),
            'B'
        ) ||
        setweight(
            to_tsvector(
                'english',
                COALESCE(
                    (NEW.override_definition->'input_schema')::text,
                    NEW.input_schema::text,
                    ''
                )
            ),
            'C'
        );
    RETURN NEW;
END;
$trig$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_update_tool_search_vector ON mcp_tools;
CREATE TRIGGER trg_update_tool_search_vector
    BEFORE INSERT OR UPDATE ON mcp_tools
    FOR EACH ROW EXECUTE FUNCTION update_effective_tool_search_vector();

-- Existing rows were indexed before override_definition participated in the
-- trigger. A no-op assignment fires that trigger and rebuilds every vector from
-- the effective definition.
UPDATE mcp_tools SET search_vector = search_vector;

-- Partial index: overrides are rare (a handful of curated tools out of ~100),
-- and the queries that care are "which tools are curated" for the admin facet
-- and "is this one hidden" during enumeration.
CREATE INDEX IF NOT EXISTS idx_mcp_tools_override
    ON mcp_tools(server_id, name)
    WHERE override_definition IS NOT NULL;

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP INDEX IF EXISTS idx_mcp_tools_override;

-- Restore the pre-curation trigger before removing the column the effective
-- function references. The original function was deliberately left untouched.
DROP TRIGGER IF EXISTS trg_update_tool_search_vector ON mcp_tools;
CREATE TRIGGER trg_update_tool_search_vector
    BEFORE INSERT OR UPDATE ON mcp_tools
    FOR EACH ROW EXECUTE FUNCTION update_tool_search_vector();

UPDATE mcp_tools SET search_vector = search_vector;

DROP FUNCTION IF EXISTS update_effective_tool_search_vector();

ALTER TABLE mcp_tools
    DROP COLUMN IF EXISTS override_definition;

RESET ROLE;
