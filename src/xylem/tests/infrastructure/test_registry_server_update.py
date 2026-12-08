"""Unit tests for PostgresServerRegistry partial updates and outbound identity.

``update_server`` builds a dynamic SET list from only the fields the caller
named. What it leaves alone is decided entirely by the statement it sends, so
these tests pin that statement: the exact SQL text, the bound parameters and
their encoding (jsonb as the Python value itself, which the pool's shared
jsonb codec encodes; enums as their plain value), and
that one UPDATE ... RETURNING * is all that runs — never a read-modify-write
re-put that would carry stale heartbeat columns back, and never a delete and
reinsert that would cascade away the server's tool rows.

They also pin how ``put_server`` binds and ``_row_to_server`` maps the
outbound-identity columns (``auth_strategy``, ``user_identity_header``).

The registry takes the shared, factory-built pool by injection; here that pool
and its connection are fakes that record every statement, and rows come back
already decoded, as the codec hands them over. No database is needed.
``TestShippedMigrationAgreesWithTheModel`` reads the shipped migration
statically so the ``AuthStrategy`` enum and the column's CHECK list and
DEFAULTs cannot drift apart.

Covered live: ``packages/tests/integration/components/xylem/
test_platform_admin_registry.py::TestServerUpdate::
test_admin_patches_one_field_and_the_rest_survive`` sends a real PATCH to
``/gateway/servers/{id}`` and checks the columns it did not name (endpoint,
metadata, heartbeat_enabled) survive through PostgreSQL — the partial-update,
no-clobber property, and compares the server's non-empty ``metadata`` before and
after, so the ``metadata`` jsonb round trip through the real driver and codec is
covered too.

Known gaps — database behaviour no suite currently checks (no integration test
under ``packages/tests/integration`` references ``auth_strategy`` or
``auth_config``):

- the CHECK constraint actually rejecting an invalid strategy, and a valid
  ``mtls_service`` PATCH round-tripping through ``PATCH /gateway/servers/{id}``;
- the ``NOT NULL DEFAULT`` backfill of rows that predate the columns
  (``packages/tests/migrations`` does not cover this migration);
- the ``auth_config`` jsonb encoded and decoded through the real driver (the
  fakes here hand dicts in and out).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from fangorn.heartwood.models import (
    AuthStrategy,
    HealthStatus,
    ServerRegistration,
    TransportType,
)
from fangorn.xylem.infrastructure.persistence import PostgresServerRegistry

SERVER = "roots-geospatial-esri"

#: The migration that adds the outbound-identity columns to mcp_servers.
AUTH_STRATEGY_MIGRATION = (
    Path(__file__).resolve().parents[4]
    / "packages/infrastructure/helm/fangorn/db/migrations"
    / "20260813000001_add_auth_strategy_to_servers.sql"
)

_OBSERVED_STATE_COLUMNS = (
    "health_status",
    "consecutive_failures",
    "last_seen",
    "registered_at",
)


def _row(**overrides: Any) -> dict[str, Any]:
    """An ``mcp_servers`` row as asyncpg returns it (jsonb decoded by the codec)."""
    row: dict[str, Any] = {
        "id": SERVER,
        "name": "ESRI",
        "endpoint": "http://esri.internal:8080",
        "transport": "sse",
        "tool_group": "data-layers",
        "heartbeat_enabled": True,
        "heartbeat_interval_seconds": 120,
        "auth_strategy": "service",
        "auth_config": {"bearer_token": "original-secret"},
        "user_identity_header": "X-Original-Identity",
        "metadata": {"self_publishing": True, "note": "keep me"},
        "health_status": "healthy",
        "consecutive_failures": 0,
        "registered_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "last_seen": datetime(2026, 6, 1, tzinfo=timezone.utc),
    }
    row.update(overrides)
    return row


class _FakeConnection:
    """Records every statement; answers fetchrow with a canned row.

    Only ``execute`` and ``fetchrow`` exist, so any other call (``fetch``,
    ``transaction``, ...) fails loudly rather than passing silently.
    """

    def __init__(self, fetchrow_result: dict[str, Any] | None) -> None:
        self.fetchrow_result = fetchrow_result
        self.statements: list[tuple[str, str, tuple[Any, ...]]] = []

    async def fetchrow(self, sql: str, *params: Any) -> dict[str, Any] | None:
        self.statements.append(("fetchrow", sql, params))
        return self.fetchrow_result

    async def execute(self, sql: str, *params: Any) -> str:
        self.statements.append(("execute", sql, params))
        return "INSERT 0 1"


class _FakeAcquire:
    def __init__(self, pool: _FakePool) -> None:
        self._pool = pool

    async def __aenter__(self) -> _FakeConnection:
        self._pool.acquired += 1
        return self._pool.conn

    async def __aexit__(self, *exc: object) -> None:
        return None


class _FakePool:
    def __init__(self, conn: _FakeConnection) -> None:
        self.conn = conn
        self.acquired = 0

    def acquire(self) -> _FakeAcquire:
        return _FakeAcquire(self)


def _registry(
    fetchrow_result: dict[str, Any] | None = None,
) -> tuple[PostgresServerRegistry, _FakePool]:
    pool = _FakePool(_FakeConnection(fetchrow_result))
    reg = PostgresServerRegistry(pool=pool)  # type: ignore[arg-type]
    return reg, pool


def _registration(**overrides: Any) -> ServerRegistration:
    fields: dict[str, Any] = {
        "id": SERVER,
        "name": "ESRI",
        "endpoint": "http://esri.internal:8080",
        "transport": TransportType.SSE,
        "tool_group": "data-layers",
        "heartbeat_enabled": True,
        "heartbeat_interval_seconds": 120,
        "auth_strategy": AuthStrategy.SERVICE,
        "auth_config": {"bearer_token": "original-secret"},
        "user_identity_header": "X-Original-Identity",
        "metadata": {"self_publishing": True, "note": "keep me"},
        "health_status": HealthStatus.HEALTHY,
        "consecutive_failures": 0,
        "registered_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "last_seen": datetime(2026, 6, 1, tzinfo=timezone.utc),
    }
    fields.update(overrides)
    return ServerRegistration(**fields)


def _only_statement(pool: _FakePool) -> tuple[str, str, tuple[Any, ...]]:
    assert len(pool.conn.statements) == 1, pool.conn.statements
    return pool.conn.statements[0]


def _set_list(sql: str) -> str:
    return sql.split(" SET ", 1)[1].split(" WHERE ", 1)[0]


class TestPartialUpdateLeavesTheRestAlone:
    """The statement names only the caller's fields."""

    async def test_one_field_changes_and_no_other_column_moves(self) -> None:
        reg, pool = _registry(_row(endpoint="http://esri.moved:9090"))

        updated = await reg.update_server(
            SERVER, {"endpoint": "http://esri.moved:9090"}
        )

        method, sql, params = _only_statement(pool)
        assert method == "fetchrow"
        assert sql == "UPDATE mcp_servers SET endpoint = $1 WHERE id = $2 RETURNING *"
        assert params == ("http://esri.moved:9090", SERVER)
        assert updated is not None
        assert updated.id == SERVER
        assert updated.endpoint == "http://esri.moved:9090"

    async def test_the_heartbeats_columns_survive_a_patch(self) -> None:
        """A re-put would rewrite observed state the heartbeat owns."""
        reg, pool = _registry(_row(heartbeat_interval_seconds=900))

        await reg.update_server(SERVER, {"heartbeat_interval_seconds": 900})

        method, sql, params = _only_statement(pool)
        assert method == "fetchrow"
        assert _set_list(sql) == "heartbeat_interval_seconds = $1"
        for column in _OBSERVED_STATE_COLUMNS:
            assert column not in sql
        assert "INSERT" not in sql and "ON CONFLICT" not in sql
        assert not sql.lstrip().upper().startswith("SELECT")
        assert params == (900, SERVER)

    async def test_several_fields_change_together(self) -> None:
        reg, pool = _registry(_row())

        await reg.update_server(
            SERVER,
            {
                "name": "ESRI (moved)",
                "transport": TransportType.STREAMABLE_HTTP,
                "heartbeat_enabled": False,
            },
        )

        _, sql, params = _only_statement(pool)
        assert sql == (
            "UPDATE mcp_servers SET name = $1, transport = $2, "
            "heartbeat_enabled = $3 WHERE id = $4 RETURNING *"
        )
        assert params == ("ESRI (moved)", "streamable-http", False, SERVER)
        assert type(params[1]) is str
        assert "endpoint" not in sql and "metadata" not in sql

    async def test_metadata_is_replaced_wholesale_not_merged(self) -> None:
        """A jsonb ``||`` merge would make removing a key impossible."""
        reg, pool = _registry(_row(metadata={"note": "replaced"}))

        updated = await reg.update_server(SERVER, {"metadata": {"note": "replaced"}})

        _, sql, params = _only_statement(pool)
        assert _set_list(sql) == "metadata = $1"
        assert "||" not in sql
        assert params == ({"note": "replaced"}, SERVER)
        assert type(params[0]) is dict
        assert updated is not None
        assert updated.metadata == {"note": "replaced"}

    async def test_tool_rows_are_untouched(self) -> None:
        """Tool rows reference ``id``: no re-key, no delete-and-reinsert."""
        reg, pool = _registry(_row(name="ESRI (renamed)"))

        await reg.update_server(SERVER, {"name": "ESRI (renamed)"})

        method, sql, _ = _only_statement(pool)
        assert method == "fetchrow"
        assert sql.startswith("UPDATE mcp_servers SET ")
        assert "DELETE" not in sql and "INSERT" not in sql
        assigned = [a.split(" = ")[0] for a in _set_list(sql).split(", ")]
        assert assigned == ["name"]
        assert "id" not in assigned


class TestEncoding:
    """jsonb binds as the Python value (the codec encodes it); enums as values."""

    async def test_auth_config_lands_as_queryable_jsonb(self) -> None:
        reg, pool = _registry(_row())

        await reg.update_server(
            SERVER, {"auth_config": {"client_cert": "/certs/tls.crt"}}
        )

        _, sql, params = _only_statement(pool)
        assert _set_list(sql) == "auth_config = $1"
        # The dict itself, not a json.dumps string: the pool's codec encodes
        # it, so pre-encoding here would store a jsonb *string*, not an object.
        assert params[0] == {"client_cert": "/certs/tls.crt"}
        assert type(params[0]) is dict

    async def test_an_empty_auth_config_is_stored_as_null(self) -> None:
        """``{}`` means "no auth config", which the store keeps as NULL.

        The same as ``put_server``, so the column holds one representation of
        "none" whichever write path set it.
        """
        reg, pool = _registry(_row(auth_config=None))

        updated = await reg.update_server(SERVER, {"auth_config": {}})

        _, sql, params = _only_statement(pool)
        assert _set_list(sql) == "auth_config = $1"
        assert params == (None, SERVER)
        assert updated is not None
        assert updated.auth_config is None

    async def test_auth_config_none_binds_as_null(self) -> None:
        reg, pool = _registry(_row(auth_config=None))

        updated = await reg.update_server(SERVER, {"auth_config": None})

        _, _, params = _only_statement(pool)
        assert params == (None, SERVER)
        assert updated is not None
        assert updated.auth_config is None

    async def test_an_enum_binds_as_its_value(self) -> None:
        reg, pool = _registry(_row(auth_strategy="mtls_service"))

        await reg.update_server(SERVER, {"auth_strategy": AuthStrategy.MTLS_SERVICE})

        _, _, params = _only_statement(pool)
        assert params[0] == "mtls_service"
        assert type(params[0]) is str


class TestEmptyAuthConfigHasOneRepresentation:
    """Every write path stores "no auth config" alike, and every read maps it
    to the model's own default, ``None``."""

    async def test_put_and_update_bind_an_empty_auth_config_alike(self) -> None:
        put_reg, put_pool = _registry()
        update_reg, update_pool = _registry(_row(auth_config=None))

        await put_reg.put_server(_registration(auth_config={}))
        await update_reg.update_server(SERVER, {"auth_config": {}})

        _, _, put_params = _only_statement(put_pool)
        _, _, update_params = _only_statement(update_pool)
        assert put_params[8] is None
        assert update_params[0] is None

    @pytest.mark.parametrize("stored", [None, {}])
    def test_a_null_or_empty_column_reads_back_as_the_model_default(
        self, stored: dict | None
    ) -> None:
        """``{}`` rows can already exist (written before writes agreed)."""
        reg, _ = _registry()

        server = reg._row_to_server(_row(auth_config=stored))

        assert server.auth_config is None


class TestOutboundIdentityRoundTrips:
    """``auth_strategy`` / ``user_identity_header`` survive write and read."""

    async def test_put_server_persists_the_strategy(self) -> None:
        reg, pool = _registry()

        await reg.put_server(
            _registration(
                auth_strategy=AuthStrategy.MTLS_SERVICE,
                auth_config={"client_cert": "/certs/tls.crt"},
                user_identity_header="X-Registered-Identity",
            )
        )

        method, sql, params = _only_statement(pool)
        assert method == "execute"
        insert_columns = [
            c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")
        ]
        assert insert_columns[7] == "auth_strategy"
        assert insert_columns[9] == "user_identity_header"
        assert "auth_strategy = EXCLUDED.auth_strategy" in sql
        assert "user_identity_header = EXCLUDED.user_identity_header" in sql
        # $8 and $10 in the VALUES list.
        assert params[7] == "mtls_service"
        assert type(params[7]) is str
        assert params[8] == {"client_cert": "/certs/tls.crt"}
        assert type(params[8]) is dict
        assert params[9] == "X-Registered-Identity"

    async def test_get_server_reads_the_strategy_back(self) -> None:
        reg, pool = _registry(
            _row(
                auth_strategy="mtls_service",
                auth_config={"client_cert": "/certs/tls.crt"},
                user_identity_header="X-Registered-Identity",
            )
        )

        loaded = await reg.get_server(SERVER)

        _, sql, params = _only_statement(pool)
        assert sql == "SELECT * FROM mcp_servers WHERE id = $1"
        assert params == (SERVER,)
        assert loaded is not None
        assert loaded.auth_strategy == AuthStrategy.MTLS_SERVICE
        assert loaded.user_identity_header == "X-Registered-Identity"
        assert loaded.auth_config == {"client_cert": "/certs/tls.crt"}

    async def test_a_patched_strategy_is_what_the_connector_would_load(
        self,
    ) -> None:
        reg, pool = _registry(
            _row(
                auth_strategy="mtls_on_behalf_of_forwarded",
                user_identity_header="X-Patched-Identity",
            )
        )

        updated = await reg.update_server(
            SERVER,
            {
                "auth_strategy": AuthStrategy.MTLS_ON_BEHALF_OF_FORWARDED,
                "user_identity_header": "X-Patched-Identity",
            },
        )

        _, sql, params = _only_statement(pool)
        assert _set_list(sql) == "auth_strategy = $1, user_identity_header = $2"
        assert params == ("mtls_on_behalf_of_forwarded", "X-Patched-Identity", SERVER)
        assert updated is not None
        assert updated.auth_strategy == AuthStrategy.MTLS_ON_BEHALF_OF_FORWARDED
        assert updated.user_identity_header == "X-Patched-Identity"

    def test_a_null_strategy_falls_back_to_the_model_default(self) -> None:
        """Mapper fallback only: the NOT NULL column cannot produce this row,
        and the database-side DEFAULT backfill is an untested gap."""
        reg, _ = _registry()

        server = reg._row_to_server(_row(auth_strategy=None, user_identity_header=None))

        assert server.auth_strategy == AuthStrategy.SERVICE
        assert server.user_identity_header == "X-Fangorn-User-Identity"

    def test_a_projection_without_the_columns_falls_back_to_the_default(
        self,
    ) -> None:
        """The mapper tolerates a narrower projection rather than raising."""
        reg, _ = _registry()
        row = _row()
        del row["auth_strategy"]
        del row["user_identity_header"]

        server = reg._row_to_server(row)

        assert server.auth_strategy == AuthStrategy.SERVICE
        assert server.user_identity_header == "X-Fangorn-User-Identity"


class TestShippedMigrationAgreesWithTheModel:
    """The migration's CHECK list and DEFAULTs must match the model, or a new
    or renamed strategy only shows up as a runtime constraint violation."""

    @staticmethod
    def _up() -> str:
        return AUTH_STRATEGY_MIGRATION.read_text().split("-- migrate:down")[0]

    def test_check_list_is_exactly_the_enum(self) -> None:
        match = re.search(r"CHECK \(auth_strategy IN \(([^)]*)\)\)", self._up())
        assert match, f"auth_strategy CHECK missing from {AUTH_STRATEGY_MIGRATION}"
        allowed = re.findall(r"'([^']+)'", match.group(1))

        assert sorted(allowed) == sorted(s.value for s in AuthStrategy)

    def test_column_defaults_are_the_model_defaults(self) -> None:
        up = self._up()
        strategy = re.search(r"auth_strategy TEXT NOT NULL DEFAULT '([^']+)'", up)
        header = re.search(r"user_identity_header TEXT NOT NULL DEFAULT '([^']+)'", up)
        assert strategy and header
        fields = ServerRegistration.model_fields

        assert strategy.group(1) == fields["auth_strategy"].default.value
        assert header.group(1) == fields["user_identity_header"].default


class TestUpdateContract:
    """What the store promises callers about missing servers and bad fields."""

    async def test_an_unknown_server_reports_none(self) -> None:
        """None, not an exception — the route turns it into a 404."""
        reg, _ = _registry(None)

        assert (await reg.update_server("no-such", {"name": "Ghost"})) is None

    async def test_an_unknown_server_writes_nothing(self) -> None:
        """A plain UPDATE, not an upsert, so a miss cannot insert a row."""
        reg, pool = _registry(None)

        await reg.update_server("no-such", {"name": "Ghost"})

        method, sql, params = _only_statement(pool)
        assert method == "fetchrow"
        assert sql == "UPDATE mcp_servers SET name = $1 WHERE id = $2 RETURNING *"
        assert "INSERT" not in sql and "ON CONFLICT" not in sql
        assert params == ("Ghost", "no-such")

    async def test_an_empty_update_is_a_no_op_that_still_reports_the_row(
        self,
    ) -> None:
        reg, pool = _registry(_row())

        updated = await reg.update_server(SERVER, {})

        method, sql, params = _only_statement(pool)
        assert method == "fetchrow"
        assert sql == "SELECT * FROM mcp_servers WHERE id = $1"
        assert params == (SERVER,)
        assert updated is not None
        assert updated.id == SERVER
        assert updated.name == "ESRI"

    async def test_an_empty_update_on_an_unknown_server_is_still_none(
        self,
    ) -> None:
        reg, pool = _registry(None)

        assert (await reg.update_server("no-such", {})) is None
        _, sql, _ = _only_statement(pool)
        assert "UPDATE" not in sql

    @pytest.mark.parametrize(
        "field", ["id", "health_status", "last_seen", "consecutive_failures"]
    )
    async def test_a_field_outside_the_allowlist_raises(self, field: str) -> None:
        """The allowlist is also what keeps the dynamic SET list injection-free."""
        reg, pool = _registry(_row())

        with pytest.raises(ValueError, match="cannot be updated"):
            await reg.update_server(SERVER, {field: "anything"})

        assert pool.acquired == 0
        assert pool.conn.statements == []

    async def test_a_rejected_field_blocks_the_whole_update(self) -> None:
        """No partial application: the caller's intent was the whole request."""
        reg, pool = _registry(_row())

        with pytest.raises(ValueError, match="id"):
            await reg.update_server(SERVER, {"name": "Renamed", "id": "elsewhere"})

        assert pool.acquired == 0
        assert pool.conn.statements == []

    async def test_a_field_name_that_looks_like_sql_is_rejected_not_run(
        self,
    ) -> None:
        """The SET list is built from field names, so they cannot be free text."""
        reg, pool = _registry(_row())

        with pytest.raises(ValueError, match="cannot be updated"):
            await reg.update_server(SERVER, {"name = 'pwned', endpoint": "http://x"})

        assert pool.acquired == 0
        assert pool.conn.statements == []

    async def test_the_returned_registration_reflects_the_stored_row(
        self,
    ) -> None:
        """Mapped from RETURNING *, so a caller cannot read back its own guess."""
        stored = _row(
            name="ESRI (stored)",
            heartbeat_enabled=False,
            metadata={"from": "the row"},
            health_status="degraded",
        )
        reg, pool = _registry(stored)

        updated = await reg.update_server(
            SERVER, {"name": "ESRI (renamed)", "heartbeat_enabled": False}
        )

        _, sql, _ = _only_statement(pool)
        assert sql.endswith(" RETURNING *")
        assert updated is not None
        assert updated.name == "ESRI (stored)"
        assert updated.heartbeat_enabled is False
        assert updated.metadata == {"from": "the row"}
        assert updated.health_status == HealthStatus.DEGRADED
