"""helm-deploy-fangorn.sh turns NetworkPolicy enforcement on after the upgrade.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_helm_deploy_network_policy.py

``clusters/<spec>/network-policy.yaml`` switches the EKS Auto Mode
network-policy controller on, and from then on every NetworkPolicy in the
cluster is enforced. The policies must be the ones this deploy rendered, so the
file is applied after a successful ``helm upgrade`` and never after a failed
one. A spec without the file (local k3s enforces with its own CNI) applies
nothing. helm and kubectl are stubbed on PATH, so the test is offline.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._fake_kubectl import (
    install_fake_kubectl,
)

_INFRA = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA / "scripts" / "helm-deploy-fangorn.sh"
_SPEC = "netpoltest"

_HELM_STUB = """#!/usr/bin/env bash
echo "helm-$1" >> "$ORDER_LOG"
[[ "$1" == "upgrade" ]] && exit "${HELM_EXIT:-0}"
exit 0
"""

# Runs after the local-k3s guard's reads, which _fake_kubectl answers.
_KUBECTL_FALLTHROUGH = """if [[ "$1" == "apply" ]]; then
    echo "kubectl-apply $*" >> "$ORDER_LOG"
fi
exit 0
"""

_CONTROLLER_ON = """apiVersion: v1
kind: ConfigMap
metadata:
  name: amazon-vpc-cni
  namespace: kube-system
data:
  enable-network-policy-controller: "true"
"""


@pytest.fixture
def deploy(tmp_path: Path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "helm").write_text(_HELM_STUB)
    (bindir / "helm").chmod(0o755)
    install_fake_kubectl(bindir, fallthrough=_KUBECTL_FALLTHROUGH)
    infra = tmp_path / "infra"
    (infra / "clusters" / _SPEC).mkdir(parents=True)
    order_log = tmp_path / "order.log"

    def run(*, policy_file: bool, helm_exit: int = 0) -> tuple[int, list[str]]:
        if policy_file:
            (infra / "clusters" / _SPEC / "network-policy.yaml").write_text(
                _CONTROLLER_ON
            )
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_SCRIPT)],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                "HOME": str(Path.home()),
                "MODE": "local",
                "TARGET": _SPEC,
                "CLUSTER_SPEC": _SPEC,
                "S3_BUCKET": "fangorn-test-bucket",
                "FANGORN_SKIP_CONFIG": "true",
                "FANGORN_INFRA_DIR": str(infra),
                "FANGORN_REPO_ROOT": str(tmp_path),
                "FANGORN_CERTS_MANIFEST": str(tmp_path / "no-certs.yaml"),
                "ORDER_LOG": str(order_log),
                "HELM_EXIT": str(helm_exit),
            },
            cwd=str(_INFRA),
            timeout=60,
            check=False,
        )
        lines = order_log.read_text().splitlines() if order_log.exists() else []
        return result.returncode, lines

    return run


def _enforcement_applies(lines: list[str]) -> list[int]:
    return [i for i, line in enumerate(lines) if "network-policy.yaml" in line]


class TestEnforcementOrder:
    def test_the_policy_file_is_applied_only_after_helm_upgrade(self, deploy):
        code, lines = deploy(policy_file=True)
        assert code == 0, lines
        upgrade = lines.index("helm-upgrade")
        applies = _enforcement_applies(lines)
        assert applies, lines
        assert all(i > upgrade for i in applies), lines

    def test_a_failed_upgrade_never_turns_enforcement_on(self, deploy):
        code, lines = deploy(policy_file=True, helm_exit=1)
        assert code != 0
        assert "helm-upgrade" in lines
        assert _enforcement_applies(lines) == [], lines

    def test_a_spec_without_the_file_applies_nothing(self, deploy):
        code, lines = deploy(policy_file=False)
        assert code == 0, lines
        assert _enforcement_applies(lines) == [], lines


class TestTheDeployScripts:
    def test_runs_after_enforcement_is_applied(self):
        deploy = _SCRIPT.read_text()
        apply = deploy.index('kubectl apply -f "$NETWORK_POLICY_FILE"')
        verify = deploy.index('"$SCRIPT_DIR/verify-network-policy-enforcement.sh"')
        upgrade = deploy.index('helm "${UPGRADE_ARGS[@]}" --wait')
        env_check = deploy.index("\nverify_live_env_matches_release\n")
        assert upgrade < env_check < apply < verify

    def test_no_other_deploy_step_applies_the_policy_file(self):
        appliers = sorted(
            path.name
            for path in _SCRIPT.parent.glob("*.sh")
            if "network-policy.yaml" in path.read_text()
        )
        assert appliers == ["helm-deploy-fangorn.sh", "new-env.sh"]
