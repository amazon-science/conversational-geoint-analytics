"""``run_server`` hands every configured uvicorn setting to ``uvicorn.run``."""

from __future__ import annotations

from typing import Any

import pytest
import uvicorn
from starlette.applications import Starlette

from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.mcp.models import MCPServerSettings
from fangorn.heartwood.mcp.server import FangornMCP


@pytest.fixture
def uvicorn_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record ``uvicorn.run`` calls instead of starting a server."""
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        uvicorn, "run", lambda app, **kwargs: calls.append({"app": app, **kwargs})
    )
    return calls


@pytest.fixture
def settings() -> MCPServerSettings:
    return MCPServerSettings(
        host="0.0.0.0",
        port=8123,
        timeout_keep_alive=131,
        timeout_graceful_shutdown=77,
    )


class TestRunServer:
    def test_forwards_bind_and_timeouts(
        self, uvicorn_calls: list[dict[str, Any]], settings: MCPServerSettings
    ) -> None:
        run_server("pkg.server:create_app", settings, factory=True)

        assert uvicorn_calls == [
            {
                "app": "pkg.server:create_app",
                "host": "0.0.0.0",
                "port": 8123,
                "factory": True,
                "log_level": None,
                "timeout_keep_alive": 131,
                "timeout_graceful_shutdown": 77,
            }
        ]

    def test_passes_log_level_through(
        self, uvicorn_calls: list[dict[str, Any]], settings: MCPServerSettings
    ) -> None:
        run_server("pkg.server:create_app", settings, log_level="warning")

        assert uvicorn_calls[0]["log_level"] == "warning"
        assert uvicorn_calls[0]["factory"] is False


class TestFangornMCPRun:
    def test_streamable_http_uses_configured_settings(
        self, uvicorn_calls: list[dict[str, Any]], settings: MCPServerSettings
    ) -> None:
        mcp = FangornMCP(config=settings, name="test-mcp")

        mcp.run(transport="streamable-http")

        (call,) = uvicorn_calls
        assert isinstance(call["app"], Starlette)
        assert call["app"].state.mcp is mcp
        assert call["host"] == "0.0.0.0"
        assert call["port"] == 8123
        assert call["timeout_keep_alive"] == 131
        assert call["timeout_graceful_shutdown"] == 77
