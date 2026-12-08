-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Dataset metadata table
CREATE TABLE IF NOT EXISTS dataset_metadata (
    workspace_id VARCHAR(255) NOT NULL,
    dataset_id VARCHAR(255) NOT NULL,
    metadata JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    search_vector TSVECTOR,
    PRIMARY KEY (workspace_id, dataset_id)
);

CREATE INDEX IF NOT EXISTS idx_dataset_metadata_workspace ON dataset_metadata(workspace_id);
CREATE INDEX IF NOT EXISTS idx_dataset_metadata_search ON dataset_metadata USING GIN(search_vector);

DROP TRIGGER IF EXISTS dataset_metadata_updated_at ON dataset_metadata;
CREATE TRIGGER dataset_metadata_updated_at
    BEFORE UPDATE ON dataset_metadata
    FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();

-- Trigger: populate search_vector from JSONB metadata fields
-- Weights: title=A, description=B, source+id=C (mirrors mcp_tools pattern)
CREATE OR REPLACE FUNCTION update_dataset_search_vector()
RETURNS TRIGGER AS $trig$
DECLARE
    title_text TEXT;
    desc_text TEXT;
    source_text TEXT;
    id_text TEXT;
BEGIN
    title_text := COALESCE(NEW.metadata->>'title', '');
    desc_text := COALESCE(NEW.metadata->>'description', '');
    source_text := COALESCE(NEW.metadata->>'source', '');
    id_text := COALESCE(NEW.dataset_id, '');

    NEW.search_vector :=
        setweight(to_tsvector('english', title_text), 'A') ||
        setweight(to_tsvector('english', desc_text), 'B') ||
        setweight(to_tsvector('english', source_text), 'C') ||
        setweight(to_tsvector('english', id_text), 'C');
    RETURN NEW;
END;
$trig$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_update_dataset_search_vector ON dataset_metadata;
CREATE TRIGGER trg_update_dataset_search_vector
    BEFORE INSERT OR UPDATE ON dataset_metadata
    FOR EACH ROW EXECUTE FUNCTION update_dataset_search_vector();

-- MCP Servers table
CREATE TABLE IF NOT EXISTS mcp_servers (
    id VARCHAR(64) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    endpoint TEXT NOT NULL,
    transport VARCHAR(50) NOT NULL,
    tool_group VARCHAR(255),
    heartbeat_enabled BOOLEAN DEFAULT TRUE,
    heartbeat_interval_seconds INTEGER DEFAULT 60,
    auth_config JSONB,
    metadata JSONB DEFAULT '{}',
    health_status VARCHAR(50) DEFAULT 'unknown',
    consecutive_failures INTEGER DEFAULT 0,
    registered_at TIMESTAMPTZ DEFAULT NOW(),
    last_seen TIMESTAMPTZ,
    CONSTRAINT chk_server_id_format CHECK (id ~ '^[A-Za-z0-9_-]+$')
);

CREATE INDEX IF NOT EXISTS idx_mcp_servers_tool_group ON mcp_servers(tool_group);
CREATE INDEX IF NOT EXISTS idx_mcp_servers_health ON mcp_servers(health_status);

-- MCP Tools table
CREATE TABLE IF NOT EXISTS mcp_tools (
    server_id VARCHAR(64) NOT NULL REFERENCES mcp_servers(id) ON DELETE CASCADE,
    name VARCHAR(64) NOT NULL,
    title TEXT,
    description TEXT DEFAULT '',
    input_schema JSONB DEFAULT '{}',
    read_only_hint BOOLEAN DEFAULT FALSE,
    destructive_hint BOOLEAN DEFAULT TRUE,
    idempotent_hint BOOLEAN DEFAULT FALSE,
    open_world_hint BOOLEAN DEFAULT TRUE,
    capabilities TEXT[] DEFAULT '{}',
    output_schema JSONB,
    indexed_at TIMESTAMPTZ DEFAULT NOW(),
    search_vector TSVECTOR,
    workspace_id VARCHAR(255) DEFAULT NULL,
    PRIMARY KEY (server_id, name),
    CONSTRAINT chk_tool_name_format CHECK (name ~ '^[A-Za-z0-9_.-]+$')
);

CREATE INDEX IF NOT EXISTS idx_mcp_tools_server ON mcp_tools(server_id);
CREATE INDEX IF NOT EXISTS idx_mcp_tools_search ON mcp_tools USING GIN(search_vector);
CREATE INDEX IF NOT EXISTS idx_mcp_tools_read_only ON mcp_tools(read_only_hint);
CREATE INDEX IF NOT EXISTS idx_mcp_tools_workspace ON mcp_tools(workspace_id, server_id);

-- Function to split CamelCase for search
CREATE OR REPLACE FUNCTION split_camel_case(input_text TEXT)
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

-- Trigger function for tool search vector
CREATE OR REPLACE FUNCTION update_tool_search_vector()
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

DROP TRIGGER IF EXISTS trg_update_tool_search_vector ON mcp_tools;
CREATE TRIGGER trg_update_tool_search_vector
    BEFORE INSERT OR UPDATE ON mcp_tools
    FOR EACH ROW EXECUTE FUNCTION update_tool_search_vector();

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP TABLE IF EXISTS mcp_tools;
DROP TABLE IF EXISTS mcp_servers;
DROP TABLE IF EXISTS dataset_metadata;
DROP FUNCTION IF EXISTS update_dataset_search_vector();
DROP FUNCTION IF EXISTS split_camel_case(TEXT);
DROP FUNCTION IF EXISTS update_tool_search_vector();

RESET ROLE;
