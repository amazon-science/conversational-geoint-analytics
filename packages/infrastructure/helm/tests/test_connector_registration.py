"""Every connector that DEPLOYS must also be REGISTERABLE.

A connector renders through two independent per-type blocks: `mcp-servers.yaml`
(Deployment + Service) and the `serverRegistryServers` helper in `configmaps.yaml`
(the `servers.json` that `register-servers.sh` POSTs to Xylem). The two lists are
hand-maintained and duplicated per type, so a type can be added to one and
forgotten in the other — which is exactly what happened to `opensearch`: it
deployed but was absent from `servers.json`, so it could never register.

This pins the invariant for EVERY connector type the chart iterates, not just the
two an operator brings themselves: if a type gets a Deployment, its id must also
be in `servers.json`. Until the per-type iteration is made dynamic (see the
tracked follow-up), this parametrized guard catches any newly half-wired type the
moment its two blocks drift.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml
from helm_test_helpers import CHART_PATH, COMPONENTS_FILE, helm_template_with_values

_RES = {
    "requests": {"cpu": "100m", "memory": "128Mi"},
    "limits": {"cpu": "100m", "memory": "128Mi"},
}
_GLOBALS = {
    "global": {
        "imageRegistry": "r",
        "pythonRepository": "p",
        "pythonImageTag": "t",
        "predictorRepository": "x",
        "predictorImageTag": "t",
        "uiRepository": "u",
        "uiImageTag": "t",
    }
}

# Every ``roots.<key>`` the two per-type blocks iterate: (key, MLOps-gated,
# expected tool_group). The tool_group is what the SDK filters on to decide
# whether a connector appears in ``data.sources`` — ``data-layers`` for external
# connectors, ``capabilities`` for the capabilities server, and unset for the
# in-platform compute servers. A missing/wrong tag deploys-but-unreachable, the
# same failure class as the opensearch registration bug one field deeper.
# ``test_iterated_types_match_mcp_servers`` derives the set the chart actually
# iterates and asserts it equals this list's keys, so a newly added type cannot
# silently escape the guard.
_TYPES: list[tuple[str, bool, str | None]] = [
    ("esri", False, "data-layers"),
    ("ogc", False, "data-layers"),
    ("geospatial", False, None),
    ("analytics", False, None),
    ("location", False, None),
    ("artifacts", False, None),
    ("spatialAnalytics", False, None),
    ("opensearch", False, "data-layers"),
    ("stac", False, "data-layers"),
    ("textAnalysis", False, None),
    ("openapi", False, "data-layers"),
    ("mlops", True, None),
    ("kserve", True, None),
    ("capabilities", True, "capabilities"),
]


def _server(name: str) -> dict:
    return {
        "name": name,
        "routePath": name.replace("roots-", ""),
        "resources": _RES,
    }


def _render(values_key: str, server: dict, *, mlops_gated: bool) -> list[dict]:
    components = yaml.safe_load(COMPONENTS_FILE.read_text())
    components.setdefault("components", {})[server["name"]] = {}
    values = {**_GLOBALS, **components, "roots": {values_key: {"servers": [server]}}}
    if mlops_gated:
        # components.yaml ships ``features.mlops`` disabled; the mlops/kserve/
        # capabilities Deployment AND registry blocks are both mlops-gated, so
        # the invariant is only exercised with the subsystem switched on.
        values["features"] = {
            **components.get("features", {}),
            "mlops": {"enabled": True},
        }
        values["mlops"] = {"enabled": True}
    return helm_template_with_values(values)


def _deploy_names(docs: list[dict]) -> set[str]:
    return {d["metadata"]["name"] for d in docs if d.get("kind") == "Deployment"}


def _registry_servers(docs: list[dict]) -> list[dict]:
    """The server entries in the fangorn-server-registry ConfigMap's servers.json."""
    for d in docs:
        if d.get("kind") == "ConfigMap" and "server-registry" in (
            d.get("metadata", {}).get("name", "")
        ):
            return json.loads(d["data"]["servers.json"])
    raise AssertionError("no server-registry ConfigMap rendered")


def _registry_server_ids(docs: list[dict]) -> set[str]:
    """The server ids in the fangorn-server-registry ConfigMap's servers.json."""
    return {s["id"] for s in _registry_servers(docs)}


def _container(docs: list[dict], name: str) -> dict:
    for d in docs:
        if d.get("kind") == "Deployment" and name in d["metadata"]["name"]:
            return d["spec"]["template"]["spec"]["containers"][0]
    raise AssertionError(f"no Deployment container for {name}")


class TestBroughtConnectorsRegister:
    @pytest.mark.parametrize("values_key,mlops_gated,expected_tool_group", _TYPES)
    def test_deployed_type_is_registered(
        self, values_key: str, mlops_gated: bool, expected_tool_group: str | None
    ):
        name = f"roots-{values_key.lower()}-probe"
        docs = _render(values_key, _server(name), mlops_gated=mlops_gated)

        # A rendered Deployment is the precondition — without it the invariant is
        # vacuously true and the test proves nothing, so assert it explicitly.
        assert any(name in n for n in _deploy_names(docs)), (
            f"{values_key}: no Deployment rendered — the guard can't prove the "
            f"invariant (check the type's gating or minimal server shape)"
        )
        server = next((s for s in _registry_servers(docs) if s["id"] == name), None)
        assert server is not None, (
            f"{values_key}: deployed but absent from the server-registry "
            f"servers.json — register-servers would never register it (the "
            f"opensearch half-wiring bug class)"
        )

        # The tool_group is load-bearing: the SDK filters on it, so a data-layers
        # connector registered without the tag deploys-but-never-appears in
        # data.sources. Pin it per type, one field deeper than id.
        actual = server.get("tool_group")
        assert actual == expected_tool_group, (
            f"{values_key}: registry tool_group is {actual!r}, expected "
            f"{expected_tool_group!r} — a data source without 'data-layers' is "
            f"registered but never reachable via dir(data.sources)"
        )

        # A type missing its ``typeDefaults`` block in ``_helpers.tpl`` renders a
        # container with no command and an EMPTY-named S3 env var (the fall-through
        # default) — deploys but crashes. Prove the block exists for every type.
        container = _container(docs, name)
        assert container.get("command"), (
            f"{values_key}: no command (missing typeDefaults)"
        )
        env_names = [e.get("name", "") for e in container.get("env", [])]
        assert "" not in env_names, (
            f"{values_key}: an env var rendered with an empty name — its "
            f"``typeDefaults.s3EnvVar`` is unset in _helpers.tpl"
        )

    def test_opensearch_regression(self):
        # The original bug: opensearch had a Deployment block but no
        # serverRegistryServers entry, so it deployed and never registered.
        name = "roots-opensearch-regression"
        docs = _render("opensearch", _server(name), mlops_gated=False)
        assert any(name in n for n in _deploy_names(docs))
        assert name in _registry_server_ids(docs)

    def test_iterated_types_match_mcp_servers(self):
        """The tested list is hand-maintained; derive the set the chart actually
        iterates from mcp-servers.yaml so a type added to the chart but not here
        (or vice versa) fails instead of silently escaping the guard."""
        text = (CHART_PATH / "templates" / "mcp-servers.yaml").read_text()
        # The values keys the chart iterates (roots.<key>.servers) — camelCase,
        # unlike the hyphenated "type" arg passed to the helper for some types.
        rendered = set(re.findall(r"\.Values\.roots\.([a-zA-Z]+)\.servers", text))
        tested = {key for key, _, _ in _TYPES}
        assert rendered == tested, (
            f"in mcp-servers.yaml but untested: {sorted(rendered - tested)}; "
            f"tested but not iterated by mcp-servers.yaml: {sorted(tested - rendered)}"
        )
