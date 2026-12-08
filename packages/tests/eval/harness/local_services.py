"""Local service manager for eval without a cluster.

Starts MCP servers as local processes WITHOUT auth and provides Strands
MCPClient connections to them. No k8s, no Keycloak, no Warden — just
real tools running locally.

Usage:
    async with LocalServices() as services:
        agent = Agent(tools=services.tool_providers, ...)
        result = agent("Find fire stations near the Pentagon")
"""

from __future__ import annotations

import asyncio
import getpass
import os
import signal
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass, field
from typing import Any

from strands.tools.mcp import MCPClient


@dataclass
class ServerSpec:
    """Specification for a locally-running MCP server."""

    name: str
    app_module: str
    tools_module: str
    port: int
    env_overrides: dict[str, str] = field(default_factory=dict)


# Servers that run locally with just an S3 bucket
DEFAULT_SERVERS = [
    ServerSpec(
        name="geospatial",
        app_module="fangorn.roots.geospatial.geoprocessing.app",
        tools_module="fangorn.roots.geospatial.geoprocessing.tools",
        port=9002,
    ),
    ServerSpec(
        name="analytics",
        app_module="fangorn.roots.platform.analytics.app",
        tools_module="fangorn.roots.platform.analytics.tools",
        port=9003,
    ),
]


def _server_script(spec: ServerSpec) -> str:
    """Generate Python script to start a server without auth.

    Monkey-patches get_request_context() to always return a dev context
    so MCP tools work without Keycloak/Warden.
    """
    return textwrap.dedent(f"""\
        import importlib
        import uvicorn
        from {spec.app_module} import app
        importlib.import_module("{spec.tools_module}")

        # Patch: make get_request_context always return a dev context
        from fangorn.heartwood import RequestContext
        import fangorn.heartwood.mcp.http_auth_middleware as auth_mod

        _dev_ctx = RequestContext(
            principal_id="eval-user",
            workspace_id="eval-workspace",
            token="dev-token",
        )
        auth_mod.get_request_context = lambda: _dev_ctx

        starlette_app = app.create_platform_app(warden_client=None)
        uvicorn.run(starlette_app, host="0.0.0.0", port={spec.port}, log_level="warning")
    """)


class LocalServices:
    """Manages local MCP server processes for eval.

    Starts servers with warden_client=None (no auth middleware).
    Provides Strands MCPClient instances as tool providers.
    """

    def __init__(
        self,
        servers: list[ServerSpec] | None = None,
        s3_bucket: str | None = None,
    ) -> None:
        self._servers = servers or DEFAULT_SERVERS
        # The dev bucket convention: fangorn-dev-local-<user> (see AGENTS.md).
        self._s3_bucket = s3_bucket or os.environ.get(
            "S3_BUCKET", f"fangorn-dev-local-{getpass.getuser()}"
        )
        self._clients: list[MCPClient] = []
        self._processes: list[subprocess.Popen] = []

    async def __aenter__(self) -> LocalServices:
        await self.start()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.stop()

    async def start(self) -> None:
        """Start all MCP servers and create Strands clients."""
        for spec in self._servers:
            self._start_server(spec)

        await self._wait_for_ready()

        for spec in self._servers:
            client = self._create_client(spec)
            self._clients.append(client)
        # Don't call __enter__ — Strands Agent manages MCPClient lifecycle

    async def stop(self) -> None:
        """Stop all servers."""
        self._clients.clear()

        for proc in self._processes:
            try:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._processes.clear()

    @property
    def tool_providers(self) -> list[MCPClient]:
        """Strands tool providers connected to local MCP servers."""
        return self._clients

    def _start_server(self, spec: ServerSpec) -> None:
        """Start one MCP server as a subprocess (no auth)."""
        env = os.environ.copy()
        env.update({
            f"ROOTS_{spec.name.upper()}_S3_BUCKET": self._s3_bucket,
            f"ROOTS_{spec.name.upper()}_S3_PREFIX": "eval",
            f"ROOTS_{spec.name.upper()}_WARDEN_URL": "http://noop",
            f"ROOTS_{spec.name.upper()}_PORT": str(spec.port),
            "OTEL_SDK_DISABLED": "true",
        })
        env.update(spec.env_overrides)

        script = _server_script(spec)
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self._processes.append(proc)

    async def _wait_for_ready(self, timeout: float = 30.0) -> None:
        """Wait for all servers to accept MCP connections."""
        import httpx

        deadline = time.time() + timeout
        for spec in self._servers:
            url = f"http://localhost:{spec.port}/mcp"
            ready = False
            while time.time() < deadline and not ready:
                try:
                    async with httpx.AsyncClient() as client:
                        resp = await client.post(
                            url,
                            json={
                                "jsonrpc": "2.0",
                                "id": 0,
                                "method": "initialize",
                                "params": {
                                    "protocolVersion": "2025-03-26",
                                    "capabilities": {},
                                    "clientInfo": {
                                        "name": "eval-probe",
                                        "version": "0.1",
                                    },
                                },
                            },
                            headers={
                                "Content-Type": "application/json",
                                "Accept": "application/json",
                            },
                            timeout=3.0,
                        )
                        if resp.status_code == 200:
                            ready = True
                except Exception:
                    pass
                if not ready:
                    await asyncio.sleep(0.5)

            if not ready:
                raise TimeoutError(
                    f"Server {spec.name} on port {spec.port} failed to start within {timeout}s"
                )

    def _create_client(self, spec: ServerSpec) -> MCPClient:
        """Create a Strands MCPClient for a local server.

        Returns an unstarted client — Strands Agent starts it on construction.
        """
        from mcp.client.streamable_http import streamablehttp_client

        url = f"http://localhost:{spec.port}/mcp"

        return MCPClient(
            lambda u=url: streamablehttp_client(u),
            prefix=spec.name,
        )
