"""Tests for DeleteEndpoint: an endpoint a capability uses is never deleted alone."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.mcp import WorkerContext

ENDPOINT = "mlops-serve-weather-abc123"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ROOTS_CAPABILITIES_POSTGRES_DSN", "postgresql://u@h/db")
    monkeypatch.setenv("ROOTS_CAPABILITIES_WARDEN_URL", "http://warden:8010")


def _capability(name: str, endpoint_name: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, endpoint_name=endpoint_name)


@pytest.fixture
def verifier():
    return MagicMock(
        isvc_exists=AsyncMock(return_value=True),
        delete_inference_service=AsyncMock(return_value=True),
    )


@pytest.fixture
def store():
    return MagicMock(
        list_for_workspace=AsyncMock(return_value=[]), fail_candidates=AsyncMock()
    )


async def _delete(verifier: MagicMock, store: MagicMock) -> list:
    from fangorn.roots.mlops.capabilities.app import app
    from fangorn.roots.mlops.capabilities.tools.delete_endpoint import delete_endpoint

    app.state.store = store
    app.state.predict = MagicMock()
    app.state.verifier = verifier
    app.state.xylem_refresh = MagicMock()
    worker = WorkerContext(
        workspace_id="ws-A", tool_call_id="tc-test", request_context=MagicMock()
    )
    with patch("fangorn.heartwood.mcp.tool.get_worker_context", return_value=worker):
        return await delete_endpoint(ctx=MagicMock(), endpoint_name=ENDPOINT)


class TestDeleteEndpoint:
    @pytest.mark.asyncio
    async def test_an_endpoint_no_capability_uses_is_deleted(self, verifier, store):
        store.list_for_workspace.return_value = [
            _capability("rainfall", "mlops-serve-rainfall-def456")
        ]

        result = await _delete(verifier, store)

        assert json.loads(result[0].text) == {
            "endpoint_name": ENDPOINT,
            "status": "deleted",
        }
        verifier.delete_inference_service.assert_awaited_once_with(ENDPOINT, "ws-A")
        # Its candidates could never be published now.
        store.fail_candidates.assert_awaited_once_with("ws-A", ENDPOINT)

    @pytest.mark.asyncio
    async def test_an_endpoint_a_capability_uses_is_refused_naming_it(
        self, verifier, store
    ):
        store.list_for_workspace.return_value = [_capability("weather", ENDPOINT)]

        with pytest.raises(McpError) as raised:
            await _delete(verifier, store)

        assert raised.value.error.data == {"error_code": "ENDPOINT_IN_USE"}
        assert "weather" in str(raised.value)
        assert "DeleteCapability" in str(raised.value)
        verifier.delete_inference_service.assert_not_awaited()
        store.fail_candidates.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("exists", "delete_error", "error_code", "fails_candidates"),
        [
            # A candidate on an endpoint already gone could never be published.
            (False, None, "INVOCATION_ERROR", True),
            (True, "mismatch", "WORKSPACE_ACCESS_DENIED", False),
            (True, httpx.ConnectError("no API server"), "INVOCATION_ERROR", False),
        ],
        ids=["absent", "another-workspace", "api-error"],
    )
    async def test_an_endpoint_it_cannot_delete_is_an_error(
        self, verifier, store, exists, delete_error, error_code, fails_candidates
    ):
        from fangorn.roots.mlops.capabilities.clients.verifier import (
            EndpointVerificationError,
        )

        verifier.isvc_exists = AsyncMock(return_value=exists)
        if delete_error == "mismatch":
            delete_error = EndpointVerificationError("not this workspace's")
        verifier.delete_inference_service = AsyncMock(side_effect=delete_error)

        with pytest.raises(McpError) as raised:
            await _delete(verifier, store)

        assert raised.value.error.data == {"error_code": error_code}
        assert store.fail_candidates.await_count == fails_candidates
