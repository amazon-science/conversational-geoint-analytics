"""Gateway chart tests for the auth-gated API-docs routes.

/{svc}/docs, /{svc}/redoc and /{svc}/openapi.json are served by xylem,
entmoot and warden with no app-layer auth (AuthMiddleware is Bearer-only and
excludes them), so the gateway must gate them: a dedicated higher-precedence
HTTPRoute per service peels docs traffic off the broad /{svc} route, and a
SecurityPolicy per docs route runs Warden ext_authz (cookie-or-Bearer) before
Envoy forwards — the same gate as mlflow/grafana.

These render the gateway chart directly with integ-like values (hostname set,
LoadBalancer) and assert the route shape and the ext_authz policy wiring.
"""

from __future__ import annotations

import pytest
from helm_test_helpers import HELM_ROOT, helm_template_chart

GATEWAY_CHART = HELM_ROOT / "gateway"

DOCS_SERVICES = {"xylem": 8000, "entmoot": 8020, "warden": 8010}
DOCS_PATHS = ["docs", "redoc", "openapi.json"]


@pytest.fixture(scope="module")
def manifests() -> list[dict]:
    """helm template the gateway chart with integ-like values."""
    return helm_template_chart(
        GATEWAY_CHART,
        **{
            "envoyService.type": "LoadBalancer",
            "gateway.hostname": "fangorn.example.com",
            "mlops.enabled": "true",
            "observability.enabled": "true",
        },
    )


def _by_name(manifests: list[dict], kind: str, name: str) -> dict:
    for doc in manifests:
        if doc.get("kind") == kind and doc["metadata"]["name"] == name:
            return doc
    raise AssertionError(f"no {kind} named {name} rendered")


class TestDocsRoutes:
    """Each service gets a dedicated docs HTTPRoute that strips the prefix."""

    @pytest.mark.parametrize("svc", DOCS_SERVICES)
    def test_docs_route_covers_all_three_paths(self, manifests, svc):
        route = _by_name(manifests, "HTTPRoute", f"fangorn-{svc}-docs")
        matched = {
            m["path"]["value"]
            for rule in route["spec"]["rules"]
            for m in rule["matches"]
        }
        assert matched == {f"/{svc}/{p}" for p in DOCS_PATHS}

    @pytest.mark.parametrize("svc", DOCS_SERVICES)
    def test_docs_route_strips_the_service_prefix(self, manifests, svc):
        # The app serves /docs, /redoc, /openapi.json — the rewrite must
        # mirror the broad /{svc} → / strip or the backend 404s.
        route = _by_name(manifests, "HTTPRoute", f"fangorn-{svc}-docs")
        for rule in route["spec"]["rules"]:
            match_value = rule["matches"][0]["path"]["value"]
            rewrite = rule["filters"][0]["urlRewrite"]["path"]
            assert rewrite["type"] == "ReplacePrefixMatch"
            assert rewrite["replacePrefixMatch"] == match_value.removeprefix(f"/{svc}")

    @pytest.mark.parametrize(("svc", "port"), DOCS_SERVICES.items())
    def test_docs_route_targets_the_service_backend(self, manifests, svc, port):
        route = _by_name(manifests, "HTTPRoute", f"fangorn-{svc}-docs")
        for rule in route["spec"]["rules"]:
            backend = rule["backendRefs"][0]
            assert backend["name"] == f"fangorn-{svc}"
            assert backend["namespace"] == "fangorn-platform"
            assert backend["port"] == port


class TestDocsSecurityPolicies:
    """Each docs route is gated by Warden ext_authz, like mlflow/grafana."""

    @pytest.mark.parametrize("svc", DOCS_SERVICES)
    def test_policy_targets_the_docs_route(self, manifests, svc):
        policy = _by_name(manifests, "SecurityPolicy", f"fangorn-{svc}-docs-auth")
        assert policy["spec"]["targetRefs"] == [
            {
                "group": "gateway.networking.k8s.io",
                "kind": "HTTPRoute",
                "name": f"fangorn-{svc}-docs",
            }
        ]

    @pytest.mark.parametrize("svc", DOCS_SERVICES)
    def test_policy_matches_the_mlflow_grafana_ext_authz_gate(self, manifests, svc):
        policy = _by_name(manifests, "SecurityPolicy", f"fangorn-{svc}-docs-auth")
        ext_auth = policy["spec"]["extAuth"]
        assert ext_auth["headersToExtAuth"] == ["cookie"]
        http = ext_auth["http"]
        assert http["path"] == "/api/v1/ext-authz"
        assert http["backendRefs"] == [
            {
                "name": "fangorn-warden",
                "namespace": "fangorn-platform",
                "port": 8010,
            }
        ]
        assert http["headersToBackend"] == [
            "authorization",
            "x-fangorn-user-id",
            "x-fangorn-user-email",
            "x-webauth-user",
        ]

    def test_docs_gate_does_not_depend_on_optional_stacks(self):
        # mlflow/grafana policies are feature-gated; the docs gate must not
        # be — the three services always exist.
        manifests = helm_template_chart(GATEWAY_CHART)
        for svc in DOCS_SERVICES:
            _by_name(manifests, "HTTPRoute", f"fangorn-{svc}-docs")
            _by_name(manifests, "SecurityPolicy", f"fangorn-{svc}-docs-auth")


class TestGrafanaSecurityPolicy:
    """Grafana is platform-admin only: its ext_authz path is the
    /platform-admin variant, and it is the ONLY policy on that variant —
    mlflow and the docs routes stay on the authenticate-only path."""

    def test_grafana_policy_targets_the_grafana_route(self, manifests):
        policy = _by_name(manifests, "SecurityPolicy", "fangorn-grafana-auth")
        assert policy["spec"]["targetRefs"] == [
            {
                "group": "gateway.networking.k8s.io",
                "kind": "HTTPRoute",
                "name": "fangorn-grafana",
            }
        ]

    def test_the_grafana_route_targets_the_operators_service(self, manifests):
        """helm/observability's Grafana CR `grafana` runs behind the Service the
        Grafana Operator names `<cr>-service`, on Grafana's port 3000."""
        route = _by_name(manifests, "HTTPRoute", "fangorn-grafana")
        (rule,) = route["spec"]["rules"]
        assert rule["backendRefs"] == [
            {
                "name": "grafana-service",
                "namespace": "fangorn-observability",
                "port": 3000,
            }
        ]

    def test_grafana_policy_uses_the_platform_admin_ext_authz_path(self, manifests):
        policy = _by_name(manifests, "SecurityPolicy", "fangorn-grafana-auth")
        http = policy["spec"]["extAuth"]["http"]
        assert http["path"] == "/api/v1/ext-authz/platform-admin"
        assert http["backendRefs"] == [
            {
                "name": "fangorn-warden",
                "namespace": "fangorn-platform",
                "port": 8010,
            }
        ]

    def test_only_grafana_moved_to_the_platform_admin_path(self, manifests):
        # Regression pin: mlflow and every docs policy keep the plain
        # authenticate-only path — any workspace member may pass.
        for name in ["fangorn-mlflow-auth"] + [
            f"fangorn-{svc}-docs-auth" for svc in DOCS_SERVICES
        ]:
            policy = _by_name(manifests, "SecurityPolicy", name)
            assert policy["spec"]["extAuth"]["http"]["path"] == "/api/v1/ext-authz", (
                name
            )
