-- migrate:up
SET ROLE xylem_user;
SET search_path TO xylem;

-- Tool invocations — first-class record of every gateway tool call
CREATE TABLE IF NOT EXISTS tool_invocations (
    id                  VARCHAR(255) NOT NULL,
    workspace_id        VARCHAR(255) NOT NULL,
    execution_id        VARCHAR(255),
    server_id           VARCHAR(128) NOT NULL,
    tool_name           VARCHAR(128) NOT NULL,
    arguments           JSONB,
    status              VARCHAR(32)  NOT NULL DEFAULT 'complete',
    started_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ,
    PRIMARY KEY (workspace_id, id)
);

CREATE INDEX IF NOT EXISTS idx_invocations_execution
    ON tool_invocations (execution_id);
CREATE INDEX IF NOT EXISTS idx_invocations_tool
    ON tool_invocations (server_id, tool_name);
CREATE INDEX IF NOT EXISTS idx_invocations_started
    ON tool_invocations (started_at);

-- Replace old dataset_lineage with invocation-mediated edges
DROP TABLE IF EXISTS dataset_lineage;

CREATE TABLE IF NOT EXISTS dataset_lineage (
    workspace_id        VARCHAR(255) NOT NULL,
    invocation_id       VARCHAR(255) NOT NULL,
    dataset_id          VARCHAR(255) NOT NULL,
    direction           VARCHAR(8)   NOT NULL,
    PRIMARY KEY (workspace_id, invocation_id, dataset_id, direction),
    CONSTRAINT chk_direction CHECK (direction IN ('input', 'output'))
);

CREATE INDEX IF NOT EXISTS idx_lineage_dataset
    ON dataset_lineage (workspace_id, dataset_id);
CREATE INDEX IF NOT EXISTS idx_lineage_invocation
    ON dataset_lineage (workspace_id, invocation_id);

RESET ROLE;

-- migrate:down
SET ROLE xylem_user;
SET search_path TO xylem;

DROP TABLE IF EXISTS dataset_lineage;
DROP TABLE IF EXISTS tool_invocations;

-- Recreate original dataset_lineage
CREATE TABLE IF NOT EXISTS dataset_lineage (
    workspace_id        VARCHAR(255) NOT NULL,
    child_dataset_id    VARCHAR(255) NOT NULL,
    parent_dataset_id   VARCHAR(255) NOT NULL,
    parent_workspace_id VARCHAR(255) NOT NULL,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (workspace_id, child_dataset_id, parent_dataset_id, parent_workspace_id),
    CONSTRAINT chk_no_self_loop CHECK (
        NOT (child_dataset_id = parent_dataset_id AND workspace_id = parent_workspace_id)
    )
);

CREATE INDEX IF NOT EXISTS idx_lineage_child
    ON dataset_lineage (workspace_id, child_dataset_id);
CREATE INDEX IF NOT EXISTS idx_lineage_parent
    ON dataset_lineage (parent_workspace_id, parent_dataset_id);
CREATE INDEX IF NOT EXISTS idx_lineage_created
    ON dataset_lineage (created_at);

RESET ROLE;
