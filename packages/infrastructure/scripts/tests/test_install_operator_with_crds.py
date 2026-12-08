"""install_operator_with_crds — pull a chart, apply its crds/, install from the pull.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_install_operator_with_crds.py

The Valkey, Fluent and Spark operators need their CRDs applied server-side from
the pinned chart before the release (Helm installs crds/ once and never upgrades
them), so all three run the same pull → apply → install sequence. The helper owns it,
and owns the chart's temp dir: it is removed when the install finishes and, via
the script's one EXIT trap, when any step fails under `set -e` — a hand-rolled
`rm -rf` after the install never ran on failure.

The golden sequences below are what the hand-rolled blocks issued before the
helper existed, captured with the same stubs, moved onto the registry scheme
(the pull through pull_chart, `-d` for `--untardir`, and on EKS the operator
image split at IMAGE_PREFIX, which names the same image); the helper must
reproduce them command for command. `helm` and `kubectl` are shell functions
that record every call, and the shipped sections run as-is.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "install-operators.sh"
_INFRA = _SCRIPT.parents[1]

_PINS = (
    f'source "{_INFRA / "operator-versions.env"}"\n'
    f'source "{_INFRA / "scripts" / "_manifest-lib.sh"}"\n'
    "VALKEY_OPERATOR_VERSION=0.8.0\n"
    "VALKEY_OPERATOR_IMAGE_VERSION=v0.8.0\n"
    "FLUENT_OPERATOR_VERSION=4.3.0\n"
    "FLUENT_OPERATOR_IMAGE_VERSION=3.10.0\n"
    "ECR_HELM=oci://ecr.example/fangorn-x-helm\n"
    "ECR_REGISTRY=ecr.example\n"
    "TARGET=x\n"
)

# The release-tracking globals install_operator reads, as the script defines
# them, plus recording stubs. `helm pull` untars a chart with an empty crds/;
# STUB_FAIL names the one step that fails (pull, apply or upgrade).
_PRELUDE = r"""
set -euo pipefail
OPERATOR_APPLIED=":"
operator_applied() { [[ "$OPERATOR_APPLIED" == *":$1:"* ]]; }
_record_applied()  { OPERATOR_APPLIED="${OPERATOR_APPLIED}$1:"; }
helm() {
    printf "helm %s\n" "$*" >> "$ACTIONS"
    case "$1" in
        list) echo "[]" ;;
        get) [[ "$2" == values ]] && echo "{}" ;;
        pull)
            [[ "$STUB_FAIL" == pull ]] && return 1
            local dir="" prev=""
            for a in "$@"; do [[ "$prev" == -d ]] && dir="$a"; prev="$a"; done
            mkdir -p "$dir/$STUB_CHART/crds"
            ;;
        upgrade) [[ "$STUB_FAIL" == upgrade ]] && return 1 ;;
    esac
    return 0
}
kubectl() {
    printf "kubectl %s\n" "$*" >> "$ACTIONS"
    [[ "$1" == apply && "$STUB_FAIL" == apply ]] && return 1
    return 0
}
"""

_FUNCTIONS = (
    "chart_name",
    "chart_url",
    "pull_chart",
    "changed_set_value",
    "install_operator",
    "_remove_temp_dirs",
    "_track_temp_dir",
    "install_operator_with_crds",
)

_FLUENT_SETS = (
    "--set fluentbit.enable=false --set containerRuntime=containerd "
    "--set fluentbit.input.systemd.enable=false "
    "--set operator.disableComponentControllers=fluentd "
    "--set operator.image.tag=3.10.0 "
    "--set operator.resources.requests.cpu=50m "
    "--set operator.resources.requests.memory=64Mi "
    "--set operator.resources.limits.cpu=200m "
    "--set operator.resources.limits.memory=256Mi --wait --timeout 10m"
)

# What the pre-helper blocks issued, with the chart temp dir as <DIR>.
_GOLDEN = {
    ("valkey-operator", "local"): [
        "helm pull valkey-operator --repo https://valkey.io/valkey-helm "
        "--version 0.8.0 --untar -d <DIR>",
        "kubectl apply --server-side --force-conflicts -f <DIR>/valkey-operator/crds/",
        "helm list -a -n fangorn-infrastructure -f ^valkey-operator$ -o json",
        "helm upgrade --install valkey-operator <DIR>/valkey-operator "
        "--version 0.8.0 -n fangorn-infrastructure --create-namespace "
        "--set image.tag=v0.8.0 --set metrics.enabled=false --wait --timeout 5m",
        "kubectl rollout status deploy/valkey-operator -n fangorn-infrastructure "
        "--timeout=300s",
    ],
    ("valkey-operator", "aws"): [],
    ("fluent-operator", "local"): [
        "helm pull fluent-operator --repo https://fluent.github.io/helm-charts "
        "--version 4.3.0 --untar -d <DIR>",
        "kubectl apply --server-side --force-conflicts -f <DIR>/fluent-operator/crds/",
        "helm list -a -n fangorn-infrastructure -f ^fluent-operator$ -o json",
        "helm upgrade --install fluent-operator <DIR>/fluent-operator "
        "--version 4.3.0 -n fangorn-infrastructure --create-namespace " + _FLUENT_SETS,
        "kubectl rollout status deploy/fluent-operator -n fangorn-infrastructure "
        "--timeout=300s",
    ],
    ("fluent-operator", "aws"): [
        "helm pull oci://ecr.example/fangorn-x-helm/fluent-operator "
        "--version 4.3.0 --untar -d <DIR>",
        "kubectl apply --server-side --force-conflicts -f <DIR>/fluent-operator/crds/",
        "helm list -a -n fangorn-infrastructure -f ^fluent-operator$ -o json",
        "helm upgrade --install fluent-operator <DIR>/fluent-operator "
        "--version 4.3.0 -n fangorn-infrastructure --create-namespace "
        + _FLUENT_SETS
        + " --set operator.image.registry=ecr.example/fangorn-x"
        " --set operator.image.repository=fluent/fluent-operator/fluent-operator",
        "kubectl rollout status deploy/fluent-operator -n fangorn-infrastructure "
        "--timeout=300s",
    ],
}

_SECTIONS = {
    "valkey-operator": ("# 2e. Valkey Operator", "# 2f. cert-manager readiness"),
    "fluent-operator": ("# 2h. The Fluent Operator", "# 3. KServe"),
}


def _mode(mode: str) -> str:
    """MODE and the scheme install-operators.sh resolves for it with no registry
    in the values: EKS from its ECR, any other cluster from the manifest."""
    if mode == "aws":
        return (
            "MODE=aws\nIMAGE_PREFIX=ecr.example/fangorn-x\n"
            'CHART_SOURCE="$ECR_HELM"\nPULL_SECRET=""\n'
        )
    return f'MODE={mode}\nIMAGE_PREFIX=""\nCHART_SOURCE=""\nPULL_SECRET=""\n'


def _section(chart: str) -> str:
    """The shipped install section for `chart`, run as-is."""
    text = _SCRIPT.read_text()
    start_marker, end_marker = _SECTIONS[chart]
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start)]


def _functions() -> str:
    return "".join(extract_function(_SCRIPT, name) + "\n" for name in _FUNCTIONS)


def _run(
    tmp_path: Path, body: str, chart: str, fail: str = ""
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    """Run `body` under the stubs; returns the result, the calls, and TMPDIR."""
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    actions = tmp_path / "actions.txt"
    result = subprocess.run(  # nosec B603 B607
        ["bash", "-c", _PRELUDE + _PINS + _functions() + body],
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(Path.home()),
            "TMPDIR": str(tmpdir),
            "ACTIONS": str(actions),
            "STUB_CHART": chart,
            "STUB_FAIL": fail,
        },
        timeout=60,
    )
    raw = actions.read_text() if actions.exists() else ""
    calls = re.sub(re.escape(str(tmpdir)) + r"/tmp\.\w+", "<DIR>", raw).splitlines()
    return result, calls, tmpdir


class TestSameSequenceAsTheHandRolledBlocks:
    @pytest.mark.parametrize(("chart", "mode"), sorted(_GOLDEN))
    def test_the_shipped_section_issues_the_golden_calls(self, tmp_path, chart, mode):
        result, calls, tmpdir = _run(tmp_path, _mode(mode) + _section(chart), chart)
        assert result.returncode == 0, result.stderr
        assert calls == _GOLDEN[(chart, mode)]
        assert list(tmpdir.iterdir()) == []

    @pytest.mark.parametrize("chart", sorted(_SECTIONS))
    def test_the_section_installs_through_the_helper(self, chart):
        section = _section(chart)
        assert f"install_operator_with_crds {chart} fangorn-infrastructure " in section
        assert "mktemp" not in section
        assert "helm pull" not in section


class TestTheTempDirIsRemovedOnFailure:
    @pytest.mark.parametrize("fail", ["pull", "apply", "upgrade"])
    @pytest.mark.parametrize(
        ("chart", "mode"),
        [
            ("valkey-operator", "local"),
            ("fluent-operator", "local"),
            ("fluent-operator", "aws"),
        ],
    )
    def test_a_failing_step_aborts_and_leaves_no_temp_dir(
        self, tmp_path, chart, mode, fail
    ):
        result, calls, tmpdir = _run(
            tmp_path, _mode(mode) + _section(chart), chart, fail=fail
        )
        assert result.returncode != 0
        assert list(tmpdir.iterdir()) == []
        # set -e stops at the failing step: nothing after it ran.
        assert not any("rollout status" in call for call in calls)
        if fail != "upgrade":
            assert not any(call.startswith("helm upgrade") for call in calls)

    def test_an_earlier_tracked_dir_is_still_removed(self, tmp_path):
        """The helper re-arms the one EXIT trap; it must not drop the Envoy
        Gateway chart dir tracked before it."""
        body = (
            _mode("local") + 'EG_TMP="$(mktemp -d)"\n'
            '_track_temp_dir "$EG_TMP"\n'
            "install_operator_with_crds valkey-operator fangorn-infrastructure "
            '"$VALKEY_OPERATOR_VERSION"\n'
        )
        result, _, tmpdir = _run(tmp_path, body, "valkey-operator", fail="apply")
        assert result.returncode != 0
        assert list(tmpdir.iterdir()) == []


class TestOneExitTrap:
    def test_only_the_tracker_sets_a_trap(self):
        """A second `trap … EXIT` would replace the tracker's and leak its dirs."""
        text = _SCRIPT.read_text()
        tracker = extract_function(_SCRIPT, "_track_temp_dir")
        outside = text.replace(tracker, "")
        assert not re.search(r"^\s*trap\b", outside, re.M)
        assert re.search(r"^\s*trap _remove_temp_dirs EXIT$", tracker, re.M)
