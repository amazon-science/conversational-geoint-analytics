"""Every operator pod install-operators.sh installs pulls a mirrored image.

Run with (pulls the pinned operator charts from their upstream sources):
    FANGORN_PULL_OPERATOR_CHARTS=1 uv run pytest \\
        packages/infrastructure/scripts/tests/test_operator_chart_images.py

or against charts already on disk, such as an unpacked operators bundle:
    FANGORN_OPERATOR_CHARTS=<dir of <chart>-<version>.tgz> uv run pytest ...

The `unit-tests:operator-chart-images` CI job runs it with
FANGORN_PULL_OPERATOR_CHARTS=1. Elsewhere it skips: it needs the real charts.

install-operators.sh runs for real, with a values file naming the registry and
`--charts`, against a helm stub that turns each `helm upgrade --install` into a real `helm template`
of the pinned chart with the same arguments. Every container image in a
workload the charts render must sit under the registry prefix and be a row of
operator-images.manifest at the pinned tag: a chart image the install does not
override, or one the bundle does not ship, fails here instead of as an
ImagePullBackOff on an air-gapped cluster. The same run shows which Gateway API
channel each kind of cluster applies.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404
import tarfile
import urllib.request
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._install_operators_harness import (
    AWS_ENV,
    CUSTOMER_ENV,
    ECR,
    INFRA,
    PREFIX,
    SECRET,
    SHIP,
    V,
    full_values,
    run_install_operators,
    site_values,
)

_WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "Pod", "CronJob"}
# The fork's operator charts, by their Deployments' app.kubernetes.io/name, that
# install on a cluster of your own (the Keycloak Operator is plain manifests,
# test_keycloak_operator.py's).
_FORK_OPERATORS = (
    "cloudnative-pg",
    "valkey-operator",
    "opentelemetry-operator",
    "grafana-operator",
    "fluent-operator",
)

_HELM = """#!/usr/bin/env bash
echo "helm $*" >> "$CALLS"
case "$1" in
  list) echo "[]" ;;
  upgrade) shift 2; "$REAL_HELM" template "$@" >> "$RENDERS" ;;
  template) "$REAL_HELM" "$@" ;;
  *) "$REAL_HELM" "$@" ;;
esac
"""


def _manifest(array: str) -> list[list[str]]:
    """IMAGES or CHARTS, resolved by _manifest-lib.sh as the scripts read them."""
    script = (
        f'source "{INFRA / "operator-versions.env"}"\n'
        f'source "{INFRA / "scripts" / "_manifest-lib.sh"}"\n'
        f'printf "%s\\n" "${{{array}[@]}}"\n'
    )
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout
    return [line.split("|") for line in out.splitlines()]


def _manifest_images() -> set[str]:
    """Every `<ecr_repo>:<ship tag>` operator-images.manifest ships.

    A rebuilt image ships under its ship tag (image_ship_tag), not the upstream
    tag it is built from, so that is the reference a chart must name.
    """
    return {f"{repo}:{SHIP[name]}" for name, _source, _tag, repo in _manifest("IMAGES")}


def _pull(dest: Path) -> None:
    """The pinned operator charts, named as the operators bundle names them."""
    helm = {
        **os.environ,
        "HELM_REPOSITORY_CONFIG": str(dest / ".repositories.yaml"),
        "HELM_REPOSITORY_CACHE": str(dest / ".cache"),
    }
    for name, kind, source, version in _manifest("CHARTS"):
        if kind == "url":
            urllib.request.urlretrieve(source, dest / f"{name}-{version}.tgz")  # nosec B310
            continue
        ref = [source] if kind == "oci" else [name, "--repo", source]
        subprocess.run(  # nosec B603 B607
            ["helm", "pull", *ref, "--version", version, "-d", str(dest)],
            check=True,
            capture_output=True,
            env=helm,
        )


@pytest.fixture(scope="module")
def charts(tmp_path_factory: pytest.TempPathFactory) -> Path:
    given = os.environ.get("FANGORN_OPERATOR_CHARTS")
    if given:
        return Path(given)
    if os.environ.get("FANGORN_PULL_OPERATOR_CHARTS") != "1":
        pytest.skip(
            "needs the operator charts: set FANGORN_PULL_OPERATOR_CHARTS=1 or "
            "FANGORN_OPERATOR_CHARTS (run by unit-tests:operator-chart-images)"
        )
    dest = tmp_path_factory.mktemp("operator-charts")
    _pull(dest)
    return dest


def _run(
    tmp_path: Path, charts: Path, *args: str, env: dict[str, str]
) -> tuple[list, list]:
    """The objects of every operator release, and of every file the script
    applied with `kubectl apply -f`, such as its CRDs."""
    real_helm = shutil.which("helm")
    assert real_helm, "helm is required"
    renders = tmp_path / "renders.yaml"
    applied = tmp_path / "applied.yaml"
    renders.write_text("")
    applied.write_text("")
    result, _ = run_install_operators(
        tmp_path,
        "--charts",
        str(charts),
        "--pull-secret",
        SECRET,
        *args,
        env={
            **env,
            "REAL_HELM": real_helm,
            "RENDERS": str(renders),
            "APPLIED": str(applied),
        },
        helm=_HELM,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr
    return tuple(
        [d for d in yaml.safe_load_all(path.read_text()) if d]
        for path in (renders, applied)
    )


def _render(tmp_path: Path, charts: Path, *args: str, env: dict[str, str]) -> list:
    return _run(tmp_path, charts, *args, env=env)[0]


def _crds(docs: list, group: str) -> dict[str, dict]:
    """The CRDs of an API group, by name."""
    return {
        d["metadata"]["name"]: d
        for d in docs
        if d.get("kind") == "CustomResourceDefinition" and d["spec"]["group"] == group
    }


def _chart_crds(charts: Path, member: str) -> list:
    tgz = next(charts.glob("gateway-helm-*.tgz"))
    with tarfile.open(tgz) as chart:
        names = [n for n in chart.getnames() if n.startswith(member)]
        return [
            d
            for name in names
            if name.endswith(".yaml")
            for d in yaml.safe_load_all(chart.extractfile(name).read())
            if d
        ]


def _fangorn_gateway_api_kinds() -> set[tuple[str, str]]:
    """Each Gateway API (kind, version) a Fangorn chart template creates."""
    found = set()
    for template in (INFRA / "helm").glob("*/templates/*.yaml"):
        found |= {
            (kind, version)
            for version, kind in re.findall(
                r"apiVersion: gateway\.networking\.k8s\.io/(\w+)\s*\nkind: (\w+)",
                template.read_text(),
            )
        }
    return found


def _chart_value(charts: Path, chart: str, path: str) -> str:
    tgz = next(charts.glob(f"{chart}-*.tgz"))
    out = subprocess.run(  # nosec B603 B607
        ["helm", "show", "values", str(tgz)], capture_output=True, text=True, check=True
    ).stdout
    value = yaml.safe_load(out)
    for key in path.split("."):
        value = value[key]
    return value


def _pod_spec(doc: dict) -> dict:
    spec = doc.get("spec") or {}
    if doc.get("kind") == "CronJob":
        spec = spec.get("jobTemplate", {}).get("spec", {})
    if doc.get("kind") != "Pod":
        spec = spec.get("template", {}).get("spec", {})
    return spec


def _problems(docs: list, prefix: str) -> list[str]:
    """Workload images not shipped under the prefix, and pods without the secret.

    A pod has the pull secret when its spec or its ServiceAccount names it.
    """
    shipped = _manifest_images()
    accounts = {
        d["metadata"]["name"]: d.get("imagePullSecrets") or []
        for d in docs
        if d.get("kind") == "ServiceAccount"
    }
    bad = []
    for doc in docs:
        name = f"{doc.get('kind')}/{doc.get('metadata', {}).get('name')}"
        annotations = doc.get("metadata", {}).get("annotations") or {}
        if annotations.get("helm.sh/hook") == "test":
            # A `helm test` pod, which no install runs: the OpenTelemetry
            # Operator chart's busybox pods have no switch, and the fork mirrors
            # no busybox for them (packages/infrastructure/AGENTS.md).
            continue
        if doc.get("kind") in _WORKLOADS:
            spec = _pod_spec(doc)
            containers = spec.get("containers", []) + spec.get("initContainers", [])
            secrets = (spec.get("imagePullSecrets") or []) + accounts.get(
                spec.get("serviceAccountName", "default"), []
            )
            if {"name": SECRET} not in secrets:
                bad.append(f"{name}: no pull secret")
        elif doc.get("kind") == "ClusterServingRuntime" and doc["metadata"]["name"] == (
            "kserve-sklearnserver"
        ):
            containers = doc["spec"]["containers"]
            if {"name": SECRET} not in (doc["spec"].get("imagePullSecrets") or []):
                bad.append(f"{name}: no pull secret")
        else:
            continue
        for container in containers:
            path = container["image"].removeprefix(f"{prefix}/")
            if path == container["image"] or path not in shipped:
                bad.append(f"{name}: {container['image']}")
    return bad


class TestEveryOperatorImageIsMirrored:
    def test_a_cluster_of_your_own(self, tmp_path: Path, charts: Path):
        docs = _render(tmp_path, charts, *full_values(tmp_path), env=CUSTOMER_ENV)
        assert len([d for d in docs if d.get("kind") == "Deployment"]) >= 6
        # The fork's operators render too, so their pods are checked like the rest.
        rendered = {
            d["metadata"]["labels"].get("app.kubernetes.io/name")
            for d in docs
            if d.get("kind") == "Deployment"
        }
        assert set(_FORK_OPERATORS) <= rendered, rendered
        assert _problems(docs, PREFIX) == []

    def test_eks_with_its_own_ecr(self, tmp_path: Path, charts: Path):
        """The real EKS branch, charts from disk: External Secrets, external-dns
        and metrics-server as well."""
        docs = _render(tmp_path, charts, env={**AWS_ENV, "MODE": "aws"})
        names = {d["metadata"]["name"] for d in docs if d.get("kind") == "Deployment"}
        assert {"external-dns", "metrics-server", "external-secrets"} <= names
        assert _problems(docs, f"{ECR}/fangorn-integ") == []


class TestTheGatewayApiChannel:
    """EKS keeps the Envoy Gateway chart's experimental channel; every other
    cluster gets the standard channel, which make dev's k3s already holds and
    Gateway API's safe-upgrades policy refuses to replace with experimental."""

    def test_a_cluster_of_your_own_applies_the_standard_channel(
        self, tmp_path: Path, charts: Path
    ):
        _, applied = _run(tmp_path, charts, *full_values(tmp_path), env=CUSTOMER_ENV)
        gateway_api = _crds(applied, "gateway.networking.k8s.io")
        annotations = [d["metadata"]["annotations"] for d in gateway_api.values()]
        assert {a["gateway.networking.k8s.io/channel"] for a in annotations} == {
            "standard"
        }
        assert {a["gateway.networking.k8s.io/bundle-version"] for a in annotations} == {
            V["GATEWAY_API_VERSION"]
        }
        served = {
            (d["spec"]["names"]["kind"], v["name"])
            for d in gateway_api.values()
            for v in d["spec"]["versions"]
            if v["served"]
        }
        assert _fangorn_gateway_api_kinds() <= served
        eks = _chart_crds(charts, "gateway-helm/charts/crds/crds/generated/")
        assert set(_crds(applied, "gateway.envoyproxy.io")) == set(
            _crds(eks, "gateway.envoyproxy.io")
        )

    def test_the_safe_upgrades_policy_is_left_to_the_envoy_gateway_release(
        self, tmp_path: Path, charts: Path
    ):
        """A dev cluster keeps the policy it has, which Traefik's CRD chart
        passes; the envoy-gateway release installs one where none exists."""
        _, applied = _run(tmp_path, charts, *full_values(tmp_path), env=CUSTOMER_ENV)
        assert {d["kind"] for d in applied} == {"CustomResourceDefinition"}

    def test_fangorn_creates_gateway_api_kinds(self):
        assert {("HTTPRoute", "v1"), ("Gateway", "v1")} <= _fangorn_gateway_api_kinds()


class TestPinsFollowTheirCharts:
    def test_kserve_runs_the_pinned_kube_rbac_proxy_from_public_registries(
        self, tmp_path: Path, charts: Path
    ):
        """The chart's own kube-rbac-proxy tag is older than the pinned one."""
        values = site_values(
            tmp_path, "features:\n  mlops: {enabled: true}\n", global_yaml="{}\n"
        )
        docs = _render(tmp_path, charts, *values, env=CUSTOMER_ENV)
        proxies = {
            c["image"]
            for d in docs
            if d.get("kind") == "Deployment"
            for c in _pod_spec(d).get("containers", [])
            if c["name"] == "kube-rbac-proxy"
        }
        assert proxies == {
            f"quay.io/brancz/kube-rbac-proxy:{V['KUBE_RBAC_PROXY_IMAGE_VERSION']}"
        }
        default = _chart_value(
            charts, "kserve-resources", "kserve.controller.rbacProxyImage"
        )
        assert default not in proxies

    def test_the_gateway_api_crds_are_the_bundle_gateway_api_version_names(
        self, charts: Path
    ):
        tgz = next(charts.glob("gateway-helm-*.tgz"))
        with tarfile.open(tgz) as chart:
            crds = chart.extractfile(
                "gateway-helm/charts/crds/crds/gatewayapi-crds.yaml"
            )
            text = crds.read().decode()
        bundles = set(
            re.findall(r"gateway.networking.k8s.io/bundle-version: (\S+)", text)
        )
        assert bundles == {V["GATEWAY_API_VERSION"]}
