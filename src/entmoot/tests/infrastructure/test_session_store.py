"""Tests for PostgresSessionStore.

Validates CRUD operations, update allowlisting, row mapping,
the dbmate-only schema contract (no runtime DDL), and soft-delete semantics.
Uses mock asyncpg pool/connections — no live database required.
"""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.domain.models.chat import (
    ChatSession,
    Message,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.heartwood.db import SchemaNotMigratedError

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _FakeTransactionContext:
    """Mimics asyncpg conn.transaction() async context manager."""

    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *args: object) -> None:
        return None


@pytest.fixture
def mock_conn() -> AsyncMock:
    """Mock asyncpg connection with execute/fetch/fetchrow/transaction."""
    conn = AsyncMock()
    conn.execute = AsyncMock(return_value="UPDATE 1")
    conn.fetch = AsyncMock(return_value=[])
    conn.fetchrow = AsyncMock(return_value=None)
    # Note: transaction() is sync (returns a context manager), not awaitable
    conn.transaction = MagicMock(return_value=_FakeTransactionContext())
    return conn


class _FakeAcquireContext:
    """Mimics asyncpg pool.acquire() async context manager."""

    def __init__(self, conn: AsyncMock) -> None:
        self._conn = conn

    async def __aenter__(self) -> AsyncMock:
        return self._conn

    async def __aexit__(self, *args: object) -> None:
        pass


@pytest.fixture
def initialized_store(mock_conn: AsyncMock) -> PostgresSessionStore:
    """Store with a mocked pool ready for use."""
    mock_pool = MagicMock()
    mock_pool.acquire.return_value = _FakeAcquireContext(mock_conn)
    mock_pool.close = AsyncMock()
    return PostgresSessionStore(pool=mock_pool)


@pytest.fixture
def sample_session() -> ChatSession:
    """A representative chat session."""
    return ChatSession(
        chat_id="test_chat_abc123456",
        user_id="user-1",
        workspace_id="ws-1",
        title="Test Chat",
        status="active",
        metadata={"agent": "analyst"},
        usage={"input_tokens": 100},
        created_at=datetime(2026, 4, 1, tzinfo=UTC),
        updated_at=datetime(2026, 4, 1, tzinfo=UTC),
    )


@pytest.fixture
def sample_message() -> Message:
    """A representative message with mixed part types."""
    return Message(
        message_id="msg_abc1234567890ab",
        chat_id="test_chat_abc123456",
        parent_id=None,
        kind="request",
        status="complete",
        model_name="",
        usage={},
        metadata={},
        parts=[TextPart(content="Hello, what data do we have?")],
        timestamp=datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC),
    )


@pytest.fixture
def sample_response_message() -> Message:
    """A response message with tool call and return parts."""
    return Message(
        message_id="msg_resp_567890abcdefg",
        chat_id="test_chat_abc123456",
        parent_id="msg_abc1234567890ab",
        kind="response",
        status="complete",
        model_name="us.anthropic.claude-sonnet-4-6",
        usage={"input_tokens": 50, "output_tokens": 200},
        metadata={},
        parts=[
            ToolCallPart(
                tool_name="search_datasets",
                tool_args={"query": "satellite imagery"},
                tool_id="tc_123",
            ),
            ToolReturnPart(
                tool_name="search_datasets",
                tool_id="tc_123",
                result={"datasets": ["SAR-001"]},
            ),
            TextPart(content="I found one SAR dataset."),
        ],
        timestamp=datetime(2026, 4, 1, 12, 0, 1, tzinfo=UTC),
    )


# ---------------------------------------------------------------------------
# Uninitialized guard
# ---------------------------------------------------------------------------


class TestSharedPool:
    """The store runs on the pool it is given and never owns its lifecycle."""

    @pytest.mark.asyncio
    async def test_queries_run_on_the_injected_pool(
        self, initialized_store: PostgresSessionStore, mock_conn: AsyncMock
    ) -> None:
        await initialized_store.get_chat(
            "any-id", user_id="user-1", workspace_id="ws-1"
        )

        mock_conn.fetchrow.assert_awaited_once()

    def test_store_cannot_close_the_shared_pool(
        self, initialized_store: PostgresSessionStore
    ) -> None:
        assert not hasattr(initialized_store, "close")


# ---------------------------------------------------------------------------
# Initialization: schema is dbmate-owned, never created at runtime
# ---------------------------------------------------------------------------


def _executed_sql(conn: AsyncMock) -> list[str]:
    """Every SQL string the store sent over ``conn``, whatever the method."""
    calls = (
        conn.execute.call_args_list
        + conn.fetch.call_args_list
        + conn.fetchrow.call_args_list
        + conn.fetchval.call_args_list
    )
    return [c.args[0] for c in calls if c.args]


class TestInitialize:
    """initialize() asserts the schema on the shared pool; it issues no DDL."""

    @staticmethod
    def _make_init_mocks(missing: list[str] | None = None) -> tuple:
        conn = AsyncMock()
        conn.fetch = AsyncMock(return_value=[{"name": n} for n in missing or []])
        pool = MagicMock()
        pool.acquire.return_value = _FakeAcquireContext(conn)
        pool.close = AsyncMock()
        return PostgresSessionStore(pool=pool), conn, pool

    @pytest.mark.asyncio
    async def test_issues_no_ddl(self) -> None:
        store, conn, _ = self._make_init_mocks()

        await store.initialize()

        statements = _executed_sql(conn)
        assert statements, "initialize() should assert the schema"
        for sql in statements:
            assert "CREATE TABLE" not in sql.upper()
            assert "CREATE INDEX" not in sql.upper()

    @pytest.mark.asyncio
    async def test_checks_sessions_and_messages_exist(self) -> None:
        store, conn, _ = self._make_init_mocks()

        await store.initialize()

        sql, names = conn.fetch.call_args.args
        assert "to_regclass" in sql
        assert set(names) == {"entmoot.sessions", "entmoot.messages"}

    @pytest.mark.asyncio
    async def test_does_not_create_a_pool(self) -> None:
        store, _, _ = self._make_init_mocks()

        with patch("asyncpg.create_pool") as create_pool:
            await store.initialize()

        create_pool.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_schema_fails_startup_and_leaves_pool_open(self) -> None:
        """The entrypoint owns the shared pool; a failed check must not close it."""
        store, _, pool = self._make_init_mocks(missing=["entmoot.messages"])

        with pytest.raises(SchemaNotMigratedError, match="entmoot.messages") as exc:
            await store.initialize()

        assert "make db-migrate" in str(exc.value)
        pool.close.assert_not_awaited()


# ---------------------------------------------------------------------------
# dbmate migration defines the tables the store relies on
# ---------------------------------------------------------------------------


class TestSchemaAlignment:
    """The dbmate migration (the only schema owner) defines the store's tables."""

    @staticmethod
    def _read_migration() -> str:
        """Read the authoritative baseline Entmoot migration."""
        sql_path = (
            Path(__file__).resolve().parents[4]
            / "packages"
            / "infrastructure"
            / "helm"
            / "fangorn"
            / "db"
            / "migrations"
            / "20250526000003_baseline_entmoot.sql"
        )
        return sql_path.read_text()

    def test_migration_defines_sessions(self) -> None:
        sql = self._read_migration()
        assert "CREATE TABLE IF NOT EXISTS sessions" in sql

    def test_migration_defines_messages(self) -> None:
        sql = self._read_migration()
        assert "CREATE TABLE IF NOT EXISTS messages" in sql

    def test_migration_has_sessions_indexes(self) -> None:
        sql = self._read_migration()
        assert "idx_sessions_workspace" in sql
        assert "idx_sessions_updated" in sql

    def test_migration_has_messages_indexes(self) -> None:
        sql = self._read_migration()
        assert "idx_messages_chat" in sql
        assert "idx_messages_parent" in sql

    def test_migration_has_updated_at_triggers(self) -> None:
        sql = self._read_migration()
        assert "sessions_updated_at" in sql
        assert "messages_updated_at" in sql

    def test_migration_messages_reference_sessions(self) -> None:
        sql = self._read_migration()
        assert "REFERENCES sessions(chat_id)" in sql

    def test_migration_cascade_delete(self) -> None:
        sql = self._read_migration()
        assert "ON DELETE CASCADE" in sql

    def test_migration_columns_match_runtime(self) -> None:
        """Migration columns should match what PostgresSessionStore expects."""
        sql = self._read_migration()
        # sessions columns used by _row_to_session
        for col in [
            "chat_id",
            "user_id",
            "workspace_id",
            "title",
            "status",
            "metadata",
            "usage",
            "created_at",
            "updated_at",
        ]:
            assert col in sql, f"Missing column {col} in sessions migration"

        # messages columns used by _row_to_message
        for col in [
            "message_id",
            "chat_id",
            "parent_id",
            "kind",
            "status",
            "model_name",
            "usage",
            "metadata",
            "parts",
            "timestamp",
            "created_at",
            "updated_at",
        ]:
            assert col in sql, f"Missing column {col} in messages migration"


# ---------------------------------------------------------------------------
# CRUD operations
# ---------------------------------------------------------------------------


class TestCreateChat:
    """Verify create_chat passes correct parameters."""

    @pytest.mark.asyncio
    async def test_inserts_session(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_session: ChatSession,
    ) -> None:
        result = await initialized_store.create_chat(sample_session)
        assert result.chat_id == sample_session.chat_id

        mock_conn.execute.assert_called_once()
        sql = mock_conn.execute.call_args[0][0]
        assert "INSERT INTO sessions" in sql
        # Verify all positional params passed
        args = mock_conn.execute.call_args[0][1:]
        assert args[0] == sample_session.chat_id
        assert args[1] == sample_session.user_id
        assert args[2] == sample_session.workspace_id

    @pytest.mark.asyncio
    async def test_binds_metadata_as_a_dict(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_session: ChatSession,
    ) -> None:
        await initialized_store.create_chat(sample_session)
        args = mock_conn.execute.call_args[0]
        # metadata is the 6th positional param ($6); the pool's codec encodes it.
        assert args[6] == {"agent": "analyst"}


class TestGetChat:
    """Verify get_chat handles found and not-found cases."""

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        mock_conn.fetchrow.return_value = None
        result = await initialized_store.get_chat(
            "nonexistent", user_id="user-1", workspace_id="ws-1"
        )
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_session_when_found(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        mock_conn.fetchrow.return_value = {
            "chat_id": "abc",
            "user_id": "user-1",
            "workspace_id": "ws-1",
            "title": "Found",
            "status": "active",
            "metadata": {},
            "usage": {},
            "created_at": datetime(2026, 4, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 4, 1, tzinfo=UTC),
        }
        result = await initialized_store.get_chat(
            "abc", user_id="user-1", workspace_id="ws-1"
        )
        assert result is not None
        assert result.chat_id == "abc"
        assert result.title == "Found"

    @pytest.mark.asyncio
    async def test_excludes_deleted(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        await initialized_store.get_chat("any", user_id="user-1", workspace_id="ws-1")
        sql = mock_conn.fetchrow.call_args[0][0]
        assert "status != 'deleted'" in sql


class TestListChats:
    """Verify list_chats query variants."""

    @pytest.mark.asyncio
    async def test_with_workspace_filter(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        await initialized_store.list_chats("user-1", workspace_id="ws-1")
        sql = mock_conn.fetch.call_args[0][0]
        assert "workspace_id" in sql
        args = mock_conn.fetch.call_args[0][1:]
        assert "ws-1" in args

    @pytest.mark.asyncio
    async def test_without_workspace_filter(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        await initialized_store.list_chats("user-1")
        sql = mock_conn.fetch.call_args[0][0]
        assert "ORDER BY updated_at DESC" in sql


class TestUpdateChat:
    """Verify update_chat allowlisting and parameter building."""

    @pytest.mark.asyncio
    async def test_filters_disallowed_fields(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        """Fields outside the allowlist should be silently dropped."""
        mock_conn.fetchrow.return_value = {
            "chat_id": "abc",
            "user_id": "user-1",
            "workspace_id": "ws-1",
            "title": "Updated",
            "status": "active",
            "metadata": {},
            "usage": {},
            "created_at": datetime(2026, 4, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 4, 1, tzinfo=UTC),
        }
        await initialized_store.update_chat(
            "abc",
            {"title": "Updated", "chat_id": "hack", "user_id": "evil"},
            user_id="user-1",
            workspace_id="ws-1",
        )
        sql = mock_conn.fetchrow.call_args[0][0]
        assert "title" in sql
        assert "chat_id = " not in sql.split("WHERE")[0]
        assert "user_id = " not in sql.split("WHERE")[0]

    @pytest.mark.asyncio
    async def test_no_op_returns_existing(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        """If all fields are disallowed, should call get_chat instead."""
        mock_conn.fetchrow.return_value = {
            "chat_id": "abc",
            "user_id": "user-1",
            "workspace_id": "ws-1",
            "title": "Existing",
            "status": "active",
            "metadata": {},
            "usage": {},
            "created_at": datetime(2026, 4, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 4, 1, tzinfo=UTC),
        }
        result = await initialized_store.update_chat(
            "abc", {"bad_field": "x"}, user_id="user-1", workspace_id="ws-1"
        )
        assert result is not None
        sql = mock_conn.fetchrow.call_args[0][0]
        # Should be a SELECT (get_chat), not an UPDATE
        assert "SELECT" in sql


class TestDeleteChat:
    """Verify soft-delete semantics."""

    @pytest.mark.asyncio
    async def test_soft_deletes(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        mock_conn.execute.return_value = "UPDATE 1"
        result = await initialized_store.delete_chat(
            "abc", user_id="user-1", workspace_id="ws-1"
        )
        assert result is True
        sql = mock_conn.execute.call_args[0][0]
        assert "status = 'deleted'" in sql
        assert "status != 'deleted'" in sql  # guard clause

    @pytest.mark.asyncio
    async def test_returns_false_when_not_found(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        mock_conn.execute.return_value = "UPDATE 0"
        result = await initialized_store.delete_chat(
            "nonexistent", user_id="user-1", workspace_id="ws-1"
        )
        assert result is False


# ---------------------------------------------------------------------------
# Message operations
# ---------------------------------------------------------------------------


class TestCreateMessage:
    """Verify message creation with JSONB parts serialization."""

    @pytest.mark.asyncio
    async def test_inserts_message(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_message: Message,
    ) -> None:
        result = await initialized_store.create_message(sample_message)
        assert result.message_id == sample_message.message_id
        # First execute is the INSERT; second is the parent-session updated_at bump.
        insert_sql = mock_conn.execute.call_args_list[0][0][0]
        bump_sql = mock_conn.execute.call_args_list[1][0][0]
        assert "INSERT INTO messages" in insert_sql
        assert "UPDATE sessions" in bump_sql and "updated_at = NOW()" in bump_sql

    @pytest.mark.asyncio
    async def test_insert_is_idempotent_on_message_id(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_message: Message,
    ) -> None:
        """A re-flush of the same message_id must be a no-op, not a crash.

        Defense-in-depth for the duplicate-execution incident: two workers
        that both reached the terminal flush would collide on messages_pkey.
        The primary fix (ownership lease) stops the double-run, but the write
        must also be idempotent so a legitimate retry — or any residual
        double-flush — degrades to a no-op instead of a hard error that drops
        the artifact->message link.
        """
        await initialized_store.create_message(sample_message)
        insert_sql = mock_conn.execute.call_args_list[0][0][0]
        assert "ON CONFLICT (message_id) DO NOTHING" in insert_sql

    @pytest.mark.asyncio
    async def test_serializes_parts_as_jsonb(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_response_message: Message,
    ) -> None:
        await initialized_store.create_message(sample_response_message)
        # Parts live on the INSERT (first call); the second call bumps updated_at.
        insert_args = mock_conn.execute.call_args_list[0][0]
        # parts is the 9th positional param ($9)
        parts = insert_args[9]
        assert isinstance(parts, list)
        assert len(parts) == 3
        assert parts[0]["part_kind"] == "tool-call"
        assert parts[1]["part_kind"] == "tool-return"
        assert parts[2]["part_kind"] == "text"

    @pytest.mark.asyncio
    async def test_bumps_only_parent_session_updated_at(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_message: Message,
    ) -> None:
        """The updated_at bump must target the parent chat_id only — never
        all sessions. This is what makes the chat list reorder correctly
        (the active chat floats to the top, others stay put)."""
        await initialized_store.create_message(sample_message)
        bump_call = mock_conn.execute.call_args_list[1]
        bump_sql = bump_call[0][0]
        bump_chat_id = bump_call[0][1]
        assert "WHERE chat_id = $1" in bump_sql
        assert bump_chat_id == sample_message.chat_id

    @pytest.mark.asyncio
    async def test_insert_and_bump_run_in_one_transaction(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_message: Message,
    ) -> None:
        """The message INSERT and updated_at bump must be atomic — if the
        bump fails, the message must not be persisted with a stale
        timestamp. Asserts conn.transaction() is opened around both
        statements."""
        await initialized_store.create_message(sample_message)
        mock_conn.transaction.assert_called_once()
        # Both execute calls happen inside the same transaction.
        assert mock_conn.execute.await_count == 2


class TestSaveMessage:
    """Verify message update (response completion)."""

    @pytest.mark.asyncio
    async def test_updates_message_fields(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
        sample_response_message: Message,
    ) -> None:
        await initialized_store.save_message(sample_response_message)
        sql = mock_conn.execute.call_args[0][0]
        assert "UPDATE messages" in sql
        assert "status = $2" in sql
        assert "parts = $6" in sql


class TestGetSessionMessages:
    """Verify message retrieval and ordering."""

    @pytest.mark.asyncio
    async def test_orders_ascending_by_default(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        await initialized_store.get_session_messages("chat-1")
        sql = mock_conn.fetch.call_args[0][0]
        assert "ORDER BY timestamp ASC" in sql

    @pytest.mark.asyncio
    async def test_orders_descending_when_requested(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        await initialized_store.get_session_messages("chat-1", sort_order="desc")
        sql = mock_conn.fetch.call_args[0][0]
        assert "ORDER BY timestamp DESC" in sql


class TestGetConversationPath:
    """Verify recursive CTE for conversation threading."""

    @pytest.mark.asyncio
    async def test_uses_recursive_cte(
        self,
        initialized_store: PostgresSessionStore,
        mock_conn: AsyncMock,
    ) -> None:
        await initialized_store.get_conversation_path("chat-1", "msg-leaf")
        sql = mock_conn.fetch.call_args[0][0]
        assert "WITH RECURSIVE" in sql
        assert "parent_id" in sql


# ---------------------------------------------------------------------------
# Row mapping
# ---------------------------------------------------------------------------


class TestRowMapping:
    """Verify _row_to_session and _row_to_message handle JSONB correctly."""

    def test_row_to_session_handles_dict_metadata(self) -> None:
        row = MagicMock()
        row.__getitem__ = lambda _, k: {
            "chat_id": "c1",
            "user_id": "u1",
            "workspace_id": "ws1",
            "title": "T",
            "status": "active",
            "metadata": {"key": "val"},
            "usage": {"tokens": 42},
            "created_at": datetime(2026, 4, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 4, 1, tzinfo=UTC),
        }[k]

        session = PostgresSessionStore._row_to_session(row)
        assert session.metadata == {"key": "val"}
        assert session.usage == {"tokens": 42}

    def test_row_to_message_parses_parts(self) -> None:
        parts = [{"part_kind": "text", "content": "hello", "metadata": {}}]
        row = MagicMock()
        row.__getitem__ = lambda _, k: {
            "message_id": "m1",
            "chat_id": "c1",
            "parent_id": None,
            "kind": "request",
            "status": "complete",
            "model_name": "",
            "usage": {},
            "metadata": {},
            "parts": parts,
            "timestamp": datetime(2026, 4, 1, tzinfo=UTC),
        }[k]

        message = PostgresSessionStore._row_to_message(row)
        assert len(message.parts) == 1
        assert message.parts[0].content == "hello"

    def test_row_to_message_handles_null_model_name(self) -> None:
        row = MagicMock()
        row.__getitem__ = lambda _, k: {
            "message_id": "m1",
            "chat_id": "c1",
            "parent_id": None,
            "kind": "request",
            "status": "complete",
            "model_name": None,
            "usage": {},
            "metadata": {},
            "parts": [],
            "timestamp": datetime(2026, 4, 1, tzinfo=UTC),
        }[k]

        message = PostgresSessionStore._row_to_message(row)
        assert message.model_name == ""


# ---------------------------------------------------------------------------
# Ownership: a chat is read, changed and claimed only by its owner, in its
# workspace. The predicate lives in the SQL; these pin its text and binds.
# Known gaps (only a database decides them; no suite covers them): that an
# ``ON CONFLICT DO NOTHING`` insert settles two concurrent first claims on one
# id, and that ``status != 'deleted'`` hides a soft-deleted chat from its owner.
# ---------------------------------------------------------------------------


def _owner_sql(sql: str) -> str:
    return " ".join(sql.split())


class TestOwnerScopedQueries:
    @pytest.mark.asyncio
    async def test_get_chat_binds_the_owner_and_workspace(
        self, initialized_store: PostgresSessionStore, mock_conn: AsyncMock
    ) -> None:
        mock_conn.fetchrow.return_value = None

        await initialized_store.get_chat("c1", user_id="user-1", workspace_id="ws-1")

        sql, *binds = mock_conn.fetchrow.call_args.args
        assert "chat_id = $1 AND user_id = $2 AND workspace_id = $3" in _owner_sql(sql)
        assert binds == ["c1", "user-1", "ws-1"]

    @pytest.mark.asyncio
    async def test_delete_chat_binds_the_owner_and_workspace(
        self, initialized_store: PostgresSessionStore, mock_conn: AsyncMock
    ) -> None:
        mock_conn.execute.return_value = "UPDATE 0"

        deleted = await initialized_store.delete_chat(
            "c1", user_id="user-2", workspace_id="ws-1"
        )

        sql, *binds = mock_conn.execute.call_args.args
        assert "chat_id = $1 AND user_id = $2 AND workspace_id = $3" in _owner_sql(sql)
        assert binds == ["c1", "user-2", "ws-1"]
        # Another user's chat updates no row, so it reads as missing.
        assert deleted is False

    @pytest.mark.asyncio
    async def test_update_chat_binds_the_owner_after_the_fields(
        self, initialized_store: PostgresSessionStore, mock_conn: AsyncMock
    ) -> None:
        mock_conn.fetchrow.return_value = None

        result = await initialized_store.update_chat(
            "c1", {"title": "Renamed"}, user_id="user-2", workspace_id="ws-1"
        )

        sql, *binds = mock_conn.fetchrow.call_args.args
        # $1 title, $2 updated_at, then the chat, its owner and its workspace.
        assert "WHERE chat_id = $3 AND user_id = $4 AND workspace_id = $5" in (
            _owner_sql(sql)
        )
        assert binds[0] == "Renamed"
        assert binds[2:] == ["c1", "user-2", "ws-1"]
        assert result is None

    @pytest.mark.asyncio
    async def test_claim_chat_reads_ownership_after_inserting(
        self, initialized_store: PostgresSessionStore, mock_conn: AsyncMock
    ) -> None:
        mock_conn.fetchval.return_value = False

        claimed = await initialized_store.claim_chat(
            "c1", user_id="user-2", workspace_id="ws-1", title="Taken"
        )

        insert_sql = _owner_sql(mock_conn.execute.call_args.args[0])
        check_sql, *binds = mock_conn.fetchval.call_args.args
        assert insert_sql.startswith("INSERT INTO sessions")
        assert "chat_id = $1 AND user_id = $2 AND workspace_id = $3" in (
            _owner_sql(check_sql)
        )
        assert binds == ["c1", "user-2", "ws-1"]
        assert claimed is False
