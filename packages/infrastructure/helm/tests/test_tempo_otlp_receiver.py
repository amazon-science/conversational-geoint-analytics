"""Tempo's OTLP receiver must listen where the collector sends.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_tempo_otlp_receiver.py

The local collector exports traces to `tempo:4317`, i.e. to Tempo's Service, so
the OTLP gRPC receiver has to bind the pod's interfaces. Tempo 3 inherits the
OpenTelemetry receiver default, which is `localhost:4317` when `grpc:` names no
endpoint: Tempo then logs `Starting GRPC server ... endpoint=127.0.0.1:4317`,
every export from the collector fails with `connection refused`, and Grafana's
Tempo datasource finds no traces at all.
"""

from __future__ import annotations

import pytest
import yaml
from helm_test_helpers import (
    HELM_ROOT,
    OBSERVABILITY_API_VERSIONS,
    find_manifest,
    helm_template_chart,
    observability_deploy_values,
)

_CHART = HELM_ROOT / "observability"
_API = OBSERVABILITY_API_VERSIONS


def _tempo_config(**values: str) -> dict:
    configmap = find_manifest(
        helm_template_chart(
            _CHART, api_versions=_API, **observability_deploy_values(), **values
        ),
        "ConfigMap",
        "tempo-config",
    )
    assert configmap is not None, "tempo-config not rendered"
    return yaml.safe_load(configmap["data"]["tempo.yaml"])


@pytest.mark.parametrize(
    "values",
    [{}, {"track": "aws", "aws.environment": "review1", "aws.region": "us-east-1"}],
    ids=["local", "aws"],
)
def test_otlp_grpc_binds_all_interfaces(values: dict) -> None:
    grpc = _tempo_config(**values)["distributor"]["receivers"]["otlp"]["protocols"][
        "grpc"
    ]
    assert grpc == {"endpoint": "0.0.0.0:4317"}


def test_it_is_the_port_the_collector_exports_to() -> None:
    manifests = helm_template_chart(
        _CHART, api_versions=_API, **observability_deploy_values()
    )
    collector = next(m for m in manifests if m["kind"] == "OpenTelemetryCollector")
    exporter = collector["spec"]["config"]["exporters"]["otlp/tempo"]["endpoint"]
    service = find_manifest(manifests, "Service", "tempo")
    assert service is not None
    host, port = exporter.split(":")
    assert host == service["metadata"]["name"]
    assert int(port) in {p["port"] for p in service["spec"]["ports"]}
