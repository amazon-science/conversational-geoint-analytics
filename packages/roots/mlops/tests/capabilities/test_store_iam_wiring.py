"""Pool wiring for :class:`CapabilitiesStore`.

``initialize()`` builds its pool through ``fangorn.heartwood.db.build_pool`` so it
inherits the shared connect/command timeouts and the jsonb codec. The factory
itself is covered in ``src/heartwood/tests/db/test_build_pool.py`` and the IAM
seam in ``src/heartwood/tests/db/test_iam.py``; this pins the pass-through — a
dropped ``iam_auth``/``region`` would silently fall back to password auth (or
drop TLS), and unit CI is the only gate since the toggle is off in dev.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import fangorn.roots.mlops.capabilities.store as store_module
from fangorn.heartwood.db import DEFAULT_COMMAND_TIMEOUT_S, DEFAULT_CONNECT_TIMEOUT_S
from fangorn.roots.mlops.capabilities.store import CapabilitiesStore

PROXY_DSN = "postgresql://capabilities_user:unused@proxy.host:5432/fangorn"


async def _factory_call(**store_kwargs) -> tuple[tuple, dict]:
    """Initialize a store against a mocked factory; return its call args."""
    store = CapabilitiesStore(dsn=PROXY_DSN, pool_size=4, **store_kwargs)
    with (
        patch.object(
            store_module, "build_pool", new_callable=AsyncMock, return_value=MagicMock()
        ) as mock_build,
        patch("asyncpg.create_pool", new_callable=AsyncMock) as mock_create,
    ):
        await store.initialize()
    mock_build.assert_awaited_once()
    mock_create.assert_not_called()
    return mock_build.call_args.args, mock_build.call_args.kwargs


async def _pool_kwargs(**store_kwargs) -> dict:
    """Initialize a store through the real factory; return create_pool's kwargs."""
    store = CapabilitiesStore(dsn=PROXY_DSN, pool_size=4, **store_kwargs)
    with (
        patch(
            "asyncpg.create_pool", new_callable=AsyncMock, return_value=MagicMock()
        ) as mock_create,
        patch("fangorn.heartwood.db.iam.boto3") as mock_boto3,
    ):
        mock_boto3.client.return_value.generate_db_auth_token.return_value = "tok"
        await store.initialize()
    mock_create.assert_awaited_once()
    return mock_create.call_args.kwargs


class TestBuiltViaFactory:
    async def test_calls_build_pool_once_with_capabilities_settings(self) -> None:
        args, kwargs = await _factory_call()

        assert args == (PROXY_DSN,)
        assert kwargs["search_path"] == "capabilities"
        assert kwargs["min_size"] == 1
        assert kwargs["max_size"] == 4
        assert kwargs["application_name"] == "roots-mlops-capabilities"

    async def test_forwards_iam_flags(self) -> None:
        _, kwargs = await _factory_call(iam_auth=True, region="eu-west-1")

        assert kwargs["iam_auth"] is True
        assert kwargs["region"] == "eu-west-1"

    async def test_iam_off_by_default(self) -> None:
        _, kwargs = await _factory_call()

        assert kwargs["iam_auth"] is False
        assert kwargs["region"] is None

    async def test_uses_factory_default_timeouts(self) -> None:
        """The #16 audit flags no capabilities query, so no override is passed."""
        _, kwargs = await _factory_call()

        assert "timeout" not in kwargs
        assert "command_timeout" not in kwargs

    def test_store_source_has_no_direct_create_pool(self) -> None:
        source = Path(inspect.getfile(store_module)).read_text()

        assert "create_pool" not in source
        assert "build_pool_kwargs" not in source


class TestIamAuthOff:
    async def test_default_passes_dsn_only(self) -> None:
        kwargs = await _pool_kwargs()

        assert kwargs["dsn"] == PROXY_DSN
        assert "password" not in kwargs
        assert "ssl" not in kwargs

    async def test_explicit_off_passes_dsn_only(self) -> None:
        kwargs = await _pool_kwargs(iam_auth=False, region="us-east-1")

        assert kwargs["dsn"] == PROXY_DSN
        assert "password" not in kwargs
        assert "ssl" not in kwargs


class TestIamAuthOn:
    async def test_forwards_iam_auth_and_region(self) -> None:
        kwargs = await _pool_kwargs(iam_auth=True, region="us-east-1")

        assert kwargs["dsn"] == PROXY_DSN
        assert callable(kwargs["password"])
        assert kwargs["ssl"] == "require"

    async def test_preserves_pool_settings(self) -> None:
        kwargs = await _pool_kwargs(iam_auth=True, region="us-east-1")

        assert kwargs["min_size"] == 1
        assert kwargs["max_size"] == 4
        assert kwargs["server_settings"]["search_path"] == "capabilities"
        assert (
            kwargs["server_settings"]["application_name"] == "roots-mlops-capabilities"
        )

    async def test_token_minted_for_the_dsn_user(self) -> None:
        store = CapabilitiesStore(
            dsn=PROXY_DSN, pool_size=4, iam_auth=True, region="eu-west-1"
        )
        with (
            patch(
                "asyncpg.create_pool", new_callable=AsyncMock, return_value=MagicMock()
            ) as mock_create,
            patch("fangorn.heartwood.db.iam.boto3") as mock_boto3,
        ):
            client = mock_boto3.client.return_value
            client.generate_db_auth_token.return_value = "tok"
            await store.initialize()
            # Invoke the provider the way asyncpg does. Whether it returns the
            # token directly or awaitably is the seam's contract (asserted in
            # src/heartwood/tests/db/test_iam.py); what this pins is that THIS
            # store's dsn/region reached it, so accept either shape.
            result = mock_create.call_args.kwargs["password"]()
            if inspect.isawaitable(result):
                result = await result
            assert result == "tok"

        client.generate_db_auth_token.assert_called_once_with(
            DBHostname="proxy.host",
            Port=5432,
            DBUsername="capabilities_user",
            Region="eu-west-1",
        )


class TestInheritedDefaults:
    async def test_pool_carries_connect_and_command_timeouts(self) -> None:
        """Without these an RDS Proxy handshake stall holds asyncpg's
        connection-creation lock for the OS TCP timeout."""
        kwargs = await _pool_kwargs()

        assert kwargs["timeout"] == DEFAULT_CONNECT_TIMEOUT_S
        assert kwargs["command_timeout"] == DEFAULT_COMMAND_TIMEOUT_S

    async def test_pool_init_registers_the_shared_jsonb_codec(self) -> None:
        """The store binds and reads jsonb as Python values, so its pool must
        carry the codec — without it asyncpg rejects a dict parameter."""
        kwargs = await _pool_kwargs()
        conn = AsyncMock()

        await kwargs["init"](conn)

        codecs = [c for c in conn.set_type_codec.call_args_list if c.args == ("jsonb",)]
        assert len(codecs) == 1
