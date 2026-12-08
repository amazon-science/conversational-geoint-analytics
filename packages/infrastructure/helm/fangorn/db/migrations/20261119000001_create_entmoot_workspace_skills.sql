-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Chat skills a workspace owner saves for one workspace, offered beside the
-- platform set (entmoot.skills) in every chat session there. Same content
-- columns as skills; a platform skill of the same name wins at run time.
-- Revisions come from the sequence the platform agent-context tables share, so
-- a stale compare-and-swap never matches a re-created skill by accident.
CREATE TABLE IF NOT EXISTS workspace_skills (
    workspace_id    VARCHAR(255) NOT NULL,
    name            VARCHAR(64)  NOT NULL
                    CHECK (name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    description     TEXT         NOT NULL,
    instructions    TEXT         NOT NULL,
    sdk_scopes      TEXT[]       NOT NULL DEFAULT '{}',
    lead_only       BOOLEAN      NOT NULL DEFAULT FALSE,
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    revision        BIGINT       NOT NULL DEFAULT nextval('agent_context_revisions'),
    created_by      VARCHAR(255),
    updated_by      VARCHAR(255),
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    PRIMARY KEY (workspace_id, name)
);

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS workspace_skills;

RESET ROLE;
