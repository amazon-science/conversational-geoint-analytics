"""The local stack runs on operators: no hand-rolled single-instance services.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_local_operator_stack.py

`make dev` used to deploy Postgres, Valkey, Keycloak, Grafana, the OTel
collector and Fluent Bit as hand-written Deployments, StatefulSets and
DaemonSets (the fangorn-dev chart, the fangorn chart's valkey.mode=local, the
auth and observability charts). Each is now a custom resource an operator
reconciles: a CloudNativePG Cluster, a ValkeyCluster, a Keycloak CR, an
OpenTelemetryCollector, a Grafana CR and a FluentBit CR.

This renders the local stack the way `make dev` installs it — fangorn-data,
auth and observability through their own MODE=local deploy scripts (with a
`helm` that renders instead of installing and a `kubectl` that impersonates a
local k3s), and the fangorn chart with the local overlay — and asserts that no
workload for those services is in it, while their CRs are.

The one allowlisted exception is Tempo: adopting the Tempo Operator was a
won't-do — it manages Tempo 2.10.x only (the repo runs 3.x), ships no Helm
chart and lacks EKS Pod Identity — so the observability chart still runs Tempo
as its own Deployment.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml
from helm_test_helpers import (
    CHART_PATH,
    CLUSTERS_DIR,
    COMPONENTS_FILE,
    INFRA_ROOT,
    OBSERVABILITY_API_VERSIONS,
)

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_SCRIPTS = INFRA_ROOT / "scripts"
_LOCAL_VALUES = CLUSTERS_DIR / "local" / "values.yaml"

_WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Pod"}

# Services an operator now runs locally, keyed by the image name (the last path
# segment of a container image, without its tag) a hand-rolled workload for it
# would use.
_OPERATOR_RUN_IMAGES = {
    "postgres": "Postgres (CloudNativePG Cluster)",
    "postgresql": "Postgres (CloudNativePG Cluster)",
    "valkey": "Valkey (valkey-operator ValkeyCluster)",
    "keycloak": "Keycloak (Keycloak Operator)",
    "grafana": "Grafana (Grafana Operator)",
    "opentelemetry-collector": "OTel collector (OpenTelemetry Operator)",
    "opentelemetry-collector-contrib": "OTel collector (OpenTelemetry Operator)",
    "aws-otel-collector": "ADOT collector (OpenTelemetry Operator)",
    "fluent-bit": "Fluent Bit (Fluent Operator)",
    "aws-for-fluent-bit": "Fluent Bit (Fluent Operator)",
}
# ...and by the words a hand-rolled workload's name would carry.
_OPERATOR_RUN_NAMES = (
    "postgres",
    "valkey",
    "keycloak",
    "grafana",
    "otel",
    "adot",
    "fluent-bit",
    "fluentbit",
)

# Won't do: the Tempo Operator manages Tempo 2.10.x only, has no Helm chart
# and no Pod Identity, so Tempo stays a chart-owned Deployment.
_ALLOWLIST = {
    ("Deployment", "tempo"): "Tempo Operator won't-do",
}

# The CRs that stand in for the workloads, by kind and the release that owns them.
_EXPECTED_CRS = {
    ("Cluster", "fangorn-data"),
    ("ValkeyCluster", "fangorn-data"),
    ("Cluster", "fangorn-auth"),
    ("Keycloak", "fangorn-auth"),
    ("KeycloakRealmImport", "fangorn-auth"),
    ("OpenTelemetryCollector", "fangorn-observability"),
    ("Grafana", "fangorn-observability"),
    ("FluentBit", "fangorn-observability"),
}

# helm that renders where the deploy script would install: `upgrade --install`
# becomes `helm template` with the same release, chart and flags (minus the
# install-only ones), plus the operator APIs a cluster with the operators serves.
_RENDERING_HELM = """#!/usr/bin/env bash
if [[ "$1" == upgrade ]]; then
    shift 2
    args=()
    while (($#)); do
        case "$1" in
            --wait|--create-namespace|--atomic) shift ;;
            --timeout) shift 2 ;;
            *) args+=("$1"); shift ;;
        esac
    done
    exec "$REAL_HELM" template "${args[@]}" __API_VERSIONS__ > "$RENDER_OUT"
fi
# A fresh cluster: no release is installed yet.
[[ "$1" == status ]] && exit 1
exit 0
"""


def _image_name(image: str) -> str:
    """Return an image reference's last path segment without tag or digest."""
    return image.split("@")[0].rsplit("/", 1)[-1].split(":")[0]


def _containers(doc: dict) -> list[dict]:
    spec = doc.get("spec", {})
    pod = spec if doc["kind"] == "Pod" else spec.get("template", {}).get("spec", {})
    return [*pod.get("initContainers", []), *pod.get("containers", [])]


def _parse(text: str, release: str) -> list[tuple[str, dict]]:
    return [(release, d) for d in yaml.safe_load_all(text) if d]


def _deploy(script: str, release: str, tmp_path: Path) -> list[tuple[str, dict]]:
    """Run a MODE=local deploy script with a rendering helm; return its render."""
    real_helm = shutil.which("helm")
    assert real_helm, "helm is not on PATH"
    bindir = tmp_path / f"bin-{release}"
    bindir.mkdir()
    install_fake_kubectl(bindir)
    api = " ".join(f"--api-versions {a}" for a in OBSERVABILITY_API_VERSIONS)
    (bindir / "helm").write_text(_RENDERING_HELM.replace("__API_VERSIONS__", api))
    (bindir / "helm").chmod(0o755)
    out = tmp_path / f"{release}.yaml"
    result = subprocess.run(  # nosec B603
        ["bash", str(_SCRIPTS / script)],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp_path),
            "MODE": "local",
            "REAL_HELM": real_helm,
            "RENDER_OUT": str(out),
        },
        timeout=180,
    )
    assert result.returncode == 0, f"{script}: {result.stderr}"
    assert out.exists() and out.stat().st_size, f"{script} rendered nothing"
    return _parse(out.read_text(), release)


def _render_platform() -> list[tuple[str, dict]]:
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(CHART_PATH),
            "-n",
            "fangorn-platform",
            "-f",
            str(COMPONENTS_FILE),
            "-f",
            str(_LOCAL_VALUES),
            "--set",
            "scriptScheduler.enabled=true",
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    return _parse(result.stdout, "fangorn")


@pytest.fixture(scope="module")
def stack(tmp_path_factory: pytest.TempPathFactory) -> list[tuple[str, dict]]:
    tmp_path = tmp_path_factory.mktemp("local-stack")
    return [
        *_deploy("helm-deploy-data.sh", "fangorn-data", tmp_path),
        *_deploy("helm-deploy-auth.sh", "fangorn-auth", tmp_path),
        *_deploy("helm-deploy-observability.sh", "fangorn-observability", tmp_path),
        *_render_platform(),
    ]


def _hand_rolled(stack: list[tuple[str, dict]]) -> list[str]:
    found = []
    for release, doc in stack:
        kind, name = doc["kind"], doc["metadata"]["name"]
        if kind not in _WORKLOAD_KINDS or (kind, name) in _ALLOWLIST:
            continue
        images = {_image_name(c.get("image", "")) for c in _containers(doc)}
        services = sorted(
            _OPERATOR_RUN_IMAGES[i] for i in images if i in (_OPERATOR_RUN_IMAGES)
        )
        if services or any(word in name for word in _OPERATOR_RUN_NAMES):
            found.append(f"{release}: {kind}/{name} {services or images}")
    return found


class TestNoHandRolledServices:
    def test_no_workload_runs_an_operator_managed_service(self, stack):
        found = _hand_rolled(stack)
        assert not found, (
            "the local stack still runs these as hand-written workloads; each is "
            f"meant to be a CR its operator reconciles: {found}"
        )

    def test_the_check_sees_a_hand_rolled_workload(self):
        """Non-vacuous: a valkey StatefulSet like the retired one is caught."""
        statefulset = {
            "kind": "StatefulSet",
            "metadata": {"name": "fangorn-valkey"},
            "spec": {
                "template": {
                    "spec": {"containers": [{"image": "valkey/valkey:8-alpine"}]}
                }
            },
        }
        assert _hand_rolled([("fangorn", statefulset)])

    def test_the_render_has_workloads_at_all(self, stack):
        """Non-vacuous: the platform's own Deployments are in the render."""
        assert any(d["kind"] == "Deployment" for _, d in stack)


class TestTheOperatorCrsAreThere:
    @pytest.mark.parametrize(("kind", "release"), sorted(_EXPECTED_CRS))
    def test_cr(self, stack, kind, release):
        assert [d for r, d in stack if r == release and d["kind"] == kind], (
            f"{release} renders no {kind}"
        )


class TestTheAllowlist:
    def test_only_tempo_is_allowlisted(self):
        assert set(_ALLOWLIST) == {("Deployment", "tempo")}

    def test_the_allowlisted_tempo_is_still_there(self, stack):
        """Drop the entry once Tempo moves off the hand-rolled Deployment."""
        assert [
            d
            for r, d in stack
            if r == "fangorn-observability"
            and (d["kind"], d["metadata"]["name"]) in _ALLOWLIST
        ]
