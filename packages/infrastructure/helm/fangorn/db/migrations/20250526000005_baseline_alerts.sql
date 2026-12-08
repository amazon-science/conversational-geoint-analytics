-- migrate:up
SET ROLE alerts_user;
SET search_path TO alerts;

CREATE TABLE IF NOT EXISTS alert_rules (
    id VARCHAR(255) PRIMARY KEY,
    workspace_id VARCHAR(255) NOT NULL,
    dataset_id VARCHAR(255) NOT NULL,
    name VARCHAR(255) NOT NULL,
    description TEXT DEFAULT '',
    workspace_refs TEXT[] NOT NULL DEFAULT '{}',
    conditions JSONB NOT NULL CHECK (jsonb_typeof(conditions) = 'array'),
    match_mode TEXT NOT NULL DEFAULT 'all' CHECK (match_mode IN ('all', 'any')),
    enabled BOOLEAN NOT NULL DEFAULT true,
    cooldown_minutes INTEGER NOT NULL DEFAULT 60,
    cooldown_cleared_at TIMESTAMPTZ DEFAULT NULL,
    acknowledged_at TIMESTAMPTZ DEFAULT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_alert_rules_workspace ON alert_rules(workspace_id);
CREATE INDEX IF NOT EXISTS idx_alert_rules_dataset ON alert_rules(dataset_id);
CREATE INDEX IF NOT EXISTS idx_alert_rules_enabled ON alert_rules(workspace_id) WHERE enabled = true;

DROP TRIGGER IF EXISTS update_alert_rules_updated_at ON alert_rules;
CREATE TRIGGER update_alert_rules_updated_at
    BEFORE UPDATE ON alert_rules
    FOR EACH ROW EXECUTE FUNCTION public.update_updated_at();

CREATE TABLE IF NOT EXISTS subscriptions (
    id VARCHAR(255) PRIMARY KEY,
    alert_rule_id VARCHAR(255) NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    user_id VARCHAR(255) NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('webhook', 'queue', 'in_app')),
    channel_config JSONB NOT NULL CHECK (jsonb_typeof(channel_config) = 'object'),
    enabled BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_subscriptions_alert_rule ON subscriptions(alert_rule_id);
CREATE INDEX IF NOT EXISTS idx_subscriptions_user ON subscriptions(user_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_subscriptions_unique_in_app
    ON subscriptions(alert_rule_id, user_id) WHERE channel = 'in_app' AND enabled = true;
CREATE UNIQUE INDEX IF NOT EXISTS idx_subscriptions_unique_webhook_url
    ON subscriptions(alert_rule_id, user_id, (channel_config->>'url'))
    WHERE channel = 'webhook' AND enabled = true;

-- Append-only event log. Consider range partitioning on fired_at or
-- periodic DELETE WHERE fired_at < now() - interval '90 days' for
-- retention once event volume warrants it.
CREATE TABLE IF NOT EXISTS alert_events (
    id VARCHAR(255) PRIMARY KEY,
    alert_rule_id VARCHAR(255) NOT NULL REFERENCES alert_rules(id) ON DELETE CASCADE,
    execution_id VARCHAR(255) NOT NULL,
    dataset_id VARCHAR(255) NOT NULL,
    output_dataset_id TEXT NOT NULL DEFAULT '',
    workspace_id VARCHAR(255) NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    fired_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    matched_conditions JSONB NOT NULL,
    delivered_to JSONB NOT NULL DEFAULT '[]'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_alert_events_rule ON alert_events(alert_rule_id);
CREATE INDEX IF NOT EXISTS idx_alert_events_fired ON alert_events(fired_at);
CREATE INDEX IF NOT EXISTS idx_alert_events_workspace ON alert_events(workspace_id);
CREATE INDEX IF NOT EXISTS idx_alert_events_cooldown ON alert_events(alert_rule_id, workspace_id, fired_at DESC);

RESET ROLE;

-- migrate:down
SET ROLE alerts_user;
SET search_path TO alerts;

DROP TABLE IF EXISTS alert_events;
DROP TABLE IF EXISTS subscriptions;
DROP TABLE IF EXISTS alert_rules;

RESET ROLE;
