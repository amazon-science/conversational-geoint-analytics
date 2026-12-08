-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Durable snapshot of the discovered model catalog. Written through on refresh,
-- read on startup so the platform survives restarts without re-hitting every
-- region. Keyed by discovery scope (partition:region-scope:default-region) so a
-- deployment can retain distinct catalogs for distinct IAM postures.
CREATE TABLE IF NOT EXISTS llm_model_catalog (
    scope_key TEXT PRIMARY KEY,
    catalog JSONB NOT NULL,
    refreshed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

DROP TABLE IF EXISTS llm_model_catalog;

RESET ROLE;
