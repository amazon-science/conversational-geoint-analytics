"""Tests for PostgresOffloadStorage.

Covers the shared-pool contract, the startup schema assertion (no runtime
DDL), content-addressed reference semantics (determinism, session scoping,
idempotency), the retrieve contract (KeyError on any miss), session-view
behavior, protocol conformance against BOTH the domain port and the strands
vended-plugin Storage protocol, and the dbmate migration that alone defines
the table.

Uses mock asyncpg pool/connections — no live database required (repo
convention, mirrors test_session_store.py).
"""

import hashlib
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.domain.interfaces.offload_storage import IOffloadStorage
from fangorn.entmoot.infrastructure.persistence.offload_store import (
    PostgresOffloadStorage,
    SessionOffloadStorage,
)
from fangorn.heartwood.db import SchemaNotMigratedError

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _FakeAcquireContext:
    """Mimics asyncpg pool.acquire() async context manager."""

    def __init__(self, conn: AsyncMock) -> None:
        self._conn = conn

    async def __aenter__(self) -> AsyncMock:
        return self._conn

    async def __aexit__(self, *args: object) -> None:
        pass


@pytest.fixture
def mock_conn() -> AsyncMock:
    """Mock asyncpg connection with execute/fetchrow."""
    conn = AsyncMock()
    conn.execute = AsyncMock(return_value="INSERT 0 1")
    conn.fetchrow = AsyncMock(return_value=None)
    return conn


@pytest.fixture
def initialized_store(mock_conn: AsyncMock) -> PostgresOffloadStorage:
    """Store with a mocked pool ready for use."""
    mock_pool = MagicMock()
    mock_pool.acquire.return_value = _FakeAcquireContext(mock_conn)
    mock_pool.close = AsyncMock()
    return PostgresOffloadStorage(pool=mock_pool)


def _expected_ref(session_id: str, content: bytes) -> str:
    """Recompute the content-addressed reference the store should mint."""
    return f"pg:{session_id}:{hashlib.sha256(content).hexdigest()[:16]}"


# ---------------------------------------------------------------------------
# Shared pool
# ---------------------------------------------------------------------------


class TestSharedPool:
    """The store runs on the process's pool and never owns its lifecycle."""

    @pytest.mark.asyncio
    async def test_queries_run_on_the_injected_pool(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        await initialized_store.for_session("chat-1").store("key-1", b"content")

        mock_conn.execute.assert_awaited_once()

    def test_store_cannot_close_the_shared_pool(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        assert not hasattr(initialized_store, "close")


# ---------------------------------------------------------------------------
# Initialization: schema is dbmate-owned, never created at runtime
# ---------------------------------------------------------------------------


class TestInitialize:
    """initialize() asserts the schema on the shared pool; it issues no DDL."""

    @staticmethod
    def _make_init_mocks(missing: list[str] | None = None) -> tuple:
        conn = AsyncMock()
        conn.fetch = AsyncMock(return_value=[{"name": n} for n in missing or []])
        pool = MagicMock()
        pool.acquire.return_value = _FakeAcquireContext(conn)
        pool.close = AsyncMock()
        return PostgresOffloadStorage(pool=pool), conn, pool

    @pytest.mark.asyncio
    async def test_issues_no_ddl(self) -> None:
        store, conn, _ = self._make_init_mocks()

        await store.initialize()

        calls = (
            conn.execute.call_args_list
            + conn.fetch.call_args_list
            + conn.fetchrow.call_args_list
            + conn.fetchval.call_args_list
        )
        statements = [c.args[0] for c in calls if c.args]
        assert statements, "initialize() should assert the schema"
        for sql in statements:
            assert "CREATE TABLE" not in sql.upper()
            assert "CREATE INDEX" not in sql.upper()

    @pytest.mark.asyncio
    async def test_checks_offloaded_payloads_exists(self) -> None:
        store, conn, _ = self._make_init_mocks()

        await store.initialize()

        sql, names = conn.fetch.call_args.args
        assert "to_regclass" in sql
        assert names == ["entmoot.offloaded_payloads"]

    @pytest.mark.asyncio
    async def test_does_not_create_a_pool(self) -> None:
        store, _, _ = self._make_init_mocks()

        with patch("asyncpg.create_pool") as create_pool:
            await store.initialize()

        create_pool.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_schema_fails_startup_and_leaves_pool_open(self) -> None:
        """The entrypoint owns the shared pool; a failed check must not close it."""
        store, _, pool = self._make_init_mocks(missing=["entmoot.offloaded_payloads"])

        with pytest.raises(
            SchemaNotMigratedError, match="entmoot.offloaded_payloads"
        ) as exc:
            await store.initialize()

        assert "make db-migrate" in str(exc.value)
        pool.close.assert_not_awaited()


# ---------------------------------------------------------------------------
# Store: reference semantics
# ---------------------------------------------------------------------------


class TestStore:
    """Verify the content-addressed reference contract and the INSERT."""

    @pytest.mark.asyncio
    async def test_inserts_payload_with_expected_params(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        view = initialized_store.for_session("chat-1")
        content = b"large tool output"
        ref = await view.store("tool_123_0", content, "text/plain")

        mock_conn.execute.assert_called_once()
        sql = mock_conn.execute.call_args[0][0]
        args = mock_conn.execute.call_args[0][1:]
        assert "INSERT INTO offloaded_payloads" in sql
        assert args[0] == ref
        assert args[1] == "chat-1"
        assert args[2] == "tool_123_0"
        assert args[3] == content
        assert args[4] == "text/plain"

    @pytest.mark.asyncio
    async def test_insert_is_idempotent(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        """Chat is stateless per-turn: the same oversized payload is
        re-stored every turn, from any worker. The INSERT must be a no-op on
        conflict rather than an error."""
        view = initialized_store.for_session("chat-1")
        await view.store("key", b"same bytes")
        sql = mock_conn.execute.call_args[0][0]
        assert "ON CONFLICT (ref) DO NOTHING" in sql

    @pytest.mark.asyncio
    async def test_ref_is_deterministic_across_stores(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """Same session + same bytes => same reference, on every call.

        This is the cross-worker property: worker A (turn N) and worker B
        (turn N+1) independently compute the same reference for the same
        payload, so stubs minted by one worker resolve via rows written by
        another."""
        view = initialized_store.for_session("chat-1")
        content = b"the payload"
        ref1 = await view.store("key-a", content)
        ref2 = await view.store("key-b", content)  # different key, same bytes
        assert ref1 == ref2 == _expected_ref("chat-1", content)

    @pytest.mark.asyncio
    async def test_different_content_yields_different_refs(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        view = initialized_store.for_session("chat-1")
        ref1 = await view.store("k", b"content A")
        ref2 = await view.store("k", b"content B")
        assert ref1 != ref2

    @pytest.mark.asyncio
    async def test_different_sessions_yield_different_refs(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """Identical bytes in two sessions must not share a reference —
        session-scoped retention must be able to delete one without
        breaking the other."""
        content = b"shared bytes"
        ref1 = await initialized_store.for_session("chat-1").store("k", content)
        ref2 = await initialized_store.for_session("chat-2").store("k", content)
        assert ref1 != ref2

    @pytest.mark.asyncio
    async def test_default_content_type_is_text_plain(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        view = initialized_store.for_session("chat-1")
        await view.store("k", b"x")
        assert mock_conn.execute.call_args[0][5] == "text/plain"

    @pytest.mark.asyncio
    async def test_empty_content_is_storable(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """Edge: empty bytes are valid content (a tool can return nothing);
        the ref must still be well-formed and deterministic."""
        view = initialized_store.for_session("chat-1")
        ref = await view.store("k", b"")
        assert ref == _expected_ref("chat-1", b"")

    @pytest.mark.asyncio
    async def test_binary_non_utf8_content_is_storable(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        """Edge: content is opaque bytes, not text — raw binary (e.g. an
        image block) must pass through without any decode attempt."""
        view = initialized_store.for_session("chat-1")
        binary = bytes(range(256))  # not valid UTF-8
        ref = await view.store("k", binary, "image/png")
        assert ref == _expected_ref("chat-1", binary)
        assert mock_conn.execute.call_args[0][4] == binary

    @pytest.mark.asyncio
    async def test_large_content_ref_stays_bounded(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """Edge: a multi-megabyte payload must yield the same short ref
        format — the ref lives inside in-context stub text, so its length
        must not scale with content size."""
        view = initialized_store.for_session("chat-1")
        ref = await view.store("k", b"x" * 5_000_000)
        assert len(ref) <= 128  # fits the VARCHAR(128) PK
        assert ref == _expected_ref("chat-1", b"x" * 5_000_000)


# ---------------------------------------------------------------------------
# Retrieve: the KeyError contract
# ---------------------------------------------------------------------------


class TestRetrieve:
    """Verify retrieval returns (bytes, content_type) or raises KeyError."""

    @pytest.mark.asyncio
    async def test_returns_content_and_type(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        mock_conn.fetchrow.return_value = {
            "content": b"stored bytes",
            "content_type": "application/json",
        }
        view = initialized_store.for_session("chat-1")
        content, content_type = await view.retrieve("pg:chat-1:0123456789abcdef")
        assert content == b"stored bytes"
        assert content_type == "application/json"

    @pytest.mark.asyncio
    async def test_missing_ref_raises_keyerror(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        """KeyError specifically — the strands retrieve_offloaded_content
        tool catches KeyError to report a clean not-found to the model.
        Any other exception type would surface as a tool crash."""
        mock_conn.fetchrow.return_value = None
        view = initialized_store.for_session("chat-1")
        with pytest.raises(KeyError, match="Reference not found"):
            await view.retrieve("pg:chat-1:deadbeefdeadbeef")

    @pytest.mark.asyncio
    async def test_foreign_ref_format_raises_keyerror_without_query(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        """A reference from a different backend (e.g. InMemoryStorage's
        "mem_1_key" format, left in a transcript from before durable storage
        deployed) must fail fast with KeyError — and never reach the DB."""
        view = initialized_store.for_session("chat-1")
        with pytest.raises(KeyError, match="Reference not found"):
            await view.retrieve("mem_1_tool_123")
        mock_conn.fetchrow.assert_not_called()

    @pytest.mark.asyncio
    async def test_cross_session_ref_resolves(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        """Reads are deliberately not restricted to the view's own session:
        the ref embeds its session, and resumed/forked conversations must
        resolve refs minted under the original session id."""
        mock_conn.fetchrow.return_value = {
            "content": b"other session payload",
            "content_type": "text/plain",
        }
        view = initialized_store.for_session("chat-2")
        content, _ = await view.retrieve("pg:chat-1:0123456789abcdef")
        assert content == b"other session payload"

    @pytest.mark.asyncio
    async def test_retrieve_coerces_content_to_bytes(
        self, initialized_store: PostgresOffloadStorage, mock_conn: AsyncMock
    ) -> None:
        """asyncpg may hand back memoryview/bytearray for BYTEA depending on
        codec configuration — the protocol promises bytes."""
        mock_conn.fetchrow.return_value = {
            "content": memoryview(b"via memoryview"),
            "content_type": "text/plain",
        }
        view = initialized_store.for_session("chat-1")
        content, _ = await view.retrieve("pg:chat-1:0123456789abcdef")
        assert isinstance(content, bytes)
        assert content == b"via memoryview"


# ---------------------------------------------------------------------------
# Session views
# ---------------------------------------------------------------------------


class TestForSession:
    """Verify for_session() view construction and scoping."""

    def test_view_carries_session_id(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        view = initialized_store.for_session("chat-42")
        assert isinstance(view, SessionOffloadStorage)
        assert view.session_id == "chat-42"

    def test_empty_session_id_rejected(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """An unscoped reference could never be cleaned up by session
        retention — reject at construction, not at first store()."""
        with pytest.raises(ValueError, match="non-empty"):
            initialized_store.for_session("")

    def test_views_share_the_pool(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """Views are cheap bindings — they must not each own a pool."""
        v1 = initialized_store.for_session("chat-1")
        v2 = initialized_store.for_session("chat-2")
        assert v1._store_backend is initialized_store
        assert v2._store_backend is initialized_store


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


class TestProtocolConformance:
    """The session view must satisfy BOTH protocols structurally.

    This is the load-bearing guarantee that the adapter plugs into
    ContextOffloader(storage=...) unmodified. If either isinstance check
    fails, the strands plugin would reject or misuse the storage at runtime.
    """

    def test_satisfies_domain_port(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        view = initialized_store.for_session("chat-1")
        assert isinstance(view, IOffloadStorage)

    def test_satisfies_strands_storage_protocol(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        from strands.vended_plugins.context_offloader.storage import Storage

        view = initialized_store.for_session("chat-1")
        assert isinstance(view, Storage)

    def test_accepted_by_context_offloader(
        self, initialized_store: PostgresOffloadStorage
    ) -> None:
        """End-to-end construction check: the strands plugin must accept a
        session view as its storage backend without error."""
        from strands.vended_plugins.context_offloader import ContextOffloader

        view = initialized_store.for_session("chat-1")
        plugin = ContextOffloader(storage=view)
        assert plugin is not None


# ---------------------------------------------------------------------------
# Round-trip through a stateful fake
# ---------------------------------------------------------------------------


class _StatefulFakeConn:
    """Dict-backed fake asyncpg connection: INSERTs land in a dict keyed by
    ref (honoring ON CONFLICT DO NOTHING), SELECTs read it back. Lets the
    round-trip tests exercise real store->retrieve flows without SQL parsing
    heroics or a live database."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    async def execute(self, sql: str, *args) -> str:
        assert "INSERT INTO offloaded_payloads" in sql
        ref = args[0]
        if ref not in self.rows:  # ON CONFLICT (ref) DO NOTHING
            self.rows[ref] = {
                "ref": ref,
                "session_id": args[1],
                "key": args[2],
                "content": args[3],
                "content_type": args[4],
            }
            return "INSERT 0 1"
        return "INSERT 0 0"

    async def fetchrow(self, sql: str, *args) -> dict | None:
        assert "FROM offloaded_payloads" in sql
        row = self.rows.get(args[0])
        if row is None:
            return None
        return {"content": row["content"], "content_type": row["content_type"]}


@pytest.fixture
def roundtrip_store() -> tuple[PostgresOffloadStorage, _StatefulFakeConn]:
    conn = _StatefulFakeConn()
    pool = MagicMock()
    pool.acquire.return_value = _FakeAcquireContext(conn)  # type: ignore[arg-type]
    return PostgresOffloadStorage(pool=pool), conn


class TestRoundTrip:
    """Store then retrieve through the stateful fake."""

    @pytest.mark.asyncio
    async def test_store_then_retrieve_returns_exact_bytes(
        self, roundtrip_store: tuple[PostgresOffloadStorage, _StatefulFakeConn]
    ) -> None:
        store, _ = roundtrip_store
        view = store.for_session("chat-1")
        original = "user pasted 日本語 & emoji 🚀 content".encode()

        ref = await view.store("msg-1", original, "text/plain")
        content, content_type = await view.retrieve(ref)

        assert content == original
        assert content_type == "text/plain"

    @pytest.mark.asyncio
    async def test_double_store_keeps_first_row(
        self, roundtrip_store: tuple[PostgresOffloadStorage, _StatefulFakeConn]
    ) -> None:
        """Re-offloading the same payload (every turn, any worker) is a
        no-op: one row, first writer's key wins, retrieval unaffected."""
        store, conn = roundtrip_store
        view = store.for_session("chat-1")
        content = b"resent every turn"

        ref1 = await view.store("turn-1-key", content)
        ref2 = await view.store("turn-2-key", content)

        assert ref1 == ref2
        assert len(conn.rows) == 1
        assert conn.rows[ref1]["key"] == "turn-1-key"  # first writer wins
        retrieved, _ = await view.retrieve(ref1)
        assert retrieved == content

    @pytest.mark.asyncio
    async def test_cross_worker_simulation(
        self, roundtrip_store: tuple[PostgresOffloadStorage, _StatefulFakeConn]
    ) -> None:
        """Worker A stores; worker B (a separate store instance sharing the
        same database) computes the identical ref and retrieves. This is the
        property InMemoryStorage lacks and the whole reason this class
        exists."""
        store_a, conn = roundtrip_store
        content = b"payload from turn N"
        ref_from_a = await store_a.for_session("chat-1").store("k", content)

        # "Worker B": fresh store object, same backing rows.
        pool_b = MagicMock()
        pool_b.acquire.return_value = _FakeAcquireContext(conn)  # type: ignore[arg-type]
        store_b = PostgresOffloadStorage(pool=pool_b)

        content_b, _ = await store_b.for_session("chat-1").retrieve(ref_from_a)
        assert content_b == content


# ---------------------------------------------------------------------------
# dbmate migration defines the table the adapter relies on
# ---------------------------------------------------------------------------


class TestSchemaAlignment:
    """The dbmate migration (the only schema owner) defines the adapter's table."""

    @staticmethod
    def _repo_root() -> Path:
        return Path(__file__).resolve().parents[4]

    def _read_migration(self) -> str:
        return (
            self._repo_root()
            / "packages"
            / "infrastructure"
            / "helm"
            / "fangorn"
            / "db"
            / "migrations"
            / "20260722000001_add_offloaded_payloads.sql"
        ).read_text()

    def test_migration_defines_table(self) -> None:
        sql = self._read_migration()
        assert "CREATE TABLE IF NOT EXISTS offloaded_payloads" in sql

    def test_migration_has_session_index(self) -> None:
        assert "idx_offloaded_payloads_session" in self._read_migration()

    def test_migration_has_up_and_down_sections(self) -> None:
        sql = self._read_migration()
        assert "-- migrate:up" in sql
        assert "-- migrate:down" in sql
        assert "DROP TABLE IF EXISTS offloaded_payloads" in sql

    def test_migration_targets_entmoot_schema(self) -> None:
        sql = self._read_migration()
        assert "SET ROLE entmoot_user;" in sql
        assert "SET search_path TO entmoot;" in sql

    def test_migration_columns_match_runtime(self) -> None:
        """Every column the adapter reads/writes must exist identically in
        the migration, the table's only definition."""
        migration = self._read_migration()
        for col in [
            "ref VARCHAR(128) PRIMARY KEY",
            "session_id VARCHAR(64) NOT NULL",
            "key VARCHAR(255) NOT NULL",
            "content BYTEA NOT NULL",
            "content_type VARCHAR(255) NOT NULL DEFAULT 'text/plain'",
            "created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()",
        ]:
            assert col in migration, f"Migration missing: {col}"

    def test_migration_has_no_foreign_key(self) -> None:
        """The execution-id fallback requires no sessions foreign key."""
        sql = self._read_migration()
        block = sql.split("offloaded_payloads", 1)[1][:800]
        assert "REFERENCES" not in block
