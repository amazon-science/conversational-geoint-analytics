"""PostgreSQL adapter for ``IOffloadStorage``.

Backs the strands ``ContextOffloader`` with durable, cross-worker storage:
chat is stateless per-turn and workers are replicated, so an offload
reference minted on one worker must resolve on any other.

Key decisions:

- References are content-addressed (``pg:{session_id}:{sha256_16}``), making
  ``store`` idempotent across turn rebuilds and workers: same bytes, same
  reference, satisfied by ``ON CONFLICT DO NOTHING``.
- ``session_id`` scopes rows for retention but is NOT a foreign key —
  sessionless jobs scope by execution_id, which has no ``sessions`` row.
- The store runs on the process's shared entmoot pool, like the other entmoot
  stores; the entrypoint owns the pool's lifecycle. Retention is a follow-up:
  the session index makes cleanup a single indexed DELETE.

The schema is defined only by the dbmate migration
(``add_offloaded_payloads``). ``initialize()`` asserts the table exists and
fails startup with ``SchemaNotMigratedError`` when it does not; it never
creates it.
"""

import hashlib

import asyncpg

from fangorn.heartwood.db import assert_tables_exist
from fangorn.heartwood.logging import logger

# Reference format: "pg:{session_id}:{content_hash}". The prefix lets
# foreign references (e.g. stale "mem_*") fail fast with a clean KeyError.
_REF_PREFIX = "pg"

# 16 hex chars = 64 bits of SHA-256: collision-safe at any realistic
# per-session payload count, short enough for in-context stub text.
_HASH_LEN = 16

#: The table this store reads and writes; created only by its dbmate migration.
REQUIRED_TABLES = ("entmoot.offloaded_payloads",)


def _content_hash(content: bytes) -> str:
    """Return the truncated SHA-256 hex digest that keys a payload."""
    return hashlib.sha256(content).hexdigest()[:_HASH_LEN]


class PostgresOffloadStorage:
    """Durable, cross-worker storage for offloaded context payloads.

    Long-lived (one per process), constructed over the shared pool and
    initialized at the composition root. Session scoping happens through
    ``for_session()`` views, which satisfy ``IOffloadStorage`` / strands
    ``Storage`` and are handed to ``ContextOffloader(storage=...)`` directly.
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

        ``offloaded_payloads`` is owned by its dbmate migration; this store
        never creates it.

        Raises:
            SchemaNotMigratedError: If a required table is missing.
        """
        async with self._pool.acquire() as conn:
            await assert_tables_exist(
                conn, REQUIRED_TABLES, owner="PostgresOffloadStorage"
            )
        logger.info("PostgresOffloadStorage initialized")

    def _pool_or_raise(self) -> asyncpg.Pool:
        return self._pool

    def for_session(self, session_id: str) -> "SessionOffloadStorage":
        """Return a session-scoped view satisfying the Storage protocols.

        The view shares this store's pool and binds only the ``session_id``
        that scopes references and rows (one pool owner, cheap per-job views).

        Args:
            session_id: Chat session id, or execution id for sessionless jobs.

        Raises:
            ValueError: If session_id is empty — references embed it.
        """
        if not session_id:
            raise ValueError("session_id must be non-empty")
        return SessionOffloadStorage(self, session_id)

    # ------------------------------------------------------------------
    # Internal store/retrieve used by session views (protocol-facing methods
    # live on SessionOffloadStorage; all SQL stays in this class).
    # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
    # ------------------------------------------------------------------

    async def _store(
        self, session_id: str, key: str, content: bytes, content_type: str
    ) -> str:
        """Insert a payload (idempotent) and return its reference.

        The reference derives from (session_id, content) only: identical
        bytes always yield the same reference and a no-op INSERT. Duplicate
        stores keep the first row's ``key`` (informational only).
        """
        pool = self._pool_or_raise()
        ref = f"{_REF_PREFIX}:{session_id}:{_content_hash(content)}"
        async with pool.acquire() as conn:
            await conn.execute(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                """
                INSERT INTO offloaded_payloads
                    (ref, session_id, key, content, content_type)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (ref) DO NOTHING
                """,
                ref,
                session_id,
                key,
                content,
                content_type,
            )
        return ref

    async def _retrieve(self, reference: str) -> tuple[bytes, str]:
        """Look up a payload by reference.

        Raises:
            KeyError: For any unresolvable reference, including foreign
                formats — the contract the strands retrieval tool expects.
        """
        pool = self._pool_or_raise()
        # References this store didn't mint can't resolve; fail fast.
        if not reference.startswith(f"{_REF_PREFIX}:"):
            raise KeyError(f"Reference not found: {reference}")
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT content, content_type
                FROM offloaded_payloads
                WHERE ref = $1
                """,
                reference,
            )
        if row is None:
            raise KeyError(f"Reference not found: {reference}")
        return bytes(row["content"]), row["content_type"]


class SessionOffloadStorage:
    """Session-scoped view over ``PostgresOffloadStorage``.

    Thin per-job binding of (store, session_id); satisfies ``IOffloadStorage``
    / strands ``Storage`` for ``ContextOffloader(storage=...)``.

    The view scopes *writes*; reads resolve any valid reference — the
    reference embeds its own session id, and resumed conversations must
    resolve references minted by other workers.
    """

    def __init__(self, store: PostgresOffloadStorage, session_id: str) -> None:
        self._store_backend = store
        self._session_id = session_id

    @property
    def session_id(self) -> str:
        """The session this view writes under (read-only)."""
        return self._session_id

    async def store(
        self, key: str, content: bytes, content_type: str = "text/plain"
    ) -> str:
        """Store a payload under this view's session. See ``IOffloadStorage``."""
        return await self._store_backend._store(
            self._session_id, key, content, content_type
        )

    async def retrieve(self, reference: str) -> tuple[bytes, str]:
        """Retrieve any valid reference. See ``IOffloadStorage``."""
        return await self._store_backend._retrieve(reference)
