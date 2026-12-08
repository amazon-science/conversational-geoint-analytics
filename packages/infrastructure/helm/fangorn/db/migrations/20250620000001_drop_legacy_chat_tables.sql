-- migrate:up
-- Drop the legacy ``chat_sessions`` / ``chat_messages`` tables for good.
--
-- ``20250526000007`` renamed these to ``sessions`` / ``messages``, but that
-- migration is seeded as already-applied on pre-existing clusters
-- (db-init-job back-fills versions 001-007), so its rename never runs there.
-- Such a cluster can therefore still carry the old tables. Two cases:
--   1. Only the legacy name exists  → rename it (preserve the data).
--   2. Both names exist             → the legacy table is a stale orphan;
--                                      the canonical ``sessions`` is live, so
--                                      drop the orphan.
-- ``messages`` is dropped before ``sessions`` because of the FK; the rename
-- branch keeps that ordering implicitly (sessions first, then messages).
SET ROLE entmoot_user;
SET search_path TO entmoot;

DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'entmoot' AND tablename = 'chat_sessions')
       AND NOT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'entmoot' AND tablename = 'sessions')
    THEN
        ALTER TABLE chat_sessions RENAME TO sessions;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'entmoot' AND tablename = 'chat_messages')
       AND NOT EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = 'entmoot' AND tablename = 'messages')
    THEN
        ALTER TABLE chat_messages RENAME TO messages;
    END IF;
END $$;

-- Anything still named ``chat_*`` at this point is a stale duplicate of the
-- canonical tables. Drop messages first (FK to sessions), then sessions.
DROP TABLE IF EXISTS chat_messages;
DROP TABLE IF EXISTS chat_sessions;

RESET ROLE;

-- migrate:down
-- Intentionally a no-op: the legacy tables held no data the canonical
-- ``sessions`` / ``messages`` tables don't already hold, and recreating empty
-- shells would only re-introduce the divergence this migration removes.
