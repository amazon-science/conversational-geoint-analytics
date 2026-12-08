-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Auto-suspend backstop for cron-scheduled scripts.
--
-- A scheduled script that points at a renamed/removed tool or server fails on
-- every fire and, with nothing to stop it, re-runs on its cadence forever —
-- generating recurring 3am ErrorEvents and worker churn for a schedule whose
-- deadness is invisible. The worker now suspends such a schedule: a PERMANENT
-- failure (a referenced server/tool that no longer resolves — a 404, "not found
-- on server") suspends on the first fire, since no retry can succeed; a
-- TRANSIENT failure only after a configurable number of CONSECUTIVE failures.
--
-- * schedule_consecutive_failures — running count of consecutive failed
--   scheduled runs; reset to 0 by any successful run (see mark_run).
-- * schedule_suspended_at / schedule_suspend_reason — set when the backstop
--   trips. These make an AUTO-suspend distinguishable from a user disabling the
--   schedule (both leave schedule_enabled = FALSE), so the UI can surface "we
--   turned this off, and why" rather than a silent stop. NULL = not auto-
--   suspended.
ALTER TABLE scripts
    ADD COLUMN IF NOT EXISTS schedule_consecutive_failures INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS schedule_suspended_at TIMESTAMP WITH TIME ZONE,
    ADD COLUMN IF NOT EXISTS schedule_suspend_reason TEXT;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

ALTER TABLE scripts
    DROP COLUMN IF EXISTS schedule_suspend_reason,
    DROP COLUMN IF EXISTS schedule_suspended_at,
    DROP COLUMN IF EXISTS schedule_consecutive_failures;

RESET ROLE;
