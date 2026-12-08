"""CA bundle injection validator — CI gate for NPE (Non-Person Entity) CA/airgapped deployments.

Runs `helm template` with global.caBundle.secretName set and verifies that
ALL platform pods receive the expected environment variables, volumeMounts,
and volumes. Also verifies that nothing is injected when the secret name
is empty (the default).

Invariants checked:
  1. When caBundle.secretName is set, every Deployment/CronJob container gets
     SSL_CERT_FILE, REQUESTS_CA_BUNDLE, AWS_CA_BUNDLE, NODE_EXTRA_CA_CERTS
  2. When caBundle.secretName is set, every pod spec has the ca-bundle volume
  3. When caBundle.secretName is set, every container has the ca-bundle volumeMount
  4. When caBundle.secretName is empty, no CA bundle artifacts are rendered
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

HELM_ROOT = Path(__file__).resolve().parent.parent
INFRA_ROOT = HELM_ROOT.parent
CHART_PATH = HELM_ROOT / "fangorn"
CLUSTERS_DIR = INFRA_ROOT / "clusters"
LOCAL_VALUES = CLUSTERS_DIR / "local" / "values.yaml"

CA_ENV_VARS = {
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "AWS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
}
CA_MOUNT_PATH = "/etc/ssl/certs/npe-ca.pem"
CA_VOLUME_NAME = "ca-bundle"
CA_SECRET_NAME = "npe-ca-bundle"  # noqa: S105  # pragma: allowlist secret


def _helm_template(set_overrides: dict[str, str] | None = None) -> list[dict]:
    """Run helm template and return parsed manifests."""
    cmd = ["helm", "template", "test", str(CHART_PATH), "-f", str(LOCAL_VALUES)]
    for key, value in (set_overrides or {}).items():
        cmd.extend(["--set", f"{key}={value}"])

    result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
    docs = list(yaml.safe_load_all(result.stdout))
    return [d for d in docs if d is not None]


def _extract_pod_specs(manifests: list[dict]) -> list[tuple[str, dict]]:
    """Extract (name, pod_spec) tuples from Deployments, CronJobs, and Jobs.

    Jobs are included so hook Jobs like db-init (which connect to Aurora over
    TLS) are held to the same CA-injection contract. Only the main `containers`
    are checked, not `initContainers` — a pure-local init step (copy a binary,
    generate a k8s secret) makes no outbound TLS call and needs no CA.
    """
    pods: list[tuple[str, dict]] = []
    for doc in manifests:
        kind = doc.get("kind", "")
        name = doc.get("metadata", {}).get("name", "")

        if kind == "Deployment":
            spec = doc.get("spec", {}).get("template", {}).get("spec", {})
            pods.append((name, spec))
        elif kind == "CronJob":
            spec = (
                doc
                .get("spec", {})
                .get("jobTemplate", {})
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
            )
            pods.append((name, spec))
        elif kind == "Job":
            spec = doc.get("spec", {}).get("template", {}).get("spec", {})
            pods.append((name, spec))
    return pods


def _get_container_env_names(container: dict) -> set[str]:
    """Extract environment variable names from a container spec."""
    return {env.get("name", "") for env in container.get("env", [])}


def _get_container_volume_mount_names(container: dict) -> set[str]:
    """Extract volumeMount names from a container spec."""
    return {vm.get("name", "") for vm in container.get("volumeMounts", [])}


def _get_pod_volume_names(pod_spec: dict) -> set[str]:
    """Extract volume names from a pod spec."""
    return {v.get("name", "") for v in pod_spec.get("volumes", [])}


class TestCaBundleEnabled:
    """Validate CA bundle is injected into all pods when enabled."""

    @pytest.fixture
    def manifests(self) -> list[dict]:
        return _helm_template({"global.caBundle.secretName": CA_SECRET_NAME})

    @pytest.fixture
    def pod_specs(self, manifests: list[dict]) -> list[tuple[str, dict]]:
        return _extract_pod_specs(manifests)

    def test_pod_specs_not_empty(self, pod_specs: list[tuple[str, dict]]):
        """Sanity check — chart must render at least one pod."""
        assert len(pod_specs) >= 5, f"Expected ≥5 pods, got {len(pod_specs)}"

    def test_all_pods_have_ca_env_vars(self, pod_specs: list[tuple[str, dict]]):
        """Every container must have all four CA environment variables."""
        missing: list[str] = []
        for name, spec in pod_specs:
            for container in spec.get("containers", []):
                env_names = _get_container_env_names(container)
                absent = CA_ENV_VARS - env_names
                if absent:
                    missing.append(f"{name}/{container.get('name')}: missing {absent}")

        assert not missing, "Containers missing CA env vars:\n" + "\n".join(
            f"  - {m}" for m in missing
        )

    def test_all_pods_have_ca_volume(self, pod_specs: list[tuple[str, dict]]):
        """Every pod spec must have the ca-bundle volume."""
        missing: list[str] = []
        for name, spec in pod_specs:
            volumes = _get_pod_volume_names(spec)
            if CA_VOLUME_NAME not in volumes:
                missing.append(name)

        assert not missing, "Pods missing ca-bundle volume:\n" + "\n".join(
            f"  - {m}" for m in missing
        )

    def test_all_containers_have_ca_volume_mount(
        self, pod_specs: list[tuple[str, dict]]
    ):
        """Every container must have the ca-bundle volumeMount."""
        missing: list[str] = []
        for name, spec in pod_specs:
            for container in spec.get("containers", []):
                mounts = _get_container_volume_mount_names(container)
                if CA_VOLUME_NAME not in mounts:
                    missing.append(f"{name}/{container.get('name')}")

        assert not missing, "Containers missing ca-bundle volumeMount:\n" + "\n".join(
            f"  - {m}" for m in missing
        )

    def test_ca_env_vars_point_to_mount_path(self, pod_specs: list[tuple[str, dict]]):
        """CA env vars must all point to the expected mount path."""
        wrong: list[str] = []
        for name, spec in pod_specs:
            for container in spec.get("containers", []):
                for env in container.get("env", []):
                    if env.get("name") in CA_ENV_VARS:
                        if env.get("value") != CA_MOUNT_PATH:
                            wrong.append(
                                f"{name}/{container.get('name')}: "
                                f"{env['name']}={env.get('value')}"
                            )

        assert not wrong, (
            f"CA env vars with wrong path (expected {CA_MOUNT_PATH}):\n"
            + "\n".join(f"  - {w}" for w in wrong)
        )

    def test_ca_volume_mount_uses_subpath_and_readonly(
        self, pod_specs: list[tuple[str, dict]]
    ):
        """volumeMount must use subPath (avoid shadowing) and readOnly."""
        wrong: list[str] = []
        for name, spec in pod_specs:
            for container in spec.get("containers", []):
                for vm in container.get("volumeMounts", []):
                    if vm.get("name") == CA_VOLUME_NAME:
                        if vm.get("subPath") != "ca.pem":
                            wrong.append(
                                f"{name}/{container.get('name')}: "
                                f"subPath={vm.get('subPath')}"
                            )
                        if vm.get("readOnly") is not True:
                            wrong.append(
                                f"{name}/{container.get('name')}: "
                                f"readOnly={vm.get('readOnly')}"
                            )

        assert not wrong, "ca-bundle volumeMount misconfigured:\n" + "\n".join(
            f"  - {w}" for w in wrong
        )

    def test_ca_volume_references_correct_secret(
        self, pod_specs: list[tuple[str, dict]]
    ):
        """The ca-bundle volume must reference the configured secret."""
        wrong: list[str] = []
        for name, spec in pod_specs:
            for volume in spec.get("volumes", []):
                if volume.get("name") == CA_VOLUME_NAME:
                    secret = volume.get("secret", {})
                    if secret.get("secretName") != CA_SECRET_NAME:
                        wrong.append(f"{name}: secretName={secret.get('secretName')}")

        assert not wrong, "ca-bundle volumes with wrong secretName:\n" + "\n".join(
            f"  - {w}" for w in wrong
        )


class TestCaBundleDisabled:
    """Validate no CA bundle artifacts when disabled (default)."""

    @pytest.fixture
    def manifests(self) -> list[dict]:
        return _helm_template()

    @pytest.fixture
    def pod_specs(self, manifests: list[dict]) -> list[tuple[str, dict]]:
        return _extract_pod_specs(manifests)

    def test_pod_specs_not_empty(self, pod_specs: list[tuple[str, dict]]):
        """Sanity check — chart must render at least one pod."""
        assert len(pod_specs) >= 5, f"Expected ≥5 pods, got {len(pod_specs)}"

    def test_no_ca_env_vars(self, pod_specs: list[tuple[str, dict]]):
        """No CA environment variables should be present."""
        found: list[str] = []
        for name, spec in pod_specs:
            for container in spec.get("containers", []):
                env_names = _get_container_env_names(container)
                present = CA_ENV_VARS & env_names
                if present:
                    found.append(f"{name}/{container.get('name')}: has {present}")

        assert not found, "CA env vars found when caBundle disabled:\n" + "\n".join(
            f"  - {f}" for f in found
        )

    def test_no_ca_volume(self, pod_specs: list[tuple[str, dict]]):
        """No ca-bundle volume should be present."""
        found: list[str] = []
        for name, spec in pod_specs:
            volumes = _get_pod_volume_names(spec)
            if CA_VOLUME_NAME in volumes:
                found.append(name)

        assert not found, (
            "ca-bundle volume found when caBundle disabled:\n"
            + "\n".join(f"  - {f}" for f in found)
        )

    def test_no_ca_volume_mount(self, pod_specs: list[tuple[str, dict]]):
        """No ca-bundle volumeMount should be present."""
        found: list[str] = []
        for name, spec in pod_specs:
            for container in spec.get("containers", []):
                mounts = _get_container_volume_mount_names(container)
                if CA_VOLUME_NAME in mounts:
                    found.append(f"{name}/{container.get('name')}")

        assert not found, (
            "ca-bundle volumeMount found when caBundle disabled:\n"
            + "\n".join(f"  - {f}" for f in found)
        )
