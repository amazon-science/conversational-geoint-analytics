"""Failed-deploy diagnostics describe the pods that broke the deploy.

`helm-deploy-auth.sh` and `helm-deploy-observability.sh` picked pods with a
STATUS-column filter (`$3 != "Running"`), which skips Running-but-not-Ready
pods; `install-operators.sh` used `--field-selector=status.phase!=Running`,
which also skips CrashLoopBackOff (phase Running); `helm-deploy-gateway.sh`
described no pods at all. Only `helm-deploy-fangorn.sh` selected by READY count.
All five now share `_diagnose-lib.sh`, which selects by READY count.

The lib's functions run for real against a stub `kubectl`; the scripts are
checked statically, since their diagnostics only run after a failed
`helm upgrade` against a live cluster.
"""

from __future__ import annotations

import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_LIB = _SCRIPTS / "_diagnose-lib.sh"

# `kubectl get pods --no-headers`: NAME READY STATUS RESTARTS AGE
_PODS = """\
healthy           1/1   Running            0    5m
not-ready         0/1   Running            0    5m
half-ready        1/2   Running            0    5m
crashlooping      0/1   CrashLoopBackOff   7    5m
pending           0/1   Pending            0    5m
image-pull        0/1   ImagePullBackOff   0    5m
db-init-done      0/1   Completed          0    5m
errored           0/1   Error              0    5m
"""

_DIAGNOSED_SCRIPTS = [
    "helm-deploy-auth.sh",
    "helm-deploy-observability.sh",
    "helm-deploy-gateway.sh",
    "helm-deploy-fangorn.sh",
    "install-operators.sh",
]


def _run(call: str, kubectl_body: str) -> subprocess.CompletedProcess:
    lib = _LIB.read_text()
    script = (
        "set -euo pipefail\n"
        f"kubectl() {{\n{kubectl_body}\n}}\n"
        f"{lib}\n{call}\n"
        'echo "rc-after=$?"\n'
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "PODS": _PODS},
        timeout=30,
    )


_KUBECTL = """
case "$1 $2" in
  "get pods") printf '%s' "$PODS" ;;
  "describe pod") echo "described $3 in $5" ;;
esac
"""


class TestNotReadyPods:
    def test_selects_by_ready_count_not_status(self):
        result = _run("not_ready_pods fangorn-auth", _KUBECTL)
        assert result.returncode == 0, result.stderr
        names = result.stdout.splitlines()[:-1]
        assert names == [
            "not-ready",
            "half-ready",
            "crashlooping",
            "pending",
            "image-pull",
            "errored",
        ]

    def test_caps_the_number_of_pods(self):
        many = "".join(f"pod-{i} 0/1 CrashLoopBackOff 1 5m\n" for i in range(30))
        body = f"printf '%s' '{many}'"
        result = _run("not_ready_pods ns", body)
        assert result.returncode == 0, result.stderr
        assert len(result.stdout.splitlines()[:-1]) == 12

    def test_a_kubectl_failure_does_not_abort_the_caller(self):
        """It runs on the error path of `set -euo pipefail` scripts."""
        result = _run("not_ready_pods ns", "return 1")
        assert result.returncode == 0, result.stderr
        assert result.stdout == "rc-after=0\n"


class TestDescribeNotReadyPods:
    def test_describes_each_not_ready_pod_in_its_namespace(self):
        result = _run("describe_not_ready_pods fangorn-gateway 5", _KUBECTL)
        assert result.returncode == 0, result.stderr
        assert "described crashlooping in fangorn-gateway" in result.stdout
        assert "described not-ready in fangorn-gateway" in result.stdout
        assert "described healthy" not in result.stdout
        assert "described db-init-done" not in result.stdout
        assert "--- describe fangorn-gateway/crashlooping ---" in result.stderr


class TestScriptsUseTheLib:
    @pytest.mark.parametrize("script", _DIAGNOSED_SCRIPTS)
    def test_sources_the_lib(self, script: str):
        text = (_SCRIPTS / script).read_text()
        assert 'source "$SCRIPT_DIR/_diagnose-lib.sh"' in text

    @pytest.mark.parametrize("script", _DIAGNOSED_SCRIPTS)
    def test_failure_branch_selects_not_ready_pods(self, script: str):
        text = (_SCRIPTS / script).read_text()
        assert re.search(r"\b(describe_)?not_ready_pods\b", text), script

    @pytest.mark.parametrize("script", _DIAGNOSED_SCRIPTS)
    def test_no_status_or_phase_pod_filter_remains(self, script: str):
        text = (_SCRIPTS / script).read_text()
        assert '$3 != "Running"' not in text, script
        assert "status.phase!=Running" not in text, script
