-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Every write to the three tables below draws a fresh revision from this one
-- sequence, so a revision never repeats for a key — not even after a delete
-- and re-create — and a stale compare-and-swap can never match by accident.
CREATE SEQUENCE IF NOT EXISTS agent_context_revisions;

-- Platform-managed agent skills. builtin holds a built-in's last seeded
-- definition (NULL for custom skills); reset copies it back, and a built-in
-- whose content differs from it is admin-modified.
CREATE TABLE IF NOT EXISTS skills (
    name            VARCHAR(64)  PRIMARY KEY
                    CHECK (name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'),
    description     TEXT         NOT NULL,
    instructions    TEXT         NOT NULL,
    sdk_scopes      TEXT[]       NOT NULL DEFAULT '{}',
    lead_only       BOOLEAN      NOT NULL DEFAULT FALSE,
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    builtin         JSONB,
    revision        BIGINT       NOT NULL DEFAULT nextval('agent_context_revisions'),
    updated_by      VARCHAR(255),
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- Always-on instruction blocks appended, in position order, to every chat
-- agent's system prompt.
CREATE TABLE IF NOT EXISTS context_blocks (
    id              UUID         PRIMARY KEY,
    title           VARCHAR(200) NOT NULL,
    body            TEXT         NOT NULL,
    enabled         BOOLEAN      NOT NULL DEFAULT TRUE,
    position        INTEGER      NOT NULL DEFAULT 0,
    revision        BIGINT       NOT NULL DEFAULT nextval('agent_context_revisions'),
    updated_by      VARCHAR(255),
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- Admin overrides of a built-in agent's base prompt template. A row exists only
-- while an override is in force. based_on_sha256 is the shipped template the
-- override was saved against, so a release that changes it can tell the admin.
CREATE TABLE IF NOT EXISTS system_prompts (
    agent_id        VARCHAR(64)  PRIMARY KEY,
    template        TEXT         NOT NULL,
    based_on_sha256 CHAR(64),
    revision        BIGINT       NOT NULL DEFAULT nextval('agent_context_revisions'),
    updated_by      VARCHAR(255),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS system_prompts;
DROP TABLE IF EXISTS context_blocks;
DROP TABLE IF EXISTS skills;
DROP SEQUENCE IF EXISTS agent_context_revisions;

RESET ROLE;
