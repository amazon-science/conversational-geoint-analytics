"""Readiness/startup probe coverage for MCP server Deployments.

The fangorn.mcpServer helper historically rendered roots-* Deployments with no
probes, so the kubelet marked a pod Ready on process-start — before the
streamable-http transport could serve. `helm --wait` then returned and the
Service routed traffic to a not-yet-warm pod, which CI hit as tool-call
timeouts / 401s (the review4 deploy-gate race, 2026-07-27). Every MCP server now
gets a readinessProbe + startupProbe on the unauthenticated /health route. This
pins that so a future helper edit can't silently drop the gate.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import render_aws_env

# roots-* servers render via fangorn.mcpServer. Non-MCP Deployments (xylem,
# warden, entmoot, mlflow, valkey) get their probes from _pod-template.tpl and
# are out of scope for this test.
# Every Roots server id, connector instances included, starts roots-.
MCP_NAME_MARKERS = ("roots-",)


def _is_mcp_server(name: str) -> bool:
    return any(marker in name for marker in MCP_NAME_MARKERS)


class TestMcpServerProbes:
    """Every MCP server Deployment must gate readiness on /health."""

    @pytest.fixture
    def docs(self):
        return render_aws_env("review")

    @staticmethod
    def _mcp_deployments(docs):
        return [
            d
            for d in docs
            if d.get("kind") == "Deployment"
            and _is_mcp_server(d.get("metadata", {}).get("name", ""))
        ]

    def test_render_contains_mcp_servers(self, docs):
        """Guard against a silent pass: the review render must actually contain
        MCP server Deployments, else the assertions below are vacuous."""
        assert self._mcp_deployments(docs), (
            "no MCP server Deployments rendered — the probe assertions would be "
            "vacuous; check render_aws_env value composition"
        )

    def test_every_mcp_server_has_readiness_probe_on_health(self, docs):
        """No readiness probe → pod is Ready on process-start → deploy-gate race."""
        gaps = []
        for d in self._mcp_deployments(docs):
            name = d["metadata"]["name"]
            container = d["spec"]["template"]["spec"]["containers"][0]
            probe = container.get("readinessProbe")
            if not probe or probe.get("httpGet", {}).get("path") != "/health":
                gaps.append(name)
        assert not gaps, (
            "MCP server Deployments missing a readinessProbe on /health "
            f"(Ready-on-start race): {gaps}"
        )

    def test_every_mcp_server_has_startup_probe_on_health(self, docs):
        """The startupProbe budget covers slow Python/OTEL/DuckDB starts so the
        readinessProbe's short failureThreshold doesn't kill a cold pod."""
        gaps = []
        for d in self._mcp_deployments(docs):
            name = d["metadata"]["name"]
            container = d["spec"]["template"]["spec"]["containers"][0]
            probe = container.get("startupProbe")
            if not probe or probe.get("httpGet", {}).get("path") != "/health":
                gaps.append(name)
        assert not gaps, (
            f"MCP server Deployments missing a startupProbe on /health: {gaps}"
        )

    def test_mcp_servers_have_no_liveness_probe(self, docs):
        """Liveness is deliberately out of scope: readiness is the CI gap, and a
        liveness probe on a slow MCP server risks restart loops. Pin the absence
        so it isn't added without a decision."""
        offenders = [
            d["metadata"]["name"]
            for d in self._mcp_deployments(docs)
            if d["spec"]["template"]["spec"]["containers"][0].get("livenessProbe")
        ]
        assert not offenders, (
            f"MCP servers unexpectedly carry a livenessProbe: {offenders}"
        )
