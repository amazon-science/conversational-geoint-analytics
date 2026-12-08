"""Tests for PostgresAuditStore.

Verifies audit event recording and querying with mocked asyncpg.
"""

import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.warden.audit import generate_audit_id
from fangorn.warden.audit.store import PostgresAuditStore, _row_to_event


@pytest.fixture
def mock_pool():
    """Create a mock asyncpg pool."""
    pool = MagicMock()
    conn = AsyncMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    return pool, conn


@pytest.fixture
def store(mock_pool):
    """Create a PostgresAuditStore with mocked pool."""
    pool, _ = mock_pool
    return PostgresAuditStore(pool)


def _make_audit_row(**overrides):
    """Helper to create an audit event row dict."""
    now = datetime.now(UTC)
    defaults = {
        "id": "audit-abc123",
        "event_time": now,
        "principal_id": "user-1",
        "principal_type": "user",
        "workspace_id": "ws-test",
        "action": "execute",
        "resource": "tool:esri.Query",
        "decision": "allowed",
        "reason": "Access granted",
        "delegate_id": None,
        "execution_id": "exec-123",
        "request_id": "req-456",
        "metadata": {},
    }
    defaults.update(overrides)
    return defaults


class TestGenerateAuditId:
    """Tests for audit ID generation."""

    def test_format(self):
        aid = generate_audit_id()
        assert aid.startswith("audit-")
        assert len(aid) == 18  # "audit-" + 12 hex chars

    def test_unique(self):
        ids = {generate_audit_id() for _ in range(100)}
        assert len(ids) == 100


class TestRecordDecision:
    """Tests for record_decision."""

    @pytest.mark.asyncio
    async def test_records_allowed_decision(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)

        await store.record_decision(
            principal_id="user-1",
            decision="allowed",
            workspace_id="ws-test",
            action="execute",
            resource="tool:esri.Query",
            request_id="req-123",
        )

        conn.execute.assert_called_once()

    @pytest.mark.asyncio
    async def test_records_denied_decision(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)

        await store.record_decision(
            principal_id="user-1",
            decision="denied",
            reason="No matching permission",
            request_id="req-456",
        )

        conn.execute.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("given", "bound"),
        [({"source": "ext_authz"}, {"source": "ext_authz"}), (None, {})],
        ids=["dict", "none"],
    )
    async def test_binds_metadata_as_a_dict(self, mock_pool, given, bound):
        """The pool's jsonb codec encodes; a pre-dumped string would land in the
        column as a jsonb string scalar rather than an object."""
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)

        await store.record_decision(
            principal_id="user-1", decision="allowed", metadata=given
        )

        assert conn.execute.call_args.args[-1] == bound

    @pytest.mark.asyncio
    async def test_binds_each_value_to_its_named_column(self, mock_pool):
        """Columns, placeholders and arguments line up one-to-one.

        record_decision swallows database errors, so an INSERT whose column list
        drifts from its placeholders or arguments would not fail a request — it
        would silently stop auditing, or file a value under the wrong column.
        """
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)
        given = {
            "principal_id": "user-1",
            "decision": "allowed",
            "principal_type": "user",
            "workspace_id": "ws-test",
            "action": "execute",
            "resource": "tool:esri.Query",
            "reason": "Access granted",
            "delegate_id": "entmoot-scheduler",
            "execution_id": "exec-123",
            "request_id": "req-456",
            "metadata": {"source": "ext_authz"},
        }

        await store.record_decision(**given)

        sql, *args = conn.execute.call_args.args
        columns_sql, values_sql = sql.split("VALUES", 1)
        columns = [
            c.strip() for c in columns_sql.split("(", 1)[1].rsplit(")", 1)[0].split(",")
        ]
        placeholders = re.findall(r"\$(\d+)", values_sql)
        assert placeholders == [str(i) for i in range(1, len(columns) + 1)]
        assert len(args) == len(columns)
        bound = dict(zip(columns, args, strict=True))
        assert bound.pop("id").startswith("audit-")
        assert bound == given

    @pytest.mark.asyncio
    async def test_swallows_db_errors(self, mock_pool):
        """DB errors should be logged but not raised."""
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)
        conn.execute.side_effect = Exception("DB unavailable")

        # Should NOT raise
        await store.record_decision(
            principal_id="user-1",
            decision="denied",
        )


class TestQueryEvents:
    """Tests for query_events."""

    @pytest.mark.asyncio
    async def test_returns_events_and_count(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)

        conn.fetchval.return_value = 2
        conn.fetch.return_value = [
            _make_audit_row(id="audit-1"),
            _make_audit_row(id="audit-2", decision="denied"),
        ]

        events, total = await store.query_events(workspace_id="ws-test")
        assert total == 2
        assert len(events) == 2
        assert events[0].id == "audit-1"
        assert events[1].decision == "denied"

    @pytest.mark.asyncio
    async def test_filters_by_decision(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)
        conn.fetchval.return_value = 1
        conn.fetch.return_value = [_make_audit_row(decision="denied")]

        events, total = await store.query_events(decision="denied")
        assert total == 1

    @pytest.mark.asyncio
    async def test_clamps_limit(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresAuditStore(pool)
        conn.fetchval.return_value = 0
        conn.fetch.return_value = []

        await store.query_events(limit=500)
        call_args = conn.fetch.call_args
        assert call_args[0][-2] == 100  # clamped from 500 to 100


class TestRowToEvent:
    """Tests for _row_to_event helper."""

    def test_converts_all_fields(self):
        row = _make_audit_row(
            delegate_id="agent-1",
            metadata={"source": "test"},
        )
        event = _row_to_event(row)
        assert event.id == "audit-abc123"
        assert event.decision == "allowed"
        assert event.delegate_id == "agent-1"
        assert event.metadata == {"source": "test"}

    @pytest.mark.parametrize(
        ("stored", "expected"),
        [
            ('{"key": "value"}', {"key": "value"}),
            ("{}", {}),
            ("not json", {}),
            ("[1, 2]", {}),
        ],
        ids=["object", "empty", "garbage", "non-object"],
    )
    def test_legacy_double_encoded_row_does_not_fail_validation(self, stored, expected):
        """A string scalar the background repair has not reached yet.

        Warden unwraps legacy rows after startup, in batches, and the previous
        image keeps writing them through a rollout or after a rollback; one
        such row must not 500 the audit page it lands on.
        """
        event = _row_to_event(_make_audit_row(metadata=stored))
        assert event.metadata == expected

    @pytest.mark.parametrize(
        "stored",
        [[1, 2], [], 3, "x", True],
        ids=["array", "empty-array", "number", "string", "boolean"],
    )
    def test_non_object_jsonb_row_does_not_fail_validation(self, stored):
        """A jsonb value that is not an object, already decoded by the codec.

        Warden only ever wrote objects, but a row inserted outside it must map
        to {} rather than 500 the audit page.
        """
        event = _row_to_event(_make_audit_row(metadata=stored))
        assert event.metadata == {}

    def test_handles_null_metadata(self):
        row = _make_audit_row(metadata=None)
        event = _row_to_event(row)
        assert event.metadata == {}
