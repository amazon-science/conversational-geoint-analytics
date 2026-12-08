"""Grafana: one operator-managed Grafana CR and its GrafanaDatasource CRs.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_observability_grafana_cr.py

helm/observability renders a `grafana.integreatly.org/v1beta1` Grafana CR named
`grafana` and one GrafanaDatasource per datasource; the Grafana Operator runs them
as grafana-deployment behind grafana-service. These hold the CR to:

- the values' image (the pin, or the ECR mirror on AWS), resources, pull policy
  and probes; the namespace's default ServiceAccount (no Pod Identity
  association, so the AWS datasources use the default credential chain); no PVC;
- the Grafana settings: proxy auth on X-WEBAUTH-USER behind ext_authz with
  sub-path serving, anonymous Viewer without it;
- the datasources: Tempo (the default when Tempo runs), plus X-Ray and the
  environment's CloudWatch namespace on track aws — and no plugin downloads;
- the ReferenceGrant still admits the gateway's /grafana route, which targets
  the Service the operator names after the CR (test_gateway_docs_auth.py).
"""

from __future__ import annotations

import pytest
from helm_test_helpers import (
    HELM_ROOT,
    OBSERVABILITY_API_VERSIONS,
    helm_template_chart,
    observability_deploy_values,
)

from packages.infrastructure.scripts.tests._install_operators_harness import SHIP

_CHART = HELM_ROOT / "observability"
_API = OBSERVABILITY_API_VERSIONS
_CR = "grafana"
_ENV = "review13"


def _render(track: str = "local", **extra: str) -> list[dict]:
    values = {"track": track, **observability_deploy_values(), **extra}
    if track == "aws":
        values |= {"aws.environment": _ENV, "aws.region": "us-east-1"}
    return helm_template_chart(_CHART, api_versions=_API, **values)


def _grafana(manifests: list[dict]) -> dict:
    found = [m for m in manifests if m["kind"] == "Grafana"]
    assert len(found) == 1, found
    return found[0]


def _container(manifests: list[dict]) -> dict:
    spec = _grafana(manifests)["spec"]["deployment"]["spec"]["template"]["spec"]
    (container,) = spec["containers"]
    assert container["name"] == "grafana"  # the operator's container, merged
    return container


def _datasources(manifests: list[dict]) -> dict[str, dict]:
    return {
        m["spec"]["datasource"]["name"]: m
        for m in manifests
        if m["kind"] == "GrafanaDatasource"
    }


class TestOneOperatorManagedGrafana:
    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_cr_is_named_grafana_and_carries_the_selector_label(
        self, track: str
    ) -> None:
        grafana = _grafana(_render(track))
        assert grafana["apiVersion"] == "grafana.integreatly.org/v1beta1"
        assert grafana["metadata"]["name"] == _CR
        assert grafana["metadata"]["labels"]["dashboards"] == "grafana"

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_chart_renders_no_grafana_workload_of_its_own(self, track: str) -> None:
        """The operator owns grafana-deployment/-service; a chart copy is dead."""
        for doc in _render(track):
            assert not (
                doc["kind"]
                in {"Deployment", "Service", "ConfigMap", "PersistentVolumeClaim"}
                and "grafana" in doc["metadata"]["name"]
            ), f"chart renders {doc['kind']}/{doc['metadata']['name']}"

    def test_it_is_stateless(self) -> None:
        assert "persistentVolumeClaim" not in _grafana(_render())["spec"]

    def test_one_replica(self) -> None:
        assert _grafana(_render())["spec"]["deployment"]["spec"]["replicas"] == 1

    def test_it_keeps_the_default_service_account(self) -> None:
        """The namespace's default ServiceAccount.

        It has no Pod Identity association, so the X-Ray and CloudWatch
        datasources (authType default) resolve AWS credentials through the
        default credential chain.
        """
        pod = _grafana(_render("aws"))["spec"]["deployment"]["spec"]["template"]
        assert pod["spec"]["serviceAccountName"] == "default"

    def test_it_fails_clearly_without_the_operator_api(self) -> None:
        with pytest.raises(AssertionError, match=r"grafana\.integreatly\.org/v1beta1"):
            helm_template_chart(
                _CHART,
                api_versions=tuple(a for a in _API if not a.startswith("grafana.")),
                **observability_deploy_values(),
            )

    def test_disabled_renders_no_grafana(self) -> None:
        manifests = helm_template_chart(
            _CHART,
            api_versions=tuple(a for a in _API if not a.startswith("grafana.")),
            **observability_deploy_values(),
            **{"grafana.enabled": "false"},
        )
        assert not [
            m for m in manifests if m["kind"] in {"Grafana", "GrafanaDatasource"}
        ]

    def test_admin_credentials_are_the_operators(self) -> None:
        """No admin/admin in values: the operator generates the login."""
        values = (_CHART / "values.yaml").read_text()
        assert "adminPassword" not in values
        assert "admin_password" not in str(_grafana(_render())["spec"])


class TestImageAndContainer:
    def test_the_image_is_the_pin(self) -> None:
        """The pin's ship tag: Grafana is rebuilt (docker/third-party/grafana)."""
        assert _grafana(_render())["spec"]["version"] == (
            f"grafana/grafana:{SHIP['grafana']}"
        )

    def test_the_image_from_the_ecr_mirror(self) -> None:
        """helm-deploy-observability.sh's MODE=aws overrides; a full ref runs as-is."""
        repo = "1.dkr.ecr.us-east-1.amazonaws.com/fangorn-review/grafana/grafana"
        spec = _grafana(
            _render(
                "aws",
                **{"grafana.image.repository": repo, "grafana.image.tag": "9.9.9"},
            )
        )["spec"]
        assert spec["version"] == f"{repo}:9.9.9"

    def test_resources_and_pull_policy_come_from_values(self) -> None:
        container = _container(_render(**{"grafana.resources.limits.memory": "1Gi"}))
        assert container["resources"] == {
            "requests": {"memory": "256Mi", "cpu": "100m"},
            "limits": {"memory": "1Gi", "cpu": "500m"},
        }
        assert container["imagePullPolicy"] == "IfNotPresent"

    def test_the_probes_are_kept(self) -> None:
        container = _container(_render())
        health = {"path": "/api/health", "port": "grafana-http"}
        assert container["livenessProbe"] == {
            "httpGet": health,
            "initialDelaySeconds": 60,
            "periodSeconds": 30,
            "failureThreshold": 3,
        }
        assert container["readinessProbe"] == {
            "httpGet": health,
            "initialDelaySeconds": 10,
            "periodSeconds": 10,
            "failureThreshold": 5,
        }


class TestConfig:
    def test_behind_ext_authz_grafana_trusts_the_proxy_header(self) -> None:
        """helm-deploy-observability.sh always sets grafana.extAuth.enabled."""
        config = _grafana(_render(**{"grafana.extAuth.enabled": "true"}))["spec"][
            "config"
        ]
        assert config["auth.proxy"] == {
            "enabled": "true",
            "header_name": "X-WEBAUTH-USER",
            "auto_sign_up": "true",
        }
        assert config["auth.anonymous"] == {"enabled": "false"}
        assert config["security"] == {"allow_embedding": "true"}
        assert config["server"] == {
            "root_url": "%(protocol)s://%(domain)s/grafana/",
            "serve_from_sub_path": "true",
        }

    def test_without_ext_authz_it_is_anonymous_viewer(self) -> None:
        config = _grafana(_render())["spec"]["config"]
        assert config == {
            "plugins": {"preinstall_auto_update": "false"},
            "auth.anonymous": {"enabled": "true", "org_role": "Viewer"},
        }

    @pytest.mark.parametrize("ext_auth", ["true", "false"])
    def test_bundled_plugins_are_not_updated_in_place(self, ext_auth: str) -> None:
        """The operator's pod has a read-only root filesystem.

        Grafana's start-up update of a bundled plugin (tempo among them)
        replaces it under /usr/share/grafana; there that fails after the old
        copy is unloaded, and the Tempo datasource is left without a plugin.
        """
        config = _grafana(_render(**{"grafana.extAuth.enabled": ext_auth}))["spec"][
            "config"
        ]
        assert config["plugins"] == {"preinstall_auto_update": "false"}


class TestDatasources:
    def test_local_has_only_tempo_as_the_default(self) -> None:
        datasources = _datasources(_render())
        assert set(datasources) == {"Tempo"}
        assert datasources["Tempo"]["spec"]["datasource"] == {
            "name": "Tempo",
            "type": "tempo",
            "access": "proxy",
            "url": "http://tempo:3200",
            "isDefault": True,
            "editable": False,
        }

    def test_aws_adds_xray_and_the_environments_cloudwatch(self) -> None:
        datasources = _datasources(_render("aws"))
        assert set(datasources) == {"Tempo", "X-Ray", "CloudWatch"}
        assert datasources["X-Ray"]["spec"]["datasource"] == {
            "name": "X-Ray",
            "type": "grafana-x-ray-datasource",
            "access": "proxy",
            "jsonData": {"defaultRegion": "us-east-1", "authType": "default"},
            "isDefault": False,
            "editable": False,
        }
        assert datasources["CloudWatch"]["spec"]["datasource"] == {
            "name": "CloudWatch",
            "type": "cloudwatch",
            "access": "proxy",
            "jsonData": {
                "defaultRegion": "us-east-1",
                "customMetricsNamespaces": f"Fangorn/{_ENV}",
            },
            "editable": False,
        }

    def test_xray_is_the_default_without_tempo(self) -> None:
        datasources = _datasources(_render("aws", **{"tempo.enabled": "false"}))
        assert set(datasources) == {"X-Ray", "CloudWatch"}
        assert datasources["X-Ray"]["spec"]["datasource"]["isDefault"] is True

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_every_datasource_targets_the_grafana_cr(self, track: str) -> None:
        label = _grafana(_render(track))["metadata"]["labels"]["dashboards"]
        for datasource in _datasources(_render(track)).values():
            assert datasource["spec"]["instanceSelector"] == {
                "matchLabels": {"dashboards": label}
            }

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_datasources_come_back_soon_after_a_grafana_restart(
        self, track: str
    ) -> None:
        """Grafana is stateless; the operator re-applies on resyncPeriod only."""
        for datasource in _datasources(_render(track)).values():
            assert datasource["spec"]["resyncPeriod"] == "1m"
        overridden = _datasources(
            _render(track, **{"grafana.datasourceResyncPeriod": "30s"})
        )
        assert {d["spec"]["resyncPeriod"] for d in overridden.values()} == {"30s"}

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_operator_never_downloads_a_plugin(self, track: str) -> None:
        """A CR's spec.plugins is what makes the operator install one."""
        for datasource in _datasources(_render(track)).values():
            assert "plugins" not in datasource["spec"]


class TestGatewayRoute:
    def test_the_reference_grant_admits_the_route(self) -> None:
        grant = next(m for m in _render() if m["kind"] == "ReferenceGrant")
        assert {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute"} in [
            {"group": f["group"], "kind": f["kind"]} for f in grant["spec"]["from"]
        ]
        assert grant["spec"]["to"] == [{"group": "", "kind": "Service"}]
