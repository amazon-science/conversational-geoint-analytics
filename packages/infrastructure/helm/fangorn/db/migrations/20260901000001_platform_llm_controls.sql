-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Platform LLM routing controls: one authoritative policy plus its audit trail.
--
-- `llm_settings` is a singleton (id is pinned to 1 by a CHECK), so the platform
-- has exactly one routing policy. `revision` carries optimistic concurrency: an
-- update names the revision it read, and the store only writes when that still
-- matches, incrementing it on success.
--
-- `llm_settings_history` is append-only. Every mutation (bootstrap, update,
-- clear) writes a full JSONB snapshot of the resulting settings alongside the
-- action and the identity that made it, so the policy's evolution is auditable
-- independently of the live row.
CREATE TABLE IF NOT EXISTS llm_settings (
    id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    settings JSONB NOT NULL,
    revision INT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS llm_settings_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    revision INT NOT NULL,
    settings JSONB NOT NULL,
    action TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS llm_settings_history;
DROP TABLE IF EXISTS llm_settings;

RESET ROLE;
