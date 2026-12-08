"""The Envoy data-plane image must follow the private mirror.

The gateway chart renders an `EnvoyProxy` CR, and that CR **overrides** the
controller's own `EnvoyGateway` config — including the data-plane image that
install-operators.sh pins to ECR. While the CR carried no
`envoyDeployment.container.image`, the proxy silently reverted to the chart's
upstream `docker.io/envoyproxy/envoy` default: the mirrored image went unused,
the running tag drifted from the mirrored one, and the gateway could not start at
all in a region with no public egress. The control plane looked correctly
mirrored the whole time, which is what made it easy to miss.

Also pins the mlops gate on the ReferenceGrant, which read `mlops.enabled`
directly instead of the `gateway.mlopsEnabled` helper and so created a grant (and
its namespace) in a lite deploy with no MLflow to point at.
"""

from __future__ import annotations

import subprocess  # nosec B404
import tempfile
from pathlib import Path

import yaml
from helm_test_helpers import CHART_PATH, COMPONENTS_FILE

GATEWAY_CHART = CHART_PATH.parent / "gateway"
_ECR = "1234.dkr.ecr.us-east-1.amazonaws.com/fangorn-x"


def _render(values: dict) -> list[dict]:
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.dump(values, f)
        path = f.name
    try:
        out = subprocess.run(  # nosec B603 B607
            [
                "helm",
                "template",
                "g",
                str(GATEWAY_CHART),
                "-f",
                str(GATEWAY_CHART / "values.yaml"),
                "-f",
                str(COMPONENTS_FILE),
                "-f",
                path,
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
    finally:
        Path(path).unlink(missing_ok=True)
    return [d for d in yaml.safe_load_all(out) if d]


def _envoy_proxy(docs: list[dict]) -> dict:
    for d in docs:
        if d.get("kind") == "EnvoyProxy":
            return d
    raise AssertionError("no EnvoyProxy CR rendered")


def _deployment_spec(docs: list[dict]) -> dict:
    return _envoy_proxy(docs)["spec"]["provider"]["kubernetes"]["envoyDeployment"]


class TestDataPlaneImage:
    def test_image_is_set_when_configured(self):
        image = f"{_ECR}/envoyproxy/envoy:distroless-v1.38.0"
        spec = _deployment_spec(_render({"envoyProxy": {"image": image}}))
        assert spec.get("container", {}).get("image") == image, (
            "EnvoyProxy CR does not carry the configured data-plane image — the "
            "proxy would fall back to the chart's docker.io default and could "
            "not start in an air-gapped region"
        )

    def test_no_container_override_when_unset(self):
        """Local k3s keeps the chart's own default — don't force an empty image."""
        spec = _deployment_spec(_render({}))
        assert "container" not in spec, (
            "an empty envoyProxy.image emitted a container override; the CR would "
            "pin an invalid image instead of inheriting the chart default"
        )

    def test_replicas_still_honored(self):
        """Non-vacuous: the CR is still the one carrying deployment settings."""
        spec = _deployment_spec(_render({"envoyProxy": {"replicas": 3}}))
        assert spec["replicas"] == 3


class TestReferenceGrantMlopsGate:
    _MLOPS_VALUES = {
        "mlops": {
            "enabled": True,
            "namespace": "fangorn-mlops",
            "mlflow": {"port": 5000},
        }
    }

    def _grant_names(self, features: dict) -> set[str]:
        docs = _render({**self._MLOPS_VALUES, "features": features})
        return {
            d["metadata"]["name"] for d in docs if d.get("kind") == "ReferenceGrant"
        }

    def test_lite_drops_the_mlops_grant(self):
        names = self._grant_names({"mlops": {"enabled": False}})
        assert not any("mlops" in n for n in names), (
            "an mlops ReferenceGrant rendered with features.mlops=false even "
            "though mlops.enabled=true — the gate must use gateway.mlopsEnabled, "
            "which ANDs the deployment profile"
        )

    def test_full_keeps_the_mlops_grant(self):
        names = self._grant_names({"mlops": {"enabled": True}})
        assert any("mlops" in n for n in names)
