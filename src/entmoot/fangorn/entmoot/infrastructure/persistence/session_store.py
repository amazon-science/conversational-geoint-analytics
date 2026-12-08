"""PostgreSQL session store for sessions and messages.

Implements ISessionStore protocol. Uses a simplified schema with parts
stored as a JSONB array on the messages table, avoiding the complex
normalized type-specific part tables from the original fangorn-api
implementation.

The tables are defined only by dbmate migrations (``baseline_entmoot``);
``initialize()`` asserts they exist and never creates them.
"""

from datetime import UTC, datetime
from typing import Any

import asyncpg

from fangorn.entmoot.domain.models.chat import ChatSession, Message
from fangorn.heartwood.db import assert_tables_exist
from fangorn.heartwood.logging import logger

#: Tables this store reads and writes; created only by dbmate migrations.
REQUIRED_TABLES = ("entmoot.sessions", "entmoot.messages")


class PostgresSessionStore:
    """PostgreSQL-backed storage for chat sessions and messages.

    Schema uses two tables:
    - sessions: session metadata, workspace scoping
    - messages: messages with parts as JSONB array
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Create the store (no I/O until ``initialize()``).

        Args:
            pool: The process's shared entmoot pool (``search_path=entmoot``).
                The entrypoint that built it owns its lifecycle.
        """
        self._pool = pool

    async def initialize(self) -> None:
        """Assert the schema is migrated.

        ``sessions`` and ``messages`` are owned by dbmate migrations; this
        store never creates them.

        Raises:
            SchemaNotMigratedError: If a required table is missing.
        """
        async with self._pool.acquire() as conn:
            await assert_tables_exist(
                conn, REQUIRED_TABLES, owner="PostgresSessionStore"
            )
        logger.info("PostgresSessionStore initialized")

    def _pool_or_raise(self) -> asyncpg.Pool:
        return self._pool

    async def create_chat(self, session: ChatSession) -> ChatSession:
        """Create a new chat session."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO sessions
                    (chat_id, user_id, workspace_id, title, status, metadata, usage,
                     created_at, updated_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                """,
                session.chat_id,
                session.user_id,
                session.workspace_id,
                session.title,
                session.status,
                session.metadata,
                session.usage,
                session.created_at,
                session.updated_at,
            )
        return session

    async def ensure_session(
        self, chat_id: str, user_id: str, workspace_id: str, title: str = "New Chat"
    ) -> None:
        """Ensure a chat session exists, creating it if needed."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO sessions
                    (chat_id, user_id, workspace_id, title, status, metadata, usage)
                VALUES ($1, $2, $3, $4, 'active', '{}', '{}')
                ON CONFLICT (chat_id) DO NOTHING
                """,
                chat_id,
                user_id,
                workspace_id,
                title,
            )

    async def get_chat(
        self, chat_id: str, *, user_id: str, workspace_id: str
    ) -> ChatSession | None:
        """Get a chat session its owner holds in this workspace, or None."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM sessions
                WHERE chat_id = $1 AND user_id = $2 AND workspace_id = $3
                  AND status != 'deleted'
                """,
                chat_id,
                user_id,
                workspace_id,
            )
        if not row:
            return None
        return self._row_to_session(row)

    async def claim_chat(
        self, chat_id: str, *, user_id: str, workspace_id: str, title: str
    ) -> bool:
        """Claim ``chat_id`` for the caller if no session has it; whether it's theirs.

        The insert settles who holds the id before the owner is read, so of two
        first turns on one new id only the one whose insert lands owns the chat.
        """
        await self.ensure_session(chat_id, user_id, workspace_id, title=title)
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            return await conn.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1 FROM sessions
                    WHERE chat_id = $1 AND user_id = $2 AND workspace_id = $3
                )
                """,
                chat_id,
                user_id,
                workspace_id,
            )

    async def list_chats(
        self,
        user_id: str,
        workspace_id: str | None = None,
        status: str = "active",
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChatSession]:
        """List chat sessions for a user."""
        pool = self._pool_or_raise()

        if workspace_id:
            query = """
                SELECT * FROM sessions
                WHERE user_id = $1 AND workspace_id = $2 AND status = $3
                ORDER BY updated_at DESC
                LIMIT $4 OFFSET $5
            """
            params = (user_id, workspace_id, status, limit, offset)
        else:
            query = """
                SELECT * FROM sessions
                WHERE user_id = $1 AND status = $2
                ORDER BY updated_at DESC
                LIMIT $3 OFFSET $4
            """
            params = (user_id, status, limit, offset)

        async with pool.acquire() as conn:
            rows = await conn.fetch(query, *params)

        return [self._row_to_session(row) for row in rows]

    async def update_chat(
        self,
        chat_id: str,
        updates: dict[str, Any],
        *,
        user_id: str,
        workspace_id: str,
    ) -> ChatSession | None:
        """Update fields of a chat its owner holds in this workspace."""
        pool = self._pool_or_raise()
        allowed = {"title", "status", "metadata", "usage"}
        filtered = {k: v for k, v in updates.items() if k in allowed}
        if not filtered:
            return await self.get_chat(
                chat_id, user_id=user_id, workspace_id=workspace_id
            )

        set_clauses = []
        params: list[Any] = []
        for i, (key, value) in enumerate(filtered.items(), start=1):
            set_clauses.append(f"{key} = ${i}")
            params.append(value)

        set_clauses.append(f"updated_at = ${len(params) + 1}")
        params.append(datetime.now(UTC))
        chat = len(params) + 1
        params.extend((chat_id, user_id, workspace_id))

        query = f"""
            UPDATE sessions
            SET {", ".join(set_clauses)}
            WHERE chat_id = ${chat} AND user_id = ${chat + 1}
              AND workspace_id = ${chat + 2}
            RETURNING *
        """  # nosec B608 -- field names from hardcoded whitelist, values are parameterized
        async with pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            row = await conn.fetchrow(query, *params)

        return self._row_to_session(row) if row else None

    async def delete_chat(
        self, chat_id: str, *, user_id: str, workspace_id: str
    ) -> bool:
        """Soft-delete a chat its owner holds in this workspace."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE sessions SET status = 'deleted', updated_at = NOW()
                WHERE chat_id = $1 AND user_id = $2 AND workspace_id = $3
                  AND status != 'deleted'
                """,
                chat_id,
                user_id,
                workspace_id,
            )
        return result == "UPDATE 1"

    async def create_message(self, message: Message) -> Message:
        """Create a message with parts stored as JSONB.

        Also bumps the parent session's ``updated_at`` so the chat
        reorders to the top of the list view (which sorts by
        ``updated_at DESC``).
        """
        pool = self._pool_or_raise()
        parts = [p.model_dump(mode="json") for p in message.parts]
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """
                INSERT INTO messages
                    (message_id, chat_id, parent_id, kind, status, model_name,
                     usage, metadata, parts, timestamp)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                ON CONFLICT (message_id) DO NOTHING
                """,
                message.message_id,
                message.chat_id,
                message.parent_id,
                message.kind,
                message.status,
                message.model_name,
                message.usage,
                message.metadata,
                parts,
                message.timestamp,
            )
            await conn.execute(
                "UPDATE sessions SET updated_at = NOW() WHERE chat_id = $1",
                message.chat_id,
            )
        return message

    async def save_message(self, message: Message) -> Message:
        """Update a message and its parts (for response completion)."""
        pool = self._pool_or_raise()
        parts = [p.model_dump(mode="json") for p in message.parts]
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE messages
                SET status = $2, model_name = $3, usage = $4, metadata = $5,
                    parts = $6, updated_at = NOW()
                WHERE message_id = $1
                """,
                message.message_id,
                message.status,
                message.model_name,
                message.usage,
                message.metadata,  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                parts,  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            )
        return message

    async def get_session_messages(
        self, chat_id: str, sort_order: str = "asc"
    ) -> list[Message]:
        """Get all messages for a chat session."""
        pool = self._pool_or_raise()
        order = "ASC" if sort_order == "asc" else "DESC"
        async with pool.acquire() as conn:
            rows = await conn.fetch(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                f"""
                SELECT * FROM messages
                WHERE chat_id = $1
                ORDER BY timestamp {order}
                """,  # nosec B608 -- order is hardcoded "ASC"/"DESC", not user input
                chat_id,
            )
        return [self._row_to_message(row) for row in rows]

    async def get_scoped_request_message(
        self,
        message_id: str,
        *,
        chat_id: str,
        user_id: str,
        workspace_id: str,
    ) -> Message | None:
        """Fetch a request message with ownership validated through its session.

        Joins the message to its session so the caller cannot reference a
        message from another chat, workspace, or principal by guessing IDs
        (used by regenerate to prove the resubmitted request ID is theirs).

        Args:
            message_id: The message to look up.
            chat_id: Chat the caller claims the message belongs to.
            user_id: Authenticated principal that must own the session.
            workspace_id: Workspace the session must belong to.

        Returns:
            The message when every scope check passes and the message is a
            request message in a non-deleted session; otherwise None.
        """
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT m.* FROM messages m
                INNER JOIN sessions s ON s.chat_id = m.chat_id
                WHERE m.message_id = $1
                  AND m.chat_id = $2
                  AND m.kind = 'request'
                  AND s.user_id = $3
                  AND s.workspace_id = $4
                  AND s.status != 'deleted'
                """,
                message_id,
                chat_id,
                user_id,
                workspace_id,
            )
        if not row:
            return None
        return self._row_to_message(row)

    async def get_conversation_path(
        self, chat_id: str, message_id: str
    ) -> list[Message]:
        """Get conversation path from root to a specific message."""
        pool = self._pool_or_raise()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                WITH RECURSIVE path AS (
                    SELECT * FROM messages
                    WHERE chat_id = $1 AND message_id = $2
                    UNION ALL
                    SELECT m.* FROM messages m
                    INNER JOIN path p ON m.message_id = p.parent_id
                    WHERE m.chat_id = $1
                )
                SELECT * FROM path ORDER BY timestamp ASC
                """,
                chat_id,
                message_id,
            )
        return [self._row_to_message(row) for row in rows]

    @staticmethod
    def _row_to_session(row: asyncpg.Record) -> ChatSession:
        return ChatSession(
            chat_id=row["chat_id"],
            user_id=row["user_id"],
            workspace_id=row["workspace_id"],
            title=row["title"],
            status=row["status"],
            metadata=row["metadata"],
            usage=row["usage"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_message(row: asyncpg.Record) -> Message:
        return Message(
            message_id=row["message_id"],
            chat_id=row["chat_id"],
            parent_id=row["parent_id"],
            kind=row["kind"],
            status=row["status"],
            model_name=row["model_name"] or "",
            usage=row["usage"],
            metadata=row["metadata"],
            parts=row["parts"],  # Pydantic will validate via discriminator
            timestamp=row["timestamp"],
        )
