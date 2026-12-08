-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Offloaded context payloads (issue #583): durable, cross-worker storage for
-- payloads moved out of the model context window (oversized user messages,
-- large tool results). Replaces the strands ContextOffloader's default
-- InMemoryStorage, which cannot work in entmoot's architecture: chat is
-- stateless per-turn (the agent is rebuilt each turn from the client-resent
-- transcript) and workers are horizontally scaled, so a reference minted in
-- turn N must resolve in turn N+1 on a DIFFERENT worker process.
--
-- References are content-addressed — "pg:{session_id}:{sha256_16}" — making
-- stores idempotent across turns and workers (same bytes => same ref,
-- ON CONFLICT DO NOTHING at the write site).
--
-- session_id is deliberately NOT a foreign key to sessions(chat_id): jobs
-- without a chat session scope payloads by execution_id, which has no
-- sessions row. Rows are immutable; retention is session-scoped cleanup via
-- the session index (follow-up janitor / session-delete hook).
CREATE TABLE IF NOT EXISTS offloaded_payloads (
    ref VARCHAR(128) PRIMARY KEY,
    session_id VARCHAR(64) NOT NULL,
    key VARCHAR(255) NOT NULL,
    content BYTEA NOT NULL,
    content_type VARCHAR(255) NOT NULL DEFAULT 'text/plain',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_offloaded_payloads_session
    ON offloaded_payloads(session_id);

-- dbmate records the migration in public.schema_migrations on this same
-- connection; the role must be reset or that write is denied (42501).
RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS offloaded_payloads;

RESET ROLE;
