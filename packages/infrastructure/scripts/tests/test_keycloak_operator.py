"""keycloak-operator.sh — the Keycloak Operator from upstream's plain manifests.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_keycloak_operator.py

Keycloak ships its operator as kubernetes/*.yml in keycloak/keycloak-k8s-resources,
not as a Helm chart, so the script owns what a chart would: fetching the files at
the pinned tag (or reading them from an air-gap bundle), namespacing the operator
into fangorn-auth and pointing its images at the ECR mirror on AWS. Teardown is
not here: keycloak_operator_teardown (_keycloak-operator-lib.sh) needs no files
and is covered in test_teardown_local.py.

Offline: a stub ``curl`` serves miniature copies of the upstream files (the same
shape: the ClusterRoleBinding subject in the ``keycloak`` namespace, the operator
Deployment with its Keycloak-image env) and records the URLs it was asked for; a
stub ``kubectl`` records every call but hands ``kustomize`` to the real kubectl,
so the render under test is the real kustomize output.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl
from packages.infrastructure.scripts.tests._install_operators_harness import SHIP

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "keycloak-operator.sh"
_PINS = _INFRA / "operator-versions.env"
_FILES_MANIFEST = _INFRA / "operator-files.manifest"
_ECR = "123456789012.dkr.ecr.us-west-2.amazonaws.com"
_CRDS = (
    "keycloaks.k8s.keycloak.org",
    "keycloakrealmimports.k8s.keycloak.org",
    "keycloakoidcclients.k8s.keycloak.org",
    "keycloaksamlclients.k8s.keycloak.org",
)


def _pin(name: str) -> str:
    match = re.search(rf"^{name}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{name} is not pinned in operator-versions.env"
    return match.group(1)


_VERSION = _pin("KEYCLOAK_OPERATOR_VERSION")


def _operator_objects(version: str) -> str:
    return f"""---
apiVersion: v1
kind: ServiceAccount
metadata:
  labels:
    app.kubernetes.io/name: keycloak-operator
    app.kubernetes.io/version: {version}
  name: keycloak-operator
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: keycloak-operator-clusterrole-binding
roleRef:
  kind: ClusterRole
  apiGroup: rbac.authorization.k8s.io
  name: keycloak-operator-clusterrole
subjects:
  - kind: ServiceAccount
    name: keycloak-operator
    namespace: keycloak
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: keycloakcontroller-role-binding
roleRef:
  kind: ClusterRole
  apiGroup: rbac.authorization.k8s.io
  name: keycloakcontroller-cluster-role
subjects:
  - kind: ServiceAccount
    name: keycloak-operator
---
apiVersion: apps/v1
kind: Deployment
metadata:
  labels:
    app.kubernetes.io/name: keycloak-operator
    app.kubernetes.io/version: {version}
  name: keycloak-operator
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: keycloak-operator
  template:
    metadata:
      labels:
        app.kubernetes.io/name: keycloak-operator
    spec:
      containers:
        - name: keycloak-operator
          image: quay.io/keycloak/keycloak-operator:{version}
          imagePullPolicy: Always
          env:
            - name: KUBERNETES_NAMESPACE
              valueFrom:
                fieldRef:
                  fieldPath: metadata.namespace
            - name: kc.operator.keycloak.image
              value: quay.io/keycloak/keycloak:{version}
            - name: RELATED_IMAGE_KEYCLOAK
              value: quay.io/keycloak/keycloak:{version}
      serviceAccountName: keycloak-operator
"""


def _crd(name: str) -> str:
    plural, group = name.split(".", 1)
    return f"""apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: {name}
spec:
  group: {group}
  names: {{kind: X, plural: {plural}}}
  scope: Namespaced
  versions: []
"""


def _files_dir(root: Path, version: str = _VERSION) -> Path:
    """An OPERATOR_FILES_DIR (the layout install.sh extracts from a bundle)."""
    out = root / "operator-files"
    (out / "keycloak-operator").mkdir(parents=True, exist_ok=True)
    for crd in _CRDS:
        (out / "keycloak-operator" / f"{crd}-v1.yml").write_text(_crd(crd))
    (out / "keycloak-operator" / "kubernetes.yml").write_text(
        _operator_objects(version)
    )
    return out


# kubectl: the k3s impersonation, plus `kustomize` through the real binary.
_KUBECTL_FALLTHROUGH = """
if [[ "$1" == kustomize ]]; then
    exec "$REAL_KUBECTL" "$@"
fi
if [[ "$1 $2" == "get namespace" ]]; then
    exit "${FAKE_NS_MISSING:-0}"
fi
exit 0
"""

# curl: serve the file named by the URL's last path segment from CURL_SERVE_DIR.
_CURL_STUB = """#!/usr/bin/env bash
out="" url=""
while (($#)); do
    case "$1" in
        -o) out="$2"; shift 2 ;;
        --retry) shift 2 ;;
        -*) shift ;;
        *) url="$1"; shift ;;
    esac
done
echo "$url" >> "$CURL_LOG"
cp "$CURL_SERVE_DIR/keycloak-operator/${url##*/}" "$out"
"""


@pytest.fixture
def env(tmp_path) -> dict[str, str]:
    real_kubectl = shutil.which("kubectl")
    assert real_kubectl, "kubectl is not on PATH (needed for `kubectl kustomize`)"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir, fallthrough=_KUBECTL_FALLTHROUGH)
    (bindir / "curl").write_text(_CURL_STUB)
    (bindir / "curl").chmod(0o755)
    return {
        "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(tmp_path),
        "REAL_KUBECTL": real_kubectl,
        "FAKE_KUBE_LOG": str(tmp_path / "kubectl.log"),
        "CURL_LOG": str(tmp_path / "curl.log"),
        "CURL_SERVE_DIR": str(_files_dir(tmp_path / "upstream")),
        "MODE": "local",
        "TARGET": "local",
    }


_AWS = {
    "MODE": "aws",
    "TARGET": "review1",
    "AWS_DEFAULT_REGION": "us-west-2",
    "AWS_ACCOUNT": "123456789012",
    "FANGORN_SKIP_CONFIG": "true",
}


def _run(env: dict[str, str], action: str, **extra: str):
    return subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPT), action],
        capture_output=True,
        text=True,
        env={**env, **extra},
        timeout=120,
    )


def _render(env: dict[str, str], **extra: str) -> list[dict]:
    r = _run(env, "render", **extra)
    assert r.returncode == 0, r.stdout + r.stderr
    # The k3s guard prints its confirmation first; the YAML follows.
    text = r.stdout[r.stdout.index("apiVersion:") :]
    return [d for d in yaml.safe_load_all(text) if d]


def _kubectl_calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "kubectl.log"
    calls = log.read_text().splitlines() if log.exists() else []
    # The k3s guard's reads are not the script's actions.
    return [
        c
        for c in calls
        if not c.startswith(("version", "config ", "get nodes", "kustomize"))
    ]


def _one(docs: list[dict], kind: str) -> dict:
    found = [d for d in docs if d["kind"] == kind]
    assert len(found) == 1, kind
    return found[0]


def _container(docs: list[dict]) -> dict:
    return _one(docs, "Deployment")["spec"]["template"]["spec"]["containers"][0]


def _env_map(container: dict) -> dict[str, str]:
    return {e["name"]: e.get("value") for e in container["env"]}


class TestTheFiles:
    def test_they_come_from_the_pinned_tag(self, env, tmp_path):
        _render(env)
        urls = (tmp_path / "curl.log").read_text().split()
        base = (
            "https://raw.githubusercontent.com/keycloak/keycloak-k8s-resources/"
            f"{_VERSION}/kubernetes/"
        )
        assert sorted(urls) == sorted(
            [base + f"{crd}-v1.yml" for crd in _CRDS] + [base + "kubernetes.yml"]
        )

    def test_air_gapped_reads_the_bundle_and_downloads_nothing(self, env, tmp_path):
        files = _files_dir(tmp_path / "bundle")
        docs = _render(env, OPERATOR_FILES_DIR=str(files))
        assert _one(docs, "Deployment")["metadata"]["name"] == "keycloak-operator"
        assert not (tmp_path / "curl.log").exists()

    def test_a_bundle_missing_a_file_fails(self, env, tmp_path):
        files = _files_dir(tmp_path / "bundle")
        (files / "keycloak-operator" / "kubernetes.yml").unlink()
        r = _run(env, "render", OPERATOR_FILES_DIR=str(files))
        assert r.returncode != 0
        assert "has no keycloak-operator/kubernetes.yml" in r.stderr

    def test_files_of_another_release_are_refused(self, env, tmp_path):
        files = _files_dir(tmp_path / "bundle", version="1.0.0")
        r = _run(env, "render", OPERATOR_FILES_DIR=str(files))
        assert r.returncode != 0
        assert f"is not release {_VERSION}" in r.stderr

    def test_the_manifest_lists_exactly_these_files(self):
        names = [
            line.split("|", 1)[0]
            for line in _FILES_MANIFEST.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        assert sorted(names) == sorted(
            [f"keycloak-operator/{crd}-v1.yml" for crd in _CRDS]
            + ["keycloak-operator/kubernetes.yml"]
        )


class TestTheRender:
    def test_everything_namespaced_lands_in_fangorn_auth(self, env):
        for doc in _render(env):
            if doc["kind"] == "ClusterRoleBinding":
                assert "namespace" not in doc["metadata"]
                continue
            assert doc["metadata"]["namespace"] == "fangorn-auth", doc["kind"]

    def test_the_cluster_role_binding_names_the_moved_service_account(self, env):
        """Upstream names the `keycloak` namespace; a plain namespace: would not
        rewrite it, and the operator would run without its cluster RBAC."""
        binding = _one(_render(env), "ClusterRoleBinding")
        assert binding["subjects"] == [
            {
                "kind": "ServiceAccount",
                "name": "keycloak-operator",
                "namespace": "fangorn-auth",
            }
        ]

    def test_local_keeps_the_upstream_images(self, env):
        container = _container(_render(env))
        assert container["image"] == f"quay.io/keycloak/keycloak-operator:{_VERSION}"
        assert (
            _env_map(container)["RELATED_IMAGE_KEYCLOAK"]
            == f"quay.io/keycloak/keycloak:{_VERSION}"
        )

    def test_aws_takes_every_image_from_the_mirror(self, env):
        container = _container(_render(env, **_AWS))
        mirror = f"{_ECR}/fangorn-review1"
        assert container["image"] == (f"{mirror}/keycloak/keycloak-operator:{_VERSION}")
        # A registry has the Keycloak rebuild under its ship tag.
        keycloak = f"{mirror}/keycloak/keycloak:{SHIP['keycloak']}"
        values = _env_map(container)
        assert values["RELATED_IMAGE_KEYCLOAK"] == keycloak
        assert values["kc.operator.keycloak.image"] == keycloak
        # The downward-API env survives the patch.
        assert "KUBERNETES_NAMESPACE" in values

    @pytest.mark.parametrize("mode", ["local", "aws"])
    def test_an_image_prefix_moves_every_image_on_any_cluster(self, env, mode):
        """install-operators.sh passes its IMAGE_PREFIX: the operator and the
        Keycloak it deploys sit under it at their operator-images.manifest paths,
        as `install.sh --registry` pushed them."""
        extra = _AWS if mode == "aws" else {}
        prefix = "artifactory.example.com/fangorn/fangorn-acme"
        container = _container(_render(env, **extra, IMAGE_PREFIX=prefix))
        assert container["image"] == f"{prefix}/keycloak/keycloak-operator:{_VERSION}"
        keycloak = f"{prefix}/keycloak/keycloak:{SHIP['keycloak']}"
        values = _env_map(container)
        assert values["RELATED_IMAGE_KEYCLOAK"] == keycloak
        assert values["kc.operator.keycloak.image"] == keycloak

    def test_an_empty_image_prefix_keeps_the_upstream_images(self, env):
        """MODE=local with no registry in the values: install-operators.sh passes
        IMAGE_PREFIX empty, and the operator pulls from quay.io as before."""
        container = _container(_render(env, IMAGE_PREFIX=""))
        assert container["image"] == f"quay.io/keycloak/keycloak-operator:{_VERSION}"

    @pytest.mark.parametrize("mode", ["local", "aws"])
    def test_the_pull_secret_reaches_the_operator_pod(self, env, mode):
        extra = _AWS if mode == "aws" else {}
        docs = _render(env, **extra, PULL_SECRET="fangorn-pull")
        spec = _one(docs, "Deployment")["spec"]["template"]["spec"]
        assert spec["imagePullSecrets"] == [{"name": "fangorn-pull"}]
        # The image patch and the env survive the second patch.
        assert "KUBERNETES_NAMESPACE" in _env_map(_container(docs))

    def test_no_pull_secret_adds_none(self, env):
        spec = _one(_render(env), "Deployment")["spec"]["template"]["spec"]
        assert "imagePullSecrets" not in spec

    @pytest.mark.parametrize("mode", ["local", "aws"])
    def test_every_mode_pulls_if_not_present(self, env, mode):
        """Upstream pulls Always, for the operator and (by its default
        kc.operator.keycloak.image-pull-policy) for the Keycloak it deploys.
        The images are pinned tags, so the repo standard IfNotPresent holds."""
        extra = _AWS if mode == "aws" else {}
        container = _container(_render(env, **extra))
        assert container["imagePullPolicy"] == "IfNotPresent"
        values = _env_map(container)
        assert values["kc.operator.keycloak.image-pull-policy"] == "IfNotPresent"
        assert "KUBERNETES_NAMESPACE" in values


class TestInstall:
    def test_crds_then_operator_then_rollout(self, env, tmp_path):
        r = _run(env, "install")
        assert r.returncode == 0, r.stdout + r.stderr
        calls = _kubectl_calls(tmp_path)
        crd_applies = [
            i
            for i, c in enumerate(calls)
            if c.startswith("apply --server-side --force-conflicts -f")
            and c.endswith("-v1.yml")
        ]
        operator = calls.index(next(c for c in calls if c.endswith("/operator.yaml")))
        rollout = calls.index(
            "rollout status deploy/keycloak-operator -n fangorn-auth --timeout=300s"
        )
        assert len(crd_applies) == 4
        assert max(crd_applies) < operator < rollout
        assert calls[operator].startswith("apply --server-side --force-conflicts")
        for crd in _CRDS:
            assert f"wait --for=condition=Established --timeout=60s crd/{crd}" in calls

    def test_it_creates_the_namespace_when_missing(self, env, tmp_path):
        r = _run(env, "install", FAKE_NS_MISSING="1")
        assert r.returncode == 0, r.stderr
        assert "create namespace fangorn-auth" in _kubectl_calls(tmp_path)

    def test_it_leaves_an_existing_namespace(self, env, tmp_path):
        _run(env, "install")
        assert "create namespace fangorn-auth" not in _kubectl_calls(tmp_path)


class TestGuard:
    def test_local_refuses_a_non_k3s_cluster(self, env, tmp_path):
        r = _run(env, "install", FAKE_KUBE_GIT_VERSION="v1.33.5-eks-3025e55")
        assert r.returncode != 0
        assert not [c for c in _kubectl_calls(tmp_path) if c.startswith("apply")]

    def test_uninstall_is_no_longer_an_action(self, env):
        """Teardown is keycloak_operator_teardown, shared with helm-destroy.sh."""
        r = _run(env, "uninstall")
        assert r.returncode == 2
        assert "Usage" in r.stderr

    def test_an_unknown_action_fails(self, env):
        r = _run(env, "upgrade")
        assert r.returncode == 2
        assert "Usage" in r.stderr
