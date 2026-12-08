"""No-egress mode: connectors.externalDataEnabled gates external connectors.

A connector tagged `external: true` in config/components.yaml reaches a public
internet host. An environment with no public egress sets
`connectors.externalDataEnabled: false`, and every such connector must then be
dropped from the render — Deployment AND HTTPRoute — while internal connectors
keep running. The default (flag unset/true) leaves everything on, so existing
environments are unchanged.

This pins the single switch (fangorn.componentEnabled / gateway.componentEnabled)
so a future helper edit can't silently start deploying an external connector
into a no-egress environment.
"""

from __future__ import annotations

import subprocess  # nosec B404
import tempfile
from pathlib import Path

import yaml
from helm_test_helpers import CHART_PATH, COMPONENTS_FILE, helm_template_with_values

# The gateway chart sits beside the fangorn chart.
GATEWAY_CHART = CHART_PATH.parent / "gateway"

# A minimal but valid resource block — MCP servers fail to render without one.
_RES = {
    "requests": {"cpu": "100m", "memory": "128Mi"},
    "limits": {"cpu": "100m", "memory": "128Mi"},
}

# Globals the chart requires to render at all.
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


def _components() -> dict:
    return yaml.safe_load(COMPONENTS_FILE.read_text())


# Sentinel distinguishing "connectors key omitted entirely" from "key present
# with a null value" — the latter is the real regression (envsubst renders
# ${FANGORN_CONNECTORS_EXTERNAL} to null on environments without a deployment config,
# and a naive helper read that as "disable").
_OMIT = object()


def _render(external_enabled=_OMIT) -> list[dict]:
    """Render with one external (stac) + one internal (analytics)
    connector. `external_enabled`: _OMIT = no connectors key at all; None = key
    present but null; True/False = explicit."""
    values = {
        **_GLOBALS,
        **_components(),
        "roots": {
            "stac": {
                "servers": [
                    {
                        "name": "roots-geospatial-stac",
                        "routePath": "stac",
                        "resources": _RES,
                    }
                ]
            },
            "analytics": {
                "servers": [
                    {
                        "name": "roots-platform-analytics",
                        "routePath": "an",
                        "resources": _RES,
                    }
                ]
            },
        },
    }
    if external_enabled is not _OMIT:
        values["connectors"] = {"externalDataEnabled": external_enabled}
    return helm_template_with_values(values)


def _server_names(docs: list[dict]) -> set[str]:
    names = set()
    for d in docs:
        if d.get("kind") == "Deployment":
            names.add(d.get("metadata", {}).get("name", ""))
    return names


class TestConnectorEgress:
    def test_external_connector_renders_when_connectors_key_omitted(self):
        # No connectors block at all → today's behavior, external present.
        names = _server_names(_render(_OMIT))
        assert any("stac" in n for n in names)
        assert any("analytics" in n for n in names)

    def test_external_connector_renders_when_value_is_null(self):
        # THE REGRESSION. On an environment without a deployment config,
        # `externalDataEnabled: ${FANGORN_CONNECTORS_EXTERNAL}` envsubst's to a
        # YAML null. A naive helper (hasKey && not value) read that as "disable"
        # and dropped every external connector on integ/review/prod. Only an
        # explicit boolean false may disable.
        names = _server_names(_render(None))
        assert any("stac" in n for n in names), (
            "a null externalDataEnabled disabled an external connector — this "
            "would silently drop connectors on every env without a deployment config"
        )

    def test_external_connector_renders_when_explicitly_enabled(self):
        names = _server_names(_render(True))
        assert any("stac" in n for n in names)

    def test_no_egress_drops_the_external_connector(self):
        names = _server_names(_render(False))
        assert not any("stac" in n for n in names), (
            "external connector rendered in no-egress mode — it would try to "
            "reach a public host with no egress and fail"
        )

    def test_no_egress_keeps_internal_connectors(self):
        # The platform must still run its internal services with no egress.
        names = _server_names(_render(False))
        assert any("analytics" in n for n in names)

    def test_components_file_tags_the_known_external_connectors(self):
        # If a new external connector is added without the tag, it would leak
        # into a no-egress deploy. Pin the set we know reaches the internet.
        components = _components()["components"]
        for name in [
            "roots-geospatial-stac",
            "roots-geospatial-esri-1",
            "roots-geospatial-esri-2",
            "roots-geospatial-ogc-usgs",
            "roots-geospatial-ogc-noaa",
        ]:
            assert components.get(name, {}).get("external") is True, (
                f"{name} reaches a public host but is not tagged external: true"
            )

    def test_internal_connectors_are_not_tagged_external(self):
        components = _components()["components"]
        for name in [
            "roots-platform-analytics",
            "roots-platform-artifacts",
            "roots-geospatial-geoprocessing",
            "roots-mlops-capabilities",
            "roots-mlops-training",
            "roots-mlops-kserve",
            "roots-geospatial-spatial-analytics",
        ]:
            assert "external" not in components.get(name, {}), (
                f"{name} is internal but tagged external — it would be dropped "
                "in no-egress mode"
            )


def _gateway_route_names(external_enabled=_OMIT) -> set[str]:
    """Render the gateway chart and return its roots-* HTTPRoute names."""
    values = {
        **_components(),
        "roots": {
            "exposeDirectRoutes": True,
            "stac": {
                "servers": [{"name": "roots-geospatial-stac", "routePath": "stac"}]
            },
            "analytics": {
                "servers": [{"name": "roots-platform-analytics", "routePath": "an"}]
            },
        },
    }
    if external_enabled is not _OMIT:
        values["connectors"] = {"externalDataEnabled": external_enabled}
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.dump(values, f)
        vals_path = f.name
    try:
        out = subprocess.run(  # nosec B607
            ["helm", "template", "g", str(GATEWAY_CHART), "-f", vals_path],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout
    finally:
        Path(vals_path).unlink(missing_ok=True)
    return {
        d["metadata"]["name"]
        for d in yaml.safe_load_all(out)
        if d and d.get("kind") == "HTTPRoute" and "roots" in d["metadata"]["name"]
    }


class TestGatewayRoutesRespectEgress:
    """A real render of the gateway chart — not a substring check. A drift
    between the two componentEnabled helpers would leave an HTTPRoute for an
    external connector after its Deployment is gone (a route to nothing); this
    catches that by rendering both states."""

    def test_external_route_present_by_default(self):
        assert any("stac" in n for n in _gateway_route_names(_OMIT))

    def test_external_route_present_when_value_is_null(self):
        # Same regression as the platform chart: a null must not disable.
        assert any("stac" in n for n in _gateway_route_names(None))

    def test_no_egress_drops_the_external_route(self):
        names = _gateway_route_names(False)
        assert not any("stac" in n for n in names), (
            "external connector's HTTPRoute survived no-egress mode — a route "
            "to a Deployment the platform chart dropped"
        )

    def test_no_egress_keeps_the_internal_route(self):
        assert any("-an" in n for n in _gateway_route_names(False))


# The layer the helper tests above skip: how values.yaml.tpl renders through the
# REAL envsubst before helm ever sees it. The helper tests pass a Python bool
# straight to `helm template`, so they cannot catch a template that fails to
# produce that bool. GNU envsubst does NOT honour the shell `${VAR:-default}`
# form — it leaves the whole token literal — so a `:-true` here would ship the
# string "${FANGORN_CONNECTORS_EXTERNAL:-true}" even when the var is false, and
# no-egress mode would silently keep every external connector on. These pin the
# envsubst render itself.
_VALUES_TPL = CHART_PATH / "values.yaml.tpl"


def _envsubst_tpl(env: dict[str, str]) -> str:
    """Render values.yaml.tpl through the real GNU envsubst with `env` set."""
    if not _VALUES_TPL.exists():
        import pytest

        pytest.skip(f"values.yaml.tpl missing at {_VALUES_TPL}")
    result = subprocess.run(  # nosec B607
        ["envsubst"],
        stdin=_VALUES_TPL.open("rb"),
        capture_output=True,
        env={"PATH": "/usr/bin:/usr/local/bin:/bin", **env},
        check=True,
        timeout=30,
    )
    return result.stdout.decode()


class TestValuesTemplateEnvsubst:
    """Pin the envsubst render of the connector + model-id knobs.

    Regression guard: catches any reintroduction of a `${VAR:-default}` shell-ism
    that GNU envsubst leaves literal, which the helper-level tests cannot see.
    """

    def test_no_egress_renders_a_real_boolean_false(self):
        out = _envsubst_tpl({"FANGORN_CONNECTORS_EXTERNAL": "false"})
        block = yaml.safe_load(out)
        assert block["connectors"]["externalDataEnabled"] is False, (
            "envsubst did not render a real boolean false for no-egress — a "
            "${VAR:-default} shell-ism would leave a literal string here and the "
            "chart helper (which only disables on boolean false) would keep every "
            "external connector on"
        )

    def test_unset_connectors_renders_null_not_a_literal_token(self):
        # No deployment config: the var is unset. Bare ${VAR} → null,
        # which the helper tolerates (stays on). It must NOT be a literal token.
        # (Scoped to the connectors value — other ${...} placeholders in the tpl,
        # e.g. ${COGNITO_REGION}, are legitimately unset in this minimal env.)
        block = yaml.safe_load(_envsubst_tpl({}))
        value = block["connectors"]["externalDataEnabled"]
        assert value is None, (
            f"expected null for an unset connectors flag, got {value!r} — a "
            "${VAR:-default} shell-ism left a literal token"
        )

    def test_model_id_is_not_baked_into_the_template(self):
        # No agent model is injected anywhere: a model-less agent/template routes
        # through the platform LLM policy at execution time. The template must
        # leave entmoot.env empty even when FANGORN_MODEL_ID is present in the env.
        block = yaml.safe_load(
            _envsubst_tpl({"FANGORN_MODEL_ID": "anthropic.claude-x"})
        )
        assert block["entmoot"]["env"] in ({}, None)
