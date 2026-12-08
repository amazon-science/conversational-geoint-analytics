-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Platform tool controls: the per-user calls-per-minute ceiling. A singleton (id
-- pinned to 1) with a revision for optimistic concurrency, plus an append-only
-- history of every write.
--
-- A fresh install has no row: the service reads that as the default per-user
-- ceiling until an administrator stores something.
CREATE TABLE IF NOT EXISTS tool_settings (
    id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    calls_per_minute INT NOT NULL CHECK (calls_per_minute BETWEEN 1 AND 10000000),
    revision INT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by TEXT
);

CREATE TABLE IF NOT EXISTS tool_settings_history (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    revision INT NOT NULL,
    calls_per_minute INT NOT NULL,
    action TEXT NOT NULL,
    changed_by TEXT NOT NULL,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS tool_settings_history;
DROP TABLE IF EXISTS tool_settings;

RESET ROLE;
