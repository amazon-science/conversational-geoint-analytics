"""helm-deploy-data.sh deploys the local data services (the fangorn-data chart).

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_helm_deploy_data.py

The fangorn-data chart (formerly fangorn-dev) declares the platform Postgres as a
CloudNativePG Cluster and Valkey as a valkey-operator ValkeyCluster; the
operators run them. `make dev-infra` wraps this script, which must:

  1. run on a local k3s only — it sources _deploy-common.sh, so the cluster
     guard refuses anything else before helm or kubectl mutate it;
  2. refuse MODE=aws outright: AWS uses Aurora/ElastiCache;
  3. take both images from operator-versions.env (the chart has no fallback);
  4. not return before the Cluster and the ValkeyCluster are Ready — db-init, a
     pre-install hook of the fangorn release that follows, connects to the
     database, and the platform pods connect to Valkey.

helm and kubectl are stubs that log their argv; the developer's kubeconfig is
never reached.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._fake_kubectl import (
    EKS_GIT_VERSION,
    install_fake_kubectl,
)

_INFRA_DIR = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA_DIR / "scripts" / "helm-deploy-data.sh"
_PINS = _INFRA_DIR / "operator-versions.env"
_MAKEFILE = _INFRA_DIR.parents[1] / "Makefile"

# `helm status fangorn-dev` answers LEGACY_RELEASE (unset: not installed).
_HELM_STUB = """#!/usr/bin/env bash
echo "helm $*" >> "$TOOL_LOG"
if [[ "$1" == status ]]; then
    [[ -n "${LEGACY_RELEASE:-}" ]] && exit 0
    echo "Error: release: not found" >&2
    exit 1
fi
exit "${HELM_RC:-0}"
"""

# Every kubectl call the guard does not answer lands in the shared log, so the
# order of helm and the waits is observable. A wait exits WAIT_RC.
_KUBECTL_FALLTHROUGH = """echo "kubectl $*" >> "$TOOL_LOG"
if [[ "$1" == "wait" ]]; then exit "${WAIT_RC:-0}"; fi
exit 0
"""


def _pin(name: str) -> str:
    match = re.search(rf"^{name}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{name} is not pinned in operator-versions.env"
    return match.group(1)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir, fallthrough=_KUBECTL_FALLTHROUGH)
    (bindir / "helm").write_text(_HELM_STUB)
    (bindir / "helm").chmod(0o755)
    return {
        "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(tmp_path),
        "TOOL_LOG": str(tmp_path / "tools.log"),
        "MODE": "local",
    }


def _run(env: dict[str, str], **extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        env={**env, **extra},
        timeout=60,
    )


def _calls(env: dict[str, str]) -> list[str]:
    log = Path(env["TOOL_LOG"])
    return log.read_text().splitlines() if log.exists() else []


def _index(calls: list[str], pattern: str) -> int:
    for i, line in enumerate(calls):
        if re.search(pattern, line):
            return i
    raise AssertionError(f"no call matches {pattern!r} in {calls}")


class TestScope:
    def test_aws_is_refused(self, env):
        result = _run(env, MODE="aws", TARGET="integ")
        assert result.returncode != 0
        assert "AWS uses Aurora/ElastiCache" in result.stderr
        assert _calls(env) == []

    def test_mode_defaults_to_aws_and_is_refused(self, env):
        env = {k: v for k, v in env.items() if k != "MODE"}
        result = _run(env)
        assert result.returncode != 0
        assert "AWS uses Aurora/ElastiCache" in result.stderr

    def test_a_non_k3s_cluster_is_refused_before_anything_runs(self, env):
        result = _run(env, FAKE_KUBE_GIT_VERSION=EKS_GIT_VERSION)
        assert result.returncode != 0
        assert not [c for c in _calls(env) if c.startswith(("helm", "kubectl wait"))]

    def test_it_sources_the_deploy_common_guard(self):
        assert re.search(
            r'^source "\$SCRIPT_DIR/_deploy-common\.sh"$', _SCRIPT.read_text(), re.M
        )


class TestTheRelease:
    def test_it_installs_fangorn_data_into_the_platform_namespace(self, env):
        result = _run(env)
        assert result.returncode == 0, result.stderr
        helm = _calls(env)[_index(_calls(env), r"^helm upgrade --install ")]
        assert re.search(r"--install fangorn-data \S+/helm/fangorn-data ", helm)
        assert "--namespace fangorn-platform" in helm

    def test_the_images_come_from_the_pins(self, env):
        assert _run(env).returncode == 0
        helm = _calls(env)[_index(_calls(env), r"^helm upgrade --install ")]
        pg = _pin("CNPG_POSTGRES_IMAGE_VERSION")
        valkey = _pin("VALKEY_VERSION")
        assert f"postgresql.imageName=ghcr.io/cloudnative-pg/postgresql:{pg}" in helm
        assert f"valkey.image=docker.io/valkey/valkey:{valkey}" in helm

    def test_the_waits_name_the_crs_the_release_renders(self, env):
        assert _run(env).returncode == 0
        helm = _calls(env)[_index(_calls(env), r"^helm upgrade --install ")]
        assert "postgresql.clusterName=fangorn-pg" in helm
        assert "valkey.clusterName=fangorn-valkey" in helm


class TestTheLegacyRelease:
    def test_an_installed_fangorn_dev_release_stops_the_deploy(self, env):
        """Its CRs and Secrets would collide with fangorn-data's on ownership."""
        result = _run(env, LEGACY_RELEASE="1")
        assert result.returncode != 0
        assert "make clean-all && make dev" in result.stderr
        assert not [c for c in _calls(env) if c.startswith("helm upgrade")]

    def test_it_asks_in_the_platform_namespace(self, env):
        assert _run(env).returncode == 0
        _index(_calls(env), r"^helm status fangorn-dev --namespace fangorn-platform$")


class TestTheWaits:
    def test_cluster_then_valkey_cluster_after_the_release(self, env):
        assert _run(env).returncode == 0
        calls = _calls(env)
        helm = _index(calls, r"^helm upgrade --install fangorn-data ")
        pg = _index(
            calls,
            r"^kubectl wait --for=condition=Ready cluster/fangorn-pg "
            r"-n fangorn-platform --timeout=300s$",
        )
        valkey = _index(
            calls,
            r"^kubectl wait --for=condition=Ready valkeycluster/fangorn-valkey "
            r"-n fangorn-platform --timeout=300s$",
        )
        assert helm < pg < valkey

    def test_a_failed_wait_fails_the_deploy(self, env):
        result = _run(env, WAIT_RC="1")
        assert result.returncode != 0
        assert "Data services deploy failed" in result.stderr

    def test_a_failed_release_skips_the_waits(self, env):
        result = _run(env, HELM_RC="1")
        assert result.returncode != 0
        assert not [c for c in _calls(env) if c.startswith("kubectl wait")]


class TestTheMakeTarget:
    def test_dev_infra_runs_the_script_locally(self):
        result = subprocess.run(  # nosec B603 B607
            ["make", "--no-print-directory", "-n", "dev-infra"],
            capture_output=True,
            text=True,
            cwd=str(_MAKEFILE.parent),
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert re.search(
            r"^MODE=local \./packages/infrastructure/scripts/helm-deploy-data\.sh$",
            result.stdout,
            re.M,
        )

    def test_dev_deploys_the_data_services_before_the_platform(self):
        line = next(
            ln for ln in _MAKEFILE.read_text().splitlines() if ln.startswith("dev:")
        )
        prereqs = line.split("##")[0].split()
        assert prereqs.index("dev-infra") < prereqs.index("dev-platform")
