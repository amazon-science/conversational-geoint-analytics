"""Guards the components.yaml ↔ Helm chart bijection contract.

Shells out to ``helm template`` against fangorn + gateway charts with
``-f components.yaml`` and asserts that only enabled components render into
Deployments / Services / ConfigMap JSON / HTTPRoutes. Also asserts the three
derivations (fangorn Deployments, server-registry JSON, gateway HTTPRoutes)
produce identical sets — the single-source-of-truth invariant.

These tests are static (no cluster, no auth). They carry the ``static``
marker and run in the always-stage ``unit-tests:integration-static`` CI
job rather than the cluster-bound ``component`` stage. (They were
previously unmarked, which meant every ``-m``-filtered CI leg silently
deselected them — they never ran anywhere.)
"""

import json
import subprocess
from pathlib import Path

import pytest
import yaml
from fixtures.components import COMPONENTS_PATH, component_enabled, find_repo_root

pytestmark = pytest.mark.static

REPO_ROOT = find_repo_root(Path(__file__).resolve())
FANGORN_CHART = REPO_ROOT / "packages/infrastructure/helm/fangorn"
GATEWAY_CHART = REPO_ROOT / "packages/infrastructure/helm/gateway"


def _helm_template(chart: Path, *extra: str) -> list[dict]:
    result = subprocess.run(
        [
            "helm",
            "template",
            "fangorn",
            str(chart),
            "-f",
            str(chart / "values.yaml"),
            "-f",
            str(COMPONENTS_PATH),
            *extra,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


@pytest.fixture(scope="module")
def fangorn_docs() -> list[dict]:
    return _helm_template(FANGORN_CHART)


@pytest.fixture(scope="module")
def gateway_docs() -> list[dict]:
    # Direct /roots/* routes are off by default; turn them on so the route set
    # can be compared with the Deployments both charts derive from components.yaml.
    return _helm_template(GATEWAY_CHART, "--set", "roots.exposeDirectRoutes=true")


def _deployment_names(docs: list[dict], known: set[str]) -> set[str]:
    prefix = "fangorn-"
    names = set()
    for doc in docs:
        if doc.get("kind") != "Deployment":
            continue
        meta_name = (doc.get("metadata") or {}).get("name", "")
        if meta_name.startswith(prefix):
            candidate = meta_name[len(prefix) :]
            if candidate in known:
                names.add(candidate)
    return names


def _registry_server_ids(docs: list[dict]) -> set[str]:
    for doc in docs:
        if doc.get("kind") != "ConfigMap":
            continue
        if (doc.get("metadata") or {}).get("name") != "fangorn-server-registry":
            continue
        servers_json = (doc.get("data") or {}).get("servers.json", "[]")
        return {entry["id"] for entry in json.loads(servers_json)}
    return set()


def _httproute_backend_names(docs: list[dict], known: set[str]) -> set[str]:
    # Restricting to ``known`` filters out platform-service routes (xylem,
    # entmoot, warden, ui, etc.) that aren't gated by components.yaml, and
    # survives future additions of new component types.
    prefix = "fangorn-"
    names = set()
    for doc in docs:
        if doc.get("kind") != "HTTPRoute":
            continue
        for rule in doc.get("spec", {}).get("rules", []):
            for ref in rule.get("backendRefs", []):
                backend_name = ref.get("name", "")
                if backend_name.startswith(prefix):
                    candidate = backend_name[len(prefix) :]
                    if candidate in known:
                        names.add(candidate)
    return names


# Base values.yaml has mlops.enabled=false, so the mlops-gated servers don't
# render even when components.yaml lists them.
#
# roots-mlops-capabilities belongs here alongside mlops and kserve: both its
# Deployment (mcp-servers.yaml) and its registry entry (configmaps.yaml) are
# guarded by `fangorn.mlopsEnabled`, because it wraps trained KServe endpoints.
# It was missing, so this test expected a Deployment the chart was never asked
# to render.
_GATED_BY_MLOPS = {
    "roots-mlops-training",
    "roots-mlops-kserve",
    "roots-mlops-capabilities",
}

# Multi-instance types: both charts declare `servers: []` in their base values
# and concrete instances live in per-environment overlays, so a base render sees
# none of them. stac and openapi entries are the type names; ESRI and OGC
# entries are instance names, which extend their type's server id
# (`roots-geospatial-esri-1`).
_OVERLAY_POPULATED = {"roots-geospatial-stac", "roots-connectors-openapi"}
_OVERLAY_INSTANCES_OF = ("roots-geospatial-esri-", "roots-geospatial-ogc-")


def _expected_in_base_render(config: dict) -> set[str]:
    return {
        name
        for name in config
        if component_enabled(config, name)
        and name.startswith("roots-")
        and name not in _GATED_BY_MLOPS
        and name not in _OVERLAY_POPULATED
        and not name.startswith(_OVERLAY_INSTANCES_OF)
    }


def test_components_yaml_drives_fangorn_chart(
    components_config: dict,
    fangorn_docs: list[dict],
) -> None:
    expected = _expected_in_base_render(components_config)
    actual = _deployment_names(fangorn_docs, set(components_config))
    assert actual == expected, (
        f"Deployment set mismatch.\n"
        f"  expected (base values): {sorted(expected)}\n"
        f"  rendered: {sorted(actual)}\n"
        f"  missing: {sorted(expected - actual)}\n"
        f"  extra: {sorted(actual - expected)}"
    )


def test_components_yaml_drives_server_registry_configmap(
    components_config: dict,
    fangorn_docs: list[dict],
) -> None:
    deployment_names = _deployment_names(fangorn_docs, set(components_config))
    registry_ids = _registry_server_ids(fangorn_docs)
    assert deployment_names == registry_ids, (
        f"Deployment set and ConfigMap set diverged — both derive from "
        f"components.yaml and must match.\n"
        f"  Deployments: {sorted(deployment_names)}\n"
        f"  ConfigMap:   {sorted(registry_ids)}"
    )


def test_components_yaml_drives_gateway_chart(
    components_config: dict,
    fangorn_docs: list[dict],
    gateway_docs: list[dict],
) -> None:
    known = set(components_config)
    deployment_names = _deployment_names(fangorn_docs, known)
    route_names = _httproute_backend_names(gateway_docs, known)
    assert deployment_names == route_names, (
        f"Fangorn Deployments and Gateway HTTPRoutes diverged — both charts "
        f"consume components.yaml and must render the same set.\n"
        f"  Deployments: {sorted(deployment_names)}\n"
        f"  HTTPRoutes:  {sorted(route_names)}\n"
        f"  missing routes: {sorted(deployment_names - route_names)}\n"
        f"  extra routes:   {sorted(route_names - deployment_names)}"
    )


def test_explicit_disable_overrides_presence(
    components_config: dict,
    fangorn_docs: list[dict],
) -> None:
    disabled_present = {
        name
        for name, entry in components_config.items()
        if (entry or {}).get("enabled") is False
    }
    rendered = _deployment_names(fangorn_docs, set(components_config))
    leaked = disabled_present & rendered
    assert not leaked, f"Explicitly-disabled components leaked into render: {leaked}"
