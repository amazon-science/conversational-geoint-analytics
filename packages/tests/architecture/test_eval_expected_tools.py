"""Every tool an eval dataset expects exists.

``expected_tools`` in ``packages/tests/eval/datasets/*.yaml`` is ground truth the
LLM judge scores trajectories against. Evals only run against a live cluster, so
a tool renamed or removed in code leaves a stale name that unit CI never sees —
the judge just quietly mis-scores. This resolves each name statically against
where tools are declared:

- ``roots-<server>_<Tool>`` — an ``@app.tool(name="<Tool>")`` in the package
  behind the ``roots-<server>`` entry point (each Roots domain's ``pyproject.toml``).
- ``xylem-workspace_<Tool>`` — a ``name="<Tool>"`` in ``xylem/api/mcp``.
- ``entmoot-local_<Tool>`` — ``LOCAL_TOOL_NAMES``.
- A bare server id (``roots-geospatial-geoprocessing``) — "some tool on this server".
- ESRI/OGC connector instances (``roots-geospatial-esri-1``, ``roots-geospatial-ogc-noaa``) — their
  tools are discovered from the remote service at registration, so only the
  server id is checked, against ``config/components.yaml``.

Run with:
    uv run pytest packages/tests/architecture/
"""

from __future__ import annotations

import re
import tomllib
from functools import cache
from pathlib import Path

import yaml

from fangorn.entmoot.domain.local_tool_suites import LOCAL_TOOL_NAMES

REPO_ROOT = Path(__file__).resolve().parents[3]
DATASETS = REPO_ROOT / "packages/tests/eval/datasets"
#: Each Roots domain project directory (``packages/roots/<domain>``).
ROOTS_DOMAINS = sorted(
    p.parent for p in REPO_ROOT.glob("packages/roots/*/pyproject.toml")
)
XYLEM_MCP = REPO_ROOT / "src/xylem/fangorn/xylem/api/mcp"
COMPONENTS = REPO_ROOT / "packages/infrastructure/config/components.yaml"

# Written by the eval auditor (harness/auditor) as unreviewed proposals; its
# names are checked when a scenario is promoted into a curated dataset.
UNCURATED_DATASETS = {"candidate_scenarios.yaml"}
# Tools the agent framework provides rather than an MCP server.
FRAMEWORK_TOOLS = {
    "skills": "Strands AgentSkills plugin (entmoot chat executor skills_util)",
    "spawn": "the chat lead's worker tool (entmoot chat executor spawn.py)",
}
# Roots servers that declare no ``@app.tool(name=...)`` of their own.
NO_STATIC_TOOLS = {
    "roots-geospatial-esri": "registers each ArcGIS service's tools dynamically (esri/app.py)",
    "roots-mlops-predictor": "the KServe model server, not an MCP server",
}
# Connector types whose instances' tools come from the remote service.
DISCOVERED_TOOL_CONNECTORS = ("roots-geospatial-esri-", "roots-geospatial-ogc-")

_ROOTS_TOOL = re.compile(r"@\w+\.tool\(\s*name=[\"']([A-Za-z0-9_]+)[\"']")
_XYLEM_TOOL = re.compile(r"\bname=[\"']([A-Z][A-Za-z0-9]+)[\"']")


def _server_module(project: Path, entry_point: str) -> str:
    """The server module an entry point runs, one level below its domain package.

    ``fangorn.roots.geospatial.ogc.server:main`` in the project shipping
    ``fangorn.roots.geospatial`` is the ``fangorn.roots.geospatial.ogc`` server.
    """
    find = tomllib.loads((project / "pyproject.toml").read_text())["tool"][
        "setuptools"
    ]["packages"]["find"]
    (domain,) = (pattern.rstrip("*") for pattern in find["include"])
    module = entry_point.split(":")[0]
    assert module.startswith(f"{domain}."), f"{entry_point} is not in {domain}"
    return f"{domain}.{module.removeprefix(f'{domain}.').split('.')[0]}"


@cache
def _declared_tools() -> dict[str, frozenset[str]]:
    """Server id → tool names declared in code."""
    servers: dict[str, frozenset[str]] = {}
    scripts = [
        (project, server_id, entry_point)
        for project in ROOTS_DOMAINS
        for server_id, entry_point in tomllib
        .loads((project / "pyproject.toml").read_text())["project"]
        .get("scripts", {})
        .items()
    ]
    for project, server_id, entry_point in scripts:
        package = project.joinpath(*_server_module(project, entry_point).split("."))
        assert package.is_dir(), f"{server_id}: no server package at {package}"
        files = package.rglob("*.py")
        servers[server_id] = frozenset(
            name for file in files for name in _ROOTS_TOOL.findall(file.read_text())
        )
    servers["xylem-workspace"] = frozenset(
        name
        for file in XYLEM_MCP.rglob("*.py")
        for name in _XYLEM_TOOL.findall(file.read_text())
    )
    servers["entmoot-local"] = frozenset(
        name.removeprefix("entmoot-local_") for name in LOCAL_TOOL_NAMES
    )
    return servers


@cache
def _discovered_tool_servers() -> frozenset[str]:
    components = yaml.safe_load(COMPONENTS.read_text())["components"]
    return frozenset(c for c in components if c.startswith(DISCOVERED_TOOL_CONNECTORS))


def _resolves(name: str) -> bool:
    if name in FRAMEWORK_TOOLS:
        return True
    server, _, tool = name.partition("_")
    if server in _discovered_tool_servers():
        return True
    declared = _declared_tools().get(server)
    return declared is not None and (not tool or tool in declared)


def _expected_tools() -> list[tuple[str, str, str]]:
    """``(dataset, scenario id, tool)`` for every curated expectation."""
    found = []
    for path in sorted(DATASETS.glob("*.yaml")):
        if path.name in UNCURATED_DATASETS:
            continue
        data = yaml.safe_load(path.read_text())
        scenarios = data.get("scenarios", []) if isinstance(data, dict) else data
        for scenario in scenarios or []:
            for tool in scenario.get("expected_tools") or []:
                found.append((path.name, scenario.get("id", "?"), tool))
    return found


def test_every_expected_tool_is_declared():
    stale = [
        f"{ds}::{sid} {tool}"
        for ds, sid, tool in _expected_tools()
        if not _resolves(tool)
    ]
    assert stale == [], (
        "rename to the tool's current name (or drop it) — and check the "
        "scenario's other ground truth while you're there"
    )


def test_the_registry_sees_the_tools():
    """Sentinel: a discovery bug must fail loudly, not resolve nothing."""
    tools = _declared_tools()
    assert "RunSQLQuery" in tools["roots-platform-analytics"]
    assert "FindHotspots" in tools["roots-geospatial-spatial-analytics"]
    # Every Roots server's tools are found, not only one domain's.
    empty = sorted(
        server
        for server, names in tools.items()
        if server.startswith("roots-") and server not in NO_STATIC_TOOLS and not names
    )
    assert not empty, f"no tools found for {empty}"
    assert "SearchTools" in tools["xylem-workspace"]
    assert "SaveScript" in tools["entmoot-local"]
    assert "roots-geospatial-esri-1" in _discovered_tool_servers()
    assert len(_expected_tools()) > 50


def test_a_renamed_tool_would_be_caught():
    assert not _resolves("roots-geospatial-spatial-analytics_DensityAnalysis")
    assert not _resolves("roots-nonexistent_Anything")
    # A tool resolves against its own server, not every server in its domain.
    assert not _resolves("roots-geospatial-ogc_FindHotspots")
    assert _resolves("roots-geospatial-spatial-analytics_FindHotspots")
