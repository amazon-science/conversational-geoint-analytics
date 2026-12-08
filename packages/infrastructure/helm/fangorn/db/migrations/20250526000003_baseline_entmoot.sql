-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

CREATE TABLE IF NOT EXISTS agent_definitions (
    id VARCHAR(255) PRIMARY KEY,
    workspace_id VARCHAR(255),
    name VARCHAR(500) NOT NULL,
    description TEXT,
    system_prompt TEXT NOT NULL,
    tool_groups JSONB DEFAULT '[]',
    execution_mode VARCHAR(50) DEFAULT 'chat',
    model_id VARCHAR(255),
    max_iterations INTEGER DEFAULT 10,
    version INTEGER DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    created_by VARCHAR(255),
    deleted_at TIMESTAMPTZ,
    metadata JSONB DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_agent_definitions_workspace ON agent_definitions(workspace_id);

DROP TRIGGER IF EXISTS agent_definitions_updated_at ON agent_definitions;
CREATE TRIGGER agent_definitions_updated_at
    BEFORE UPDATE ON agent_definitions
    FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();

CREATE TABLE IF NOT EXISTS execution_records (
    id VARCHAR(255) PRIMARY KEY,
    user_id VARCHAR(255) NOT NULL,
    workspace_id VARCHAR(255) NOT NULL,
    started_at TIMESTAMPTZ NOT NULL,
    completed_at TIMESTAMPTZ,
    status VARCHAR(50) NOT NULL,
    execution_mode VARCHAR(50),
    input_messages JSONB NOT NULL,
    output_message JSONB,
    tool_calls JSONB DEFAULT '[]',
    token_usage JSONB DEFAULT '{}',
    duration_ms INTEGER,
    tool_call_count INTEGER DEFAULT 0,
    error TEXT,
    iteration_count INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_executions_user ON execution_records(user_id);
CREATE INDEX IF NOT EXISTS idx_executions_workspace ON execution_records(workspace_id);
CREATE INDEX IF NOT EXISTS idx_executions_status ON execution_records(status);
CREATE INDEX IF NOT EXISTS idx_executions_started_at ON execution_records(started_at);
CREATE INDEX IF NOT EXISTS idx_executions_queued ON execution_records(started_at ASC) WHERE status = 'queued';

CREATE TABLE IF NOT EXISTS sessions (
    chat_id VARCHAR(21) PRIMARY KEY,
    user_id VARCHAR(255) NOT NULL,
    workspace_id VARCHAR(255) NOT NULL,
    title VARCHAR(500) NOT NULL DEFAULT 'New Chat',
    status VARCHAR(50) NOT NULL DEFAULT 'active',
    metadata JSONB NOT NULL DEFAULT '{}',
    usage JSONB NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sessions_workspace
    ON sessions(workspace_id, user_id, status);
CREATE INDEX IF NOT EXISTS idx_sessions_updated
    ON sessions(user_id, updated_at DESC);

DROP TRIGGER IF EXISTS sessions_updated_at ON sessions;
CREATE TRIGGER sessions_updated_at
    BEFORE UPDATE ON sessions
    FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();

CREATE TABLE IF NOT EXISTS messages (
    message_id VARCHAR(21) PRIMARY KEY,
    chat_id VARCHAR(21) NOT NULL REFERENCES sessions(chat_id)
        ON DELETE CASCADE,
    parent_id VARCHAR(21),
    kind VARCHAR(20) NOT NULL,
    status VARCHAR(50) NOT NULL DEFAULT 'complete',
    model_name VARCHAR(255) DEFAULT '',
    usage JSONB NOT NULL DEFAULT '{}',
    metadata JSONB NOT NULL DEFAULT '{}',
    parts JSONB NOT NULL DEFAULT '[]',
    timestamp TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_messages_chat
    ON messages(chat_id, timestamp ASC);
CREATE INDEX IF NOT EXISTS idx_messages_parent
    ON messages(parent_id) WHERE parent_id IS NOT NULL;

DROP TRIGGER IF EXISTS messages_updated_at ON messages;
CREATE TRIGGER messages_updated_at
    BEFORE UPDATE ON messages
    FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();

UPDATE agent_definitions SET execution_mode = 'chat' WHERE execution_mode = 'simple';

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS messages;
DROP TABLE IF EXISTS sessions;
DROP TABLE IF EXISTS execution_records;
DROP TABLE IF EXISTS agent_definitions;

RESET ROLE;
