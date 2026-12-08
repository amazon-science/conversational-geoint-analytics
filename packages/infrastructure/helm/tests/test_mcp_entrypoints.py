"""MCP server Deployments start through their ``roots-*`` console script.

Each roots server's ``main()`` starts uvicorn through ``fangorn.heartwood.mcp.run_server``
with the configured ``timeout_keep_alive`` (125 s, above Envoy's 120 s upstream
idle timeout) and ``timeout_graceful_shutdown``. The bare ``uvicorn`` CLI skips
``main()`` and keeps uvicorn's 5 s keep-alive, so Envoy can reuse a connection
uvicorn already reaped and the client sees an intermittent ``503 UC``. A
bare-``uvicorn`` command gets ``--timeout-keep-alive`` from
``global.serverKeepAliveSeconds``, appended by the chart; an args list may not
set it.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import render_aws_env

# Every Roots server id starts roots- (test_roots_server_ids.py).
MCP_NAME_MARKERS = ("roots-",)


def _mcp_containers(docs: list[dict]) -> dict[str, dict]:
    return {
        d["metadata"]["name"]: d["spec"]["template"]["spec"]["containers"][0]
        for d in docs
        if d.get("kind") == "Deployment"
        and any(m in d.get("metadata", {}).get("name", "") for m in MCP_NAME_MARKERS)
    }


class TestMcpServerEntrypoints:
    @pytest.fixture
    def containers(self) -> dict[str, dict]:
        return _mcp_containers(render_aws_env("review"))

    def test_render_contains_analytics_and_capabilities(self, containers):
        """Guard against a vacuous pass: the two formerly-CLI servers render."""
        names = " ".join(containers)
        assert "analytics" in names
        assert "capabilities" in names

    def test_no_bare_uvicorn_without_keep_alive(self, containers):
        offenders = [
            name
            for name, container in containers.items()
            if container.get("command", [None])[0] == "uvicorn"
            and "--timeout-keep-alive" not in container.get("args", [])
        ]
        assert not offenders, (
            "MCP servers launched via the uvicorn CLI with its 5s default "
            f"keep-alive (use the roots-* console script): {offenders}"
        )
