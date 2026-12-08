-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Rename tables (skip if target already exists — idempotent for clusters
-- that previously ran this migration via the psql-based system)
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

-- Rename indexes (skip if target already exists)
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_chat_sessions_workspace')
       AND NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_sessions_workspace')
    THEN ALTER INDEX idx_chat_sessions_workspace RENAME TO idx_sessions_workspace; END IF;
    IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_chat_sessions_updated')
       AND NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_sessions_updated')
    THEN ALTER INDEX idx_chat_sessions_updated RENAME TO idx_sessions_updated; END IF;
    IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_chat_messages_chat')
       AND NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_messages_chat')
    THEN ALTER INDEX idx_chat_messages_chat RENAME TO idx_messages_chat; END IF;
    IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_chat_messages_parent')
       AND NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'idx_messages_parent')
    THEN ALTER INDEX idx_chat_messages_parent RENAME TO idx_messages_parent; END IF;
END $$;

-- Rename triggers (skip if already renamed or trigger is on the wrong table)
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_trigger t JOIN pg_class c ON t.tgrelid = c.oid
        JOIN pg_namespace n ON c.relnamespace = n.oid
        WHERE t.tgname = 'chat_sessions_updated_at' AND n.nspname = 'entmoot' AND c.relname = 'sessions'
    ) AND NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'sessions_updated_at')
    THEN
        ALTER TRIGGER chat_sessions_updated_at ON sessions RENAME TO sessions_updated_at;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_trigger t JOIN pg_class c ON t.tgrelid = c.oid
        JOIN pg_namespace n ON c.relnamespace = n.oid
        WHERE t.tgname = 'chat_messages_updated_at' AND n.nspname = 'entmoot' AND c.relname = 'messages'
    ) AND NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'messages_updated_at')
    THEN
        ALTER TRIGGER chat_messages_updated_at ON messages RENAME TO messages_updated_at;
    END IF;
END $$;

-- Rename replan_count to iteration_count (skip if already renamed)
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'entmoot' AND table_name = 'execution_records' AND column_name = 'replan_count'
    ) THEN
        ALTER TABLE execution_records RENAME COLUMN replan_count TO iteration_count;
    END IF;
END $$;

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

ALTER TABLE IF EXISTS sessions RENAME TO chat_sessions;
ALTER TABLE IF EXISTS messages RENAME TO chat_messages;

ALTER INDEX IF EXISTS idx_sessions_workspace RENAME TO idx_chat_sessions_workspace;
ALTER INDEX IF EXISTS idx_sessions_updated RENAME TO idx_chat_sessions_updated;
ALTER INDEX IF EXISTS idx_messages_chat RENAME TO idx_chat_messages_chat;
ALTER INDEX IF EXISTS idx_messages_parent RENAME TO idx_chat_messages_parent;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'sessions_updated_at') THEN
        ALTER TRIGGER sessions_updated_at ON chat_sessions RENAME TO chat_sessions_updated_at;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'messages_updated_at') THEN
        ALTER TRIGGER messages_updated_at ON chat_messages RENAME TO chat_messages_updated_at;
    END IF;
END $$;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'entmoot' AND table_name = 'execution_records' AND column_name = 'iteration_count'
    ) THEN
        ALTER TABLE execution_records RENAME COLUMN iteration_count TO replan_count;
    END IF;
END $$;

RESET ROLE;
