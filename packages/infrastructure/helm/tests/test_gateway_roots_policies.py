"""Every Roots connector type with an HTTPRoute must also get a
BackendTrafficPolicy.

MCP Streamable HTTP uses SSE responses; without a BackendTrafficPolicy a route
inherits Envoy's default 15s request timeout — fatal for tool calls with
external-API latency — and loses the ``_fangorn_affinity`` consistent-hash
cookie the other connectors get. The server-type lists in ``httproutes.yaml``
and ``backendtrafficpolicy.yaml`` are hand-maintained separately, so this pins
them equal: a type added to one and not the other fails here, not at runtime.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import yaml
from helm_test_helpers import HELM_ROOT

GATEWAY_TEMPLATES = HELM_ROOT / "gateway" / "templates"
HTTPROUTES = GATEWAY_TEMPLATES / "httproutes.yaml"
POLICIES = GATEWAY_TEMPLATES / "backendtrafficpolicy.yaml"

_LIST_RE = re.compile(r"\$serverTypes\s*:=\s*list\s+((?:\"[a-zA-Z]+\"\s*)+)")
_APPEND_RE = re.compile(r'append \$serverTypes "([a-zA-Z]+)"')


def _server_types(path: Path) -> set[str]:
    text = path.read_text()
    match = _LIST_RE.search(text)
    assert match, f"no $serverTypes list found in {path.name}"
    base = set(re.findall(r'"([a-zA-Z]+)"', match.group(1)))
    return base | set(_APPEND_RE.findall(text))


def test_httproute_and_policy_server_type_lists_match() -> None:
    routes = _server_types(HTTPROUTES)
    policies = _server_types(POLICIES)
    assert routes == policies, (
        "gateway HTTPRoute vs BackendTrafficPolicy server-type lists diverged — "
        f"only in httproutes: {sorted(routes - policies)}; "
        f"only in policies: {sorted(policies - routes)}. A type with a route but "
        "no policy inherits Envoy's 15s timeout and loses affinity."
    )


def test_opensearch_server_materializes_a_backendtrafficpolicy(tmp_path) -> None:
    values = tmp_path / "values.yaml"
    values.write_text(
        "roots:\n"
        "  exposeDirectRoutes: true\n"
        "  opensearch:\n"
        "    servers:\n"
        "      - name: roots-opensearch-x\n"
        "        routePath: opensearch-x\n"
        "        port: 8000\n"
    )
    result = subprocess.run(  # nosec B603 B607
        ["helm", "template", "gw", str(HELM_ROOT / "gateway"), "-f", str(values)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    names = {
        doc["metadata"]["name"]
        for doc in yaml.safe_load_all(result.stdout)
        if doc and doc.get("kind") == "BackendTrafficPolicy"
    }
    assert "roots-opensearch-x-mcp-policy" in names, sorted(names)
