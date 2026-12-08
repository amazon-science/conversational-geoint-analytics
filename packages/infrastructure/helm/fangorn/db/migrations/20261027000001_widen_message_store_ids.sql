-- migrate:up
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Widen the message store's id columns so scheduled runs persist.
--
-- A chat's id is its session_id, or the execution id when it has none. A
-- scheduled run's execution id is deterministic per cron window —
-- "sched-" + 32 hex chars, 38 in all (SchedulerService._execution_id) — and is
-- also its response message's id. Every other generator is a 21-char nanoid,
-- which is what the baseline sized these columns for, so each write for a
-- scheduled run raised "value too long" and none of its messages were stored.
--
-- WIDTH: VARCHAR(64), not TEXT. It is the width offloaded_payloads.session_id
-- already gives the same chat ids, it leaves 26 chars of headroom over the
-- widest generator, and it keeps a fixed bound the API validates session_id
-- against (STORABLE_ID_MAX_LENGTH) so an over-long caller id is rejected up
-- front instead of failing every persist. All four columns move together:
-- messages.chat_id is the FK to sessions.chat_id, and parent_id names a
-- message_id (a scheduled run's response is a follow-up turn's parent).
--
-- NO REWRITE: lengthening a varchar is binary-coercible, so PostgreSQL changes
-- only the catalog — no table rewrite, no index rebuild, and the FK is not
-- re-validated. The ACCESS EXCLUSIVE lock is held for milliseconds.
ALTER TABLE sessions
    ALTER COLUMN chat_id TYPE VARCHAR(64);

ALTER TABLE messages
    ALTER COLUMN message_id TYPE VARCHAR(64),
    ALTER COLUMN chat_id TYPE VARCHAR(64),
    ALTER COLUMN parent_id TYPE VARCHAR(64);

RESET ROLE;

-- migrate:down
SET ROLE entmoot_user;
SET search_path TO entmoot;

-- Narrowing would truncate-fail on any id the wider columns admitted. Refuse
-- with the count rather than let ALTER fail on the first row it meets; deleting
-- the rows instead would silently drop scheduled runs' history.
DO $$
DECLARE
    wide_sessions BIGINT;
    wide_messages BIGINT;
BEGIN
    SELECT count(*) INTO wide_sessions FROM sessions WHERE length(chat_id) > 21;
    SELECT count(*) INTO wide_messages FROM messages
     WHERE length(message_id) > 21
        OR length(chat_id) > 21
        OR length(parent_id) > 21;
    IF wide_sessions > 0 OR wide_messages > 0 THEN
        RAISE EXCEPTION
            '% sessions and % messages hold ids wider than 21 chars; '
            'delete or migrate them before rolling back',
            wide_sessions, wide_messages;
    END IF;
END $$;

ALTER TABLE messages
    ALTER COLUMN parent_id TYPE VARCHAR(21),
    ALTER COLUMN chat_id TYPE VARCHAR(21),
    ALTER COLUMN message_id TYPE VARCHAR(21);

ALTER TABLE sessions
    ALTER COLUMN chat_id TYPE VARCHAR(21);

RESET ROLE;
