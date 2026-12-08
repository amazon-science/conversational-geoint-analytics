"""Tests for the worker process entry point."""

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.tool_policy import ToolPolicyEnforcer
from fangorn.entmoot.worker_main import run_worker
from fangorn.heartwood.db import SchemaNotMigratedError


class TestRunWorker:
    @pytest.mark.asyncio
    async def test_initializes_all_dependencies(self):
        """Verifies that run_worker initializes Valkey, Postgres, HTTP pool."""
        mock_valkey = AsyncMock()
        mock_valkey.initialize = AsyncMock()
        mock_valkey.close = AsyncMock()

        mock_store = AsyncMock()
        mock_store.initialize = AsyncMock()
        mock_store.close = AsyncMock()

        mock_pool = AsyncMock()
        mock_pool.initialize = AsyncMock()
        mock_pool.close = AsyncMock()
        mock_pool.http_client = MagicMock()

        mock_session_store = AsyncMock()
        mock_session_store.initialize = AsyncMock()
        mock_session_store.close = AsyncMock()

        mock_llm_settings_store = AsyncMock()
        mock_llm_settings_store.initialize = AsyncMock()
        mock_llm_settings_store.close = AsyncMock()

        mock_offload_storage = AsyncMock()
        mock_offload_storage.initialize = AsyncMock()
        mock_offload_storage.close = AsyncMock()

        mock_script_store = AsyncMock()
        mock_script_store.initialize = AsyncMock()
        mock_script_store.close = AsyncMock()

        mock_alert_store = AsyncMock()
        mock_alert_store.initialize = AsyncMock()
        mock_alert_store.close = AsyncMock()

        mock_worker = AsyncMock()
        mock_worker.start = AsyncMock()
        mock_worker.request_shutdown = MagicMock()

        db_pool = MagicMock()
        db_pool.close = AsyncMock()

        with (
            patch(
                "fangorn.entmoot.worker_main.build_pool",
                AsyncMock(return_value=db_pool),
            ) as mock_build_pool,
            patch("fangorn.entmoot.worker_main.ValkeyClient", return_value=mock_valkey),
            patch(
                "fangorn.entmoot.worker_main.PostgresAgentStore",
                return_value=mock_store,
            ),
            patch(
                "fangorn.entmoot.worker_main.PostgresLLMSettingsStore",
                return_value=mock_llm_settings_store,
            ),
            patch(
                "fangorn.entmoot.worker_main.PostgresSessionStore",
                return_value=mock_session_store,
            ),
            patch(
                "fangorn.entmoot.worker_main.PostgresOffloadStorage",
                return_value=mock_offload_storage,
            ),
            patch(
                "fangorn.entmoot.worker_main.PostgresScriptStore",
                return_value=mock_script_store,
            ),
            patch(
                "fangorn.entmoot.worker_main.PostgresAlertStore",
                return_value=mock_alert_store,
            ),
            patch("fangorn.entmoot.worker_main.ClientPool", return_value=mock_pool),
            patch(
                "fangorn.entmoot.worker_main.WorkerLoop", return_value=mock_worker
            ) as mock_worker_cls,
            patch("fangorn.entmoot.worker_main.shutdown_tracing"),
        ):
            await run_worker()

        mock_valkey.initialize.assert_awaited_once()
        # One pool for the process; the schema-owning stores assert their tables.
        mock_build_pool.assert_awaited_once()
        mock_session_store.initialize.assert_awaited_once()
        mock_offload_storage.initialize.assert_awaited_once()
        db_pool.close.assert_awaited_once()
        mock_pool.initialize.assert_awaited_once()
        mock_worker.start.assert_awaited_once()
        # The offload storage the composition root built must be the one the
        # WorkerLoop receives (and ultimately threads to chat executors).
        assert (
            mock_worker_cls.call_args.kwargs["offload_storage"] is mock_offload_storage
        )
        assert (
            mock_worker_cls.call_args.kwargs["llm_settings_store"]
            is mock_llm_settings_store
        )
        # The tool rate limits the composition root built must reach the worker, or
        # no limit applies to any agent it runs.
        assert isinstance(
            mock_worker_cls.call_args.kwargs["tool_policy"], ToolPolicyEnforcer
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "failing", ["PostgresSessionStore", "PostgresOffloadStorage"]
    )
    async def test_unmigrated_schema_fails_startup(self, failing: str) -> None:
        """A store's SchemaNotMigratedError aborts the worker before it starts."""
        components = [
            "ValkeyClient",
            "PostgresAgentStore",
            "PostgresLLMSettingsStore",
            "PostgresSessionStore",
            "PostgresOffloadStorage",
            "PostgresScriptStore",
            "PostgresAlertStore",
            "ClientPool",
        ]
        mocks = {name: AsyncMock() for name in components}
        mocks["ClientPool"].http_client = MagicMock()
        mocks[failing].initialize.side_effect = SchemaNotMigratedError(
            ["entmoot.missing"], owner=failing
        )
        mock_worker = AsyncMock()
        db_pool = MagicMock()
        db_pool.close = AsyncMock()

        with ExitStack() as stack:
            stack.enter_context(
                patch(
                    "fangorn.entmoot.worker_main.build_pool",
                    AsyncMock(return_value=db_pool),
                )
            )
            for name, mock in mocks.items():
                stack.enter_context(
                    patch(f"fangorn.entmoot.worker_main.{name}", return_value=mock)
                )
            stack.enter_context(
                patch(
                    "fangorn.entmoot.worker_main.WorkerLoop", return_value=mock_worker
                )
            )
            stack.enter_context(patch("fangorn.entmoot.worker_main.shutdown_tracing"))
            with pytest.raises(SchemaNotMigratedError, match="make db-migrate"):
                await run_worker()

        mock_worker.start.assert_not_awaited()
        # The shared pool opened before the failure is still torn down.
        db_pool.close.assert_awaited_once()
