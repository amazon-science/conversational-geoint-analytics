"""The shared asyncpg pool factory, :func:`fangorn.heartwood.db.build_pool`.

Every service used to call ``asyncpg.create_pool`` inline and only warden
bounded connection establishment and queries with timeouts — every other pool
carried the RDS-Proxy lock-starvation pathology latent. These tests pin the
kwargs the factory hands ``create_pool`` and the per-connection ``init`` it
installs, with ``create_pool`` captured and a fake connection — no database.

What PostgreSQL then does with those settings is the database's behaviour.
``search_path`` is covered end to end by ``packages/tests/integration`` (every
service resolves its unqualified tables through it) and the jsonb codec round
trip by the xylem registry tests there (see ``test_codecs.py``). Known gap:
``application_name`` reaching the server (``SHOW application_name`` /
``pg_stat_activity``) has no integration test.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.db import (
    DEFAULT_COMMAND_TIMEOUT_S,
    DEFAULT_CONNECT_TIMEOUT_S,
    build_pool,
)

DSN = "postgresql://svc_user:pw@db.host:5432/fangorn"


@pytest.fixture
def create_pool():
    """``asyncpg.create_pool`` replaced by a mock that records its kwargs."""
    sentinel = MagicMock(name="pool")
    with patch(
        "fangorn.heartwood.db.pool.asyncpg.create_pool",
        new_callable=AsyncMock,
        return_value=sentinel,
    ) as mock:
        yield mock


def _kwargs(mock: AsyncMock) -> dict[str, Any]:
    mock.assert_awaited_once()
    assert mock.call_args.args == ()
    return mock.call_args.kwargs


class TestDefaults:
    async def test_returns_the_created_pool(self, create_pool: AsyncMock) -> None:
        pool = await build_pool(DSN, search_path="svc", max_size=4)

        assert pool is create_pool.return_value

    async def test_timeouts_default_to_ten_seconds(
        self, create_pool: AsyncMock
    ) -> None:
        await build_pool(DSN, search_path="svc", max_size=4)
        kwargs = _kwargs(create_pool)

        assert DEFAULT_CONNECT_TIMEOUT_S == 10
        assert DEFAULT_COMMAND_TIMEOUT_S == 10
        assert kwargs["timeout"] == 10
        assert kwargs["command_timeout"] == 10

    async def test_sizing_and_plain_dsn(self, create_pool: AsyncMock) -> None:
        await build_pool(DSN, search_path="svc", max_size=4)
        kwargs = _kwargs(create_pool)

        assert kwargs["dsn"] == DSN
        assert kwargs["min_size"] == 0
        assert kwargs["max_size"] == 4
        assert "password" not in kwargs
        assert "ssl" not in kwargs

    async def test_server_settings_carry_search_path_and_application_name(
        self, create_pool: AsyncMock
    ) -> None:
        await build_pool(DSN, search_path="svc", max_size=4, application_name="svc-api")

        assert _kwargs(create_pool)["server_settings"] == {
            "search_path": "svc",
            "application_name": "svc-api",
        }

    async def test_application_name_defaults_to_the_schema(
        self, create_pool: AsyncMock
    ) -> None:
        await build_pool(DSN, search_path="svc, public", max_size=4)

        settings = _kwargs(create_pool)["server_settings"]
        assert settings["application_name"] == "svc"


class TestOverrides:
    async def test_timeouts_are_overridable(self, create_pool: AsyncMock) -> None:
        await build_pool(
            DSN,
            search_path="svc",
            min_size=2,
            max_size=8,
            timeout=3.5,
            command_timeout=60,
        )
        kwargs = _kwargs(create_pool)

        assert kwargs["timeout"] == 3.5
        assert kwargs["command_timeout"] == 60
        assert kwargs["min_size"] == 2
        assert kwargs["max_size"] == 8

    async def test_command_timeout_none_disables_the_cap(
        self, create_pool: AsyncMock
    ) -> None:
        await build_pool(DSN, search_path="svc", max_size=4, command_timeout=None)
        kwargs = _kwargs(create_pool)

        assert "command_timeout" in kwargs
        assert kwargs["command_timeout"] is None

    async def test_extra_server_settings_merge_and_can_override(
        self, create_pool: AsyncMock
    ) -> None:
        await build_pool(
            DSN,
            search_path="svc",
            max_size=4,
            server_settings={"jit": "off", "application_name": "override"},
        )

        assert _kwargs(create_pool)["server_settings"] == {
            "search_path": "svc",
            "application_name": "override",
            "jit": "off",
        }


class TestInit:
    async def test_init_installs_the_jsonb_codec(self, create_pool: AsyncMock) -> None:
        await build_pool(DSN, search_path="svc", max_size=4)
        init = _kwargs(create_pool)["init"]
        conn = MagicMock()
        conn.set_type_codec = AsyncMock()

        await init(conn)

        conn.set_type_codec.assert_awaited_once()
        assert conn.set_type_codec.call_args.args == ("jsonb",)
        assert conn.set_type_codec.call_args.kwargs["schema"] == "pg_catalog"

    async def test_caller_init_runs_after_the_codec(
        self, create_pool: AsyncMock
    ) -> None:
        order: list[str] = []
        conn = MagicMock()
        conn.set_type_codec = AsyncMock(
            side_effect=lambda *a, **k: order.append("codec")
        )

        async def caller_init(c: Any) -> None:
            assert c is conn
            order.append("caller")

        await build_pool(DSN, search_path="svc", max_size=4, init=caller_init)
        await _kwargs(create_pool)["init"](conn)

        assert order == ["codec", "caller"]


class TestIamAuth:
    async def test_iam_passes_token_provider_and_tls(
        self, create_pool: AsyncMock
    ) -> None:
        with patch("fangorn.heartwood.db.iam.boto3") as mock_boto3:
            client = mock_boto3.client.return_value
            client.generate_db_auth_token.return_value = "tok"
            await build_pool(
                DSN,
                search_path="svc",
                max_size=4,
                iam_auth=True,
                region="eu-west-1",
            )
            kwargs = _kwargs(create_pool)

            assert kwargs["dsn"] == DSN
            assert kwargs["ssl"] == "require"
            assert await kwargs["password"]() == "tok"

        client.generate_db_auth_token.assert_called_once_with(
            DBHostname="db.host",
            Port=5432,
            DBUsername="svc_user",
            Region="eu-west-1",
        )
        assert kwargs["timeout"] == 10
