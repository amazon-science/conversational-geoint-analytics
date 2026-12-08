"""The collector: one operator-managed CR, keyed by environment on AWS.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_observability_env_scope.py

The collector is ONE `opentelemetry.io/v1beta1` OpenTelemetryCollector named
`otel`, reconciled by the OpenTelemetry Operator. Locally it is the core collector image
exporting OTLP to Tempo; on AWS it is the ADOT image under the
fangorn-observability ServiceAccount (Pod Identity). The operator names its
Deployment and Service `<cr>-collector`, so the CR's name is a contract with every
platform overlay's `otelEndpoint` — the frozen integ one too.

Telemetry is keyed by environment, not by account-region. CloudWatch metrics and
X-Ray traces live per account-region, and two review slots share each one.
Metrics are isolated: the collector writes the environment's own namespace
(`Fangorn/<env>`, the only one the observability role may write) and Grafana reads
that same namespace, so one slot's metric dashboards never show the other's
traffic. Traces are only labelled: every span carries `deployment.environment`,
but the X-Ray store and Grafana's X-Ray view are still shared by the pair.

A config change has to reach the running pods. The collector's config is the
CR's spec.config — the operator mounts it from a ConfigMap named after its hash,
so a changed config is a new pod. Grafana's datasources are GrafanaDatasource CRs
the Grafana Operator applies through Grafana's API, so a changed datasource is a
changed CR spec, updated in place.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

import pytest
from helm_test_helpers import (
    CLUSTERS_DIR,
    HELM_ROOT,
    INFRA_ROOT,
    OBSERVABILITY_API_VERSIONS,
    find_manifest,
    helm_template_chart,
    observability_deploy_values,
)

_CHART = HELM_ROOT / "observability"
_ENV = "review13"
_API = OBSERVABILITY_API_VERSIONS
_CR = "otel"
# What the operator names the Service (and Deployment) for a CR: `<cr>-collector`.
_SERVICE = f"{_CR}-collector"


def _pin(var: str) -> str:
    text = (INFRA_ROOT / "operator-versions.env").read_text()
    match = re.search(rf"^{var}=(\S+)$", text, re.M)
    assert match, f"{var} is not pinned in operator-versions.env"
    return match.group(1)


def _render(track: str = "aws", env: str = _ENV, **extra: str) -> list[dict]:
    values = {"track": track, **observability_deploy_values(), **extra}
    if track == "aws":
        values |= {"aws.environment": env, "aws.region": "us-east-1"}
    return helm_template_chart(_CHART, api_versions=_API, **values)


def _collector(manifests: list[dict]) -> dict:
    collectors = [m for m in manifests if m["kind"] == "OpenTelemetryCollector"]
    assert len(collectors) == 1, collectors
    return collectors[0]


def _collector_config() -> dict:
    return _collector(_render())["spec"]["config"]


class TestTelemetryIsEnvironmentScoped:
    def test_metrics_go_to_the_environment_namespace(self) -> None:
        emf = _collector_config()["exporters"]["awsemf"]
        assert emf["namespace"] == f"Fangorn/{_ENV}"
        assert emf["log_group_name"] == f"/fangorn/{_ENV}/metrics"

    def test_every_span_carries_the_environment(self) -> None:
        config = _collector_config()
        attributes = config["processors"]["resource"]["attributes"]
        assert {
            "key": "deployment.environment",
            "value": _ENV,
            "action": "upsert",
        } in attributes
        traces = config["service"]["pipelines"]["traces"]
        assert "resource" in traces["processors"]

    def test_grafana_reads_the_namespace_the_collector_writes(self) -> None:
        cloudwatch = [
            doc["spec"]["datasource"]
            for doc in _render()
            if doc["kind"] == "GrafanaDatasource"
            and doc["spec"]["datasource"]["type"] == "cloudwatch"
        ]
        assert len(cloudwatch) == 1, "expected one CloudWatch GrafanaDatasource"
        emf = _collector_config()["exporters"]["awsemf"]
        assert cloudwatch[0]["jsonData"]["customMetricsNamespaces"] == emf["namespace"]
        assert emf["namespace"] == f"Fangorn/{_ENV}"


class TestOneOperatorManagedCollector:
    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_collector_is_one_cr_named_otel(self, track: str) -> None:
        collector = _collector(_render(track))
        assert collector["apiVersion"] == "opentelemetry.io/v1beta1"
        assert collector["metadata"]["name"] == _CR
        spec = collector["spec"]
        assert spec["mode"] == "deployment"
        assert spec["replicas"] == 1
        # The operator never rewrites the config on an operator upgrade.
        assert spec["upgradeStrategy"] == "none"

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_the_chart_renders_no_collector_workload_of_its_own(
        self, track: str
    ) -> None:
        """The operator owns otel-collector; a chart copy would fight it."""
        for doc in _render(track):
            name = doc["metadata"]["name"]
            assert not (
                doc["kind"] in {"Deployment", "Service", "ConfigMap"}
                and ("otel" in name or "adot" in name)
            ), f"chart renders {doc['kind']}/{name}"

    @pytest.mark.parametrize("track", ["local", "aws"])
    def test_health_check_is_kept_for_the_operators_probes(self, track: str) -> None:
        config = _collector(_render(track))["spec"]["config"]
        assert config["extensions"]["health_check"]["endpoint"] == "0.0.0.0:13133"
        assert "health_check" in config["service"]["extensions"]

    def test_it_fails_clearly_without_the_operator_api(self) -> None:
        with pytest.raises(AssertionError, match=r"opentelemetry\.io/v1beta1"):
            helm_template_chart(
                _CHART,
                api_versions=tuple(
                    a for a in _API if not a.startswith("opentelemetry.io/")
                ),
                **observability_deploy_values(),
            )

    def test_every_overlay_exports_to_the_operator_service(self) -> None:
        """The CR's name fixes the Service name every otelEndpoint dials."""
        endpoints = {}
        for values in sorted(CLUSTERS_DIR.glob("*/values.yaml")):
            match = re.search(
                r"^\s*otelEndpoint:\s*\"?([^\s\"]+)", values.read_text(), re.M
            )
            if match:
                endpoints[values.parent.name] = match.group(1)
        # The frozen AWS overlays are among them; their endpoint cannot move.
        assert {"local", "review", "integ"} <= set(endpoints)
        for cluster, endpoint in endpoints.items():
            url = urlparse(endpoint)
            assert (
                url.hostname == f"{_SERVICE}.fangorn-observability.svc.cluster.local"
            ), cluster
            assert url.port == 4317, cluster

    def test_the_cr_receives_on_the_endpoint_port(self) -> None:
        """The operator derives the Service ports from the OTLP receiver."""
        for track in ("local", "aws"):
            otlp = _collector(_render(track))["spec"]["config"]["receivers"]["otlp"]
            assert otlp["protocols"]["grpc"]["endpoint"] == "0.0.0.0:4317"
            assert otlp["protocols"]["http"]["endpoint"] == "0.0.0.0:4318"


class TestLocalTrack:
    def test_contrib_image_from_the_pin(self) -> None:
        spec = _collector(_render("local"))["spec"]
        assert spec["image"] == (
            f"otel/opentelemetry-collector:{_pin('OTEL_COLLECTOR_IMAGE_VERSION')}"
        )

    def test_traces_go_to_tempo(self) -> None:
        config = _collector(_render("local"))["spec"]["config"]
        assert config["exporters"]["otlp/tempo"] == {
            "endpoint": "tempo:4317",
            "tls": {"insecure": True},
        }
        assert config["service"]["pipelines"]["traces"] == {
            "receivers": ["otlp"],
            "processors": ["batch"],
            "exporters": ["otlp/tempo"],
        }

    def test_logs_from_fluent_bit_go_to_the_debug_exporter(self) -> None:
        """Fluent Bit ships over OTLP/HTTP; the collector prints each batch."""
        config = _collector(_render("local"))["spec"]["config"]
        assert config["exporters"]["debug"] == {"verbosity": "basic"}
        assert config["receivers"]["otlp"]["protocols"]["http"] == {
            "endpoint": "0.0.0.0:4318"
        }
        assert config["service"]["pipelines"] == {
            "traces": {
                "receivers": ["otlp"],
                "processors": ["batch"],
                "exporters": ["otlp/tempo"],
            },
            "logs": {
                "receivers": ["otlp"],
                "processors": ["batch"],
                "exporters": ["debug"],
            },
        }

    def test_operator_default_service_account(self) -> None:
        """Locally there is no Pod Identity; the operator makes its own SA."""
        assert "serviceAccount" not in _collector(_render("local"))["spec"]

    def test_resources_come_from_otel_collector_values(self) -> None:
        spec = _collector(
            _render("local", **{"otelCollector.resources.limits.memory": "1Gi"})
        )["spec"]
        assert spec["resources"]["limits"]["memory"] == "1Gi"
        assert spec["resources"]["requests"] == {"memory": "256Mi", "cpu": "100m"}

    def test_disabled_renders_no_collector(self) -> None:
        manifests = _render("local", **{"otelCollector.enabled": "false"})
        assert not [m for m in manifests if m["kind"] == "OpenTelemetryCollector"]


class TestAwsTrack:
    def test_adot_image_from_the_pin(self) -> None:
        spec = _collector(_render())["spec"]
        assert spec["image"] == (
            "public.ecr.aws/aws-observability/aws-otel-collector:"
            f"{_pin('ADOT_COLLECTOR_IMAGE_VERSION')}"
        )

    def test_adot_image_from_the_ecr_mirror(self) -> None:
        """helm-deploy-observability.sh's MODE=aws overrides."""
        repo = "1.dkr.ecr.us-east-1.amazonaws.com/fangorn-review/aws-observability/aws-otel-collector"
        spec = _collector(
            _render(**{
                "adotCollector.image.registry": "",
                "adotCollector.image.repository": repo,
                "adotCollector.image.tag": "v9.9.9",
            })
        )["spec"]
        assert spec["image"] == f"{repo}:v9.9.9"

    def test_pod_identity_service_account(self) -> None:
        assert (
            _collector(_render())["spec"]["serviceAccount"] == "fangorn-observability"
        )

    def test_resources_come_from_adot_values(self) -> None:
        assert _collector(_render())["spec"]["resources"] == {
            "requests": {"memory": "256Mi", "cpu": "100m"},
            "limits": {"memory": "768Mi", "cpu": "500m"},
        }

    def test_traces_to_xray_and_metrics_to_emf(self) -> None:
        pipelines = _collector_config()["service"]["pipelines"]
        assert pipelines["traces"]["exporters"] == ["awsxray"]
        assert pipelines["metrics"]["exporters"] == ["awsemf"]
        assert pipelines["traces"]["processors"] == [
            "memory_limiter",
            "resource",
            "batch",
        ]

    def test_adot_enabled_locally_selects_the_adot_collector(self) -> None:
        spec = _collector(_render("local", **{"adotCollector.enabled": "true"}))["spec"]
        assert "aws-otel-collector" in spec["image"]
        assert spec["serviceAccount"] == "fangorn-observability"


def _datasource_spec(manifests: list[dict], name: str) -> dict:
    datasource = find_manifest(manifests, "GrafanaDatasource", name)
    assert datasource is not None, f"GrafanaDatasource {name} not rendered"
    return datasource["spec"]


class TestConfigChangesRollThePods:
    def test_a_rendered_config_change_changes_the_grafana_datasource_spec(
        self,
    ) -> None:
        """The operator re-applies a datasource when its CR spec changes.

        The environment reaches the datasource only through template text
        (the CloudWatch namespace), never through .Values.grafana — which is
        what a values-only hash used to miss — so the rendered spec must differ.
        """
        before = _datasource_spec(_render(env="review1"), "cloudwatch")
        after = _datasource_spec(_render(env="review13"), "cloudwatch")
        assert before != after
        assert after["datasource"]["jsonData"]["customMetricsNamespaces"] == (
            "Fangorn/review13"
        )

    def test_a_rendered_config_change_changes_the_collector_spec(self) -> None:
        """The operator rolls the collector when spec.config changes."""
        assert (
            _collector(_render(env="review1"))["spec"]["config"]
            != _collector(_render(env="review13"))["spec"]["config"]
        )
