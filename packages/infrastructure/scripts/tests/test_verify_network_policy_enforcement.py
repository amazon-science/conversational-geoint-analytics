"""A deploy proves the VPC CNI enforces every NetworkPolicy, or names the gap.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_verify_network_policy_enforcement.py

The VPC CNI's controller writes a PolicyEndpoint for each NetworkPolicy it
enforces. ``verify-network-policy-enforcement.sh`` fails a cluster that turns the
controller on and leaves a policy without one, and warns about a cluster that
does not turn it on. kubectl is stubbed on PATH.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "verify-network-policy-enforcement.sh"

_KUBECTL_STUB = """#!/usr/bin/env bash
case "$2" in
    networkpolicies) [[ "$4" == fangorn-platform ]] && printf '%b' "$POLICIES" ;;
    policyendpoints) [[ "$4" == fangorn-platform ]] && printf '%b' "$ENDPOINTS" ;;
    configmap) printf '%s' "$CONTROLLER" ;;
esac
exit 0
"""


def _run(
    tmp_path: Path, *, controller: str, policies: str, endpoints: str
) -> subprocess.CompletedProcess:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "kubectl").write_text(_KUBECTL_STUB)
    (bindir / "kubectl").chmod(0o755)
    return subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPT)],
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
            "CONTROLLER": controller,
            "POLICIES": policies,
            "ENDPOINTS": endpoints,
            "FANGORN_POLICY_ENDPOINT_WAIT_SECONDS": "0",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


_TWO_POLICIES = "fangorn-platform/fangorn-litellm\\nfangorn-platform/fangorn-ollama\\n"


class TestAnEnforcingCluster:
    def test_passes_when_every_policy_has_its_policy_endpoint(self, tmp_path):
        run = _run(
            tmp_path,
            controller="true",
            policies=_TWO_POLICIES,
            endpoints=_TWO_POLICIES,
        )
        assert run.returncode == 0, run.stderr
        assert "each of 2 policies has its PolicyEndpoint" in run.stdout

    def test_fails_naming_a_policy_without_one(self, tmp_path):
        run = _run(
            tmp_path,
            controller="true",
            policies=_TWO_POLICIES,
            endpoints="fangorn-platform/fangorn-litellm\\n",
        )
        assert run.returncode != 0
        assert "fangorn-platform/fangorn-ollama" in run.stderr
        assert "fangorn-litellm" not in run.stderr


class TestAClusterThatDoesNotEnforce:
    def test_is_named_and_not_failed(self, tmp_path):
        run = _run(tmp_path, controller="", policies=_TWO_POLICIES, endpoints="")
        assert run.returncode == 0, run.stderr
        assert "enforces none of its 2 NetworkPolicies" in run.stderr


class TestAClusterWithNoPolicies:
    def test_passes(self, tmp_path):
        run = _run(tmp_path, controller="true", policies="", endpoints="")
        assert run.returncode == 0, run.stderr


class TestTheAwsDeploy:
    def test_runs_the_check_once_helm_is_done(self):
        deploy = (_SCRIPT.parent / "helm-deploy-fangorn.sh").read_text()
        check = deploy.index('"$SCRIPT_DIR/verify-network-policy-enforcement.sh"')
        assert deploy.rindex("--wait", 0, check) < check
