"""Tests for new-env.sh — the scaffolder for a new environment.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

The deploy has no fallback: `helm-deploy-gateway.sh` exits 1 when an environment
has no gateway values file of its own, and `new-env.sh` is the only thing that
produces one. So the branch that matters most is the source suffix — cloning the
one environment that ships a `.tpl` (integ) must produce a `.tpl`, because a
template copied to a plain `.yaml` reaches the static branch of the deploy, which
runs no `envsubst` and would hand `${ACM_CERTIFICATE_ARN}` to the Service verbatim.

new-env.sh writes into the repo tree (config/deployments, clusters, helm/gateway),
so each test scaffolds a throwaway TARGET and removes all of its artifacts after.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "new-env.sh"
_INFRA = Path(__file__).resolve().parents[2]
_CLUSTERS = _INFRA / "clusters"
_DEPLOYMENTS = _INFRA / "config" / "deployments"
_GATEWAY = _INFRA / "helm" / "gateway"


def _run(target: str, src_env: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "HOME": str(Path.home()),
        "TARGET": target,
    }
    if src_env is not None:
        env["SRC_ENV"] = src_env
    return subprocess.run(  # nosec B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_INFRA),
    )


def _cleanup(target: str) -> None:
    shutil.rmtree(_CLUSTERS / target, ignore_errors=True)
    (_DEPLOYMENTS / f"{target}.yaml").unlink(missing_ok=True)
    (_GATEWAY / f"values-{target}.yaml").unlink(missing_ok=True)
    (_GATEWAY / f"values-{target}.yaml.tpl").unlink(missing_ok=True)


@pytest.fixture
def target():
    name = "pytest-newenv"
    _cleanup(name)
    yield name
    _cleanup(name)


class TestScaffold:
    def test_scaffolds_all_three_artifacts(self, target):
        result = _run(target)
        assert result.returncode == 0, result.stderr
        assert (_DEPLOYMENTS / f"{target}.yaml").is_file()
        assert (_CLUSTERS / target).is_dir()
        assert (_GATEWAY / f"values-{target}.yaml").is_file()

    def test_the_overlay_carries_every_template_manifest(self, target):
        result = _run(target)
        assert result.returncode == 0, result.stderr
        template = {path.name for path in (_CLUSTERS / "template").iterdir()}
        scaffolded = {path.name for path in (_CLUSTERS / target).iterdir()}
        assert "network-policy.yaml" in template
        assert scaffolded == template

    def test_the_config_is_prefilled_with_its_environment_name(self, target):
        result = _run(target)
        assert result.returncode == 0, result.stderr
        body = (_DEPLOYMENTS / f"{target}.yaml").read_text()
        assert f"environment: {target}" in body
        assert "CHANGE-ME" not in body

    def test_cloning_a_templated_environment_carries_the_suffix(self, target):
        # The clone must keep the .tpl suffix: a plain .yaml would be read by the
        # deploy's static branch verbatim, leaving ${ACM_CERTIFICATE_ARN} et al.
        # unexpanded — literals the empty-annotation guard cannot catch.
        result = _run(target, src_env="integ")
        assert result.returncode == 0, result.stderr
        assert (_GATEWAY / f"values-{target}.yaml.tpl").is_file()
        assert not (_GATEWAY / f"values-{target}.yaml").exists()


class TestRefusals:
    def test_refuses_when_the_gateway_destination_exists(self, target):
        (_GATEWAY / f"values-{target}.yaml").write_text("envoyProxy: {}\n")
        result = _run(target)
        assert result.returncode != 0
        assert "already exists" in result.stderr

    def test_refuses_a_missing_source(self, target):
        result = _run(target, src_env="nosuchsrc")
        assert result.returncode != 0
        assert "not found" in result.stderr
        assert not (_CLUSTERS / target).exists()
