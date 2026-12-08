-- migrate:up
SET ROLE capabilities_user;
SET search_path TO capabilities;

CREATE TABLE IF NOT EXISTS capabilities (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id VARCHAR(255) NOT NULL,
    name VARCHAR(64) NOT NULL,
    endpoint_name VARCHAR(255) NOT NULL,
    model_name VARCHAR(255) NOT NULL,
    model_ref TEXT,
    description TEXT NOT NULL DEFAULT '',
    instructions TEXT NOT NULL DEFAULT '',
    input_schema JSONB NOT NULL DEFAULT '{}',
    output_schema JSONB NOT NULL DEFAULT '{}',
    dataset_ids TEXT[] NOT NULL DEFAULT '{}',
    kind VARCHAR(32) NOT NULL DEFAULT 'tabular',
    sample_input JSONB,
    eval_metrics JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (workspace_id, name),
    CONSTRAINT chk_capability_name_format CHECK (name ~ '^[A-Za-z0-9_-]+$'),
    CONSTRAINT chk_capability_kind CHECK (
        kind IN ('tabular', 'tensor', 'text', 'bytes', 'compute')
    )
);

CREATE INDEX IF NOT EXISTS idx_capabilities_workspace
    ON capabilities(workspace_id);
CREATE INDEX IF NOT EXISTS idx_capabilities_name
    ON capabilities(name);
CREATE INDEX IF NOT EXISTS idx_capabilities_endpoint_name
    ON capabilities(endpoint_name);

DROP TRIGGER IF EXISTS capabilities_updated_at ON capabilities;
CREATE TRIGGER capabilities_updated_at
    BEFORE UPDATE ON capabilities
    FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();

RESET ROLE;

-- migrate:down
SET ROLE capabilities_user;
SET search_path TO capabilities;

DROP TABLE IF EXISTS capabilities;

RESET ROLE;
