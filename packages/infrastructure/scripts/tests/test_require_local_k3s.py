"""The local-k3s guard: local-only operations refuse any cluster but a local k3s.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

`make dev`, `make clean-all` and every MODE=local deploy script mutate whatever
cluster the current kubeconfig points at. Pointed at EKS, `make clean-all`
deletes PVCs and namespaces. ``require-local-k3s.sh`` is the single gate, and it
decides from the cluster (server gitVersion, node providerIDs, loopback API
server), never from the context name, which proves nothing. These tests pin:

- the guard's verdict for k3s, EKS, mixed, empty and unreachable clusters, and
  the FANGORN_ALLOW_REMOTE_K3S opt-in for a k3s on another host;
- that the script carries no context-name literal;
- that every local-only make target that mutates the cluster depends on
  ``k8s-check`` (clean-all checking before it stops port-forwards or cleans),
  that no AWS target does, and that the guard really stops ``make clean``,
  ``make clean-all`` and ``make dev`` before they touch a cluster;
- that ``_deploy-common.sh`` runs the guard for MODE=local and never for
  MODE=aws, and that the scripts outside it guard their localhost fallback.

kubectl is the stub in :mod:`_fake_kubectl`; ``FAKE_KUBE_*`` turn it into EKS.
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

_SCRIPTS = Path(__file__).resolve().parents[1]
_INFRA = _SCRIPTS.parent
_REPO = _INFRA.parents[1]
_GUARD = _SCRIPTS / "require-local-k3s.sh"
_DEPLOY_COMMON = _SCRIPTS / "_deploy-common.sh"
_MAKEFILE = _REPO / "Makefile"
_SYSTEM_PATH = "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"

_EKS = {
    "FAKE_KUBE_GIT_VERSION": EKS_GIT_VERSION,
    "FAKE_KUBE_PROVIDER_IDS": "aws:///us-east-1a/i-0123456789abcdef0",
    "FAKE_KUBE_SERVER": "https://ABCDEF0123456789.gr7.us-east-1.eks.amazonaws.com",
}

# Local-only targets that mutate the current cluster. Each must depend on
# k8s-check. The full reasoning per target is in the Makefile and the
# infrastructure AGENTS.md.
_GUARDED = {
    "infrastructure",
    "deploy-ui-prod",
    "dev-ui-dev",
    "dev",
    "redeploy",
    "dev-infra",
    "dev-auth",
    "dev-platform",
    "dev-mlops",
    "dev-gateway",
    "dev-observability",
    "clean",
    "clean-all",
    "port-forward",
    "register-servers",
    "register-datasets",
    "configure-llm-policy",
    "capability-rollback",
    "restart",
    "restart-%",
    "mlops-cleanup",
    "db-migrate",
    "aws-secret",
    "refresh-creds",
    "keplr-secret",
    "litellm-secret",
}

# Targets that call kubectl/helm or an infrastructure script but must NOT get
# the guard, each with the reason. A new cluster-touching target lands in
# neither set and fails test_every_cluster_touching_target_is_classified.
_UNGUARDED = {
    # Read-only views of the current cluster.
    "status": "read-only",
    "status-%": "read-only",
    "gateway-status": "read-only",
    "logs": "read-only",
    "logs-%": "read-only",
    "logs-keycloak": "read-only",
    "watch": "read-only",
    "shell-%": "interactive exec into a pod the developer chose",
    "stop-port-forward": "kills local processes only; must work with no cluster",
    "print-ship-tag": "prints a tag from the repository; reads no cluster",
    "unit-helm": "unit tests: helm template renders, no cluster",
    "unit-infra-scripts": "unit tests: scripts run against fake kubectl/helm",
    "build-third-party": (
        "imports into this host's k3s containerd (`k3s ctr`), never a kubeconfig "
        "cluster; IMPORT_TO_K3S=false skips it"
    ),
    # Cluster-agnostic: documented for AWS and air-gapped clusters too.
    "register-servers-job": "in-cluster Job, also used on AWS/air-gapped clusters",
    # AWS / EKS targets, selected by TARGET=<env>.
    "eval": "runs the eval Job on an EKS env (TARGET=, ECR image)",
    "eval-build": "builds to ECR and runs the eval Job on an EKS env",
    "bootstrap-env": "AWS",
    "bootstrap-env-check": "AWS",
    "bootstrap-env-dry-run": "AWS",
    "bootstrap-env-phase": "AWS",
    "deploy-aws": "AWS",
    "deploy-observability": "AWS",
    "new-env": "AWS scaffold, no cluster",
    "mirror-charts": "pushes to ECR, no cluster",
    # Offline bundle builds; no cluster.
    "bundle": "offline",
    "bundle-source": "offline: git bundle + build inputs",
    "fetch-build-inputs": "downloads build inputs, no cluster",
    "bundle-images": "offline",
    "bundle-operators": "offline",
    "bundle-charts": "offline",
    # Rebuilds an image on a bundle's (docker); --import-k3s loads it into this
    # node's own k3s containerd (sudo k3s ctr), as on a cluster of your own.
    "rebuild-from-bundle": "offline image rebuild; no kubectl",
    "bundle-dev-infra": "offline",
    "bundle-dev-env": "offline",
}

_AWS_TARGETS = {
    "bootstrap-env",
    "bootstrap-env-check",
    "bootstrap-env-dry-run",
    "bootstrap-env-phase",
    "deploy-aws",
    "deploy-observability",
    "new-env",
    "eval",
    "eval-build",
    "register-servers-job",
}

_RULE = re.compile(r"^([A-Za-z0-9_.%-]+):(?![=:])([^\n]*)$")
_CLUSTER_CALL = re.compile(
    r"\bkubectl\b|\bhelm\b|packages/infrastructure/scripts/|run-eval\.sh"
)
# Verbs that change a cluster (or expose it on localhost) if they reach one.
_MUTATING = re.compile(
    r"^(apply|create|delete|patch|label|annotate|rollout|port-forward|replace"
    r"|scale|set|exec|uninstall|upgrade|install)\b"
)


def _rules() -> dict[str, tuple[list[str], list[str]]]:
    """Map each explicit Makefile target to (prerequisites, recipe lines)."""
    rules: dict[str, tuple[list[str], list[str]]] = {}
    current: str | None = None
    for line in _MAKEFILE.read_text().splitlines():
        if line.startswith("\t"):
            if current is not None:
                rules[current][1].append(line)
            continue
        match = _RULE.match(line)
        if match and not line.startswith((".PHONY", "#")):
            current = match.group(1)
            prereqs = match.group(2).split("##", 1)[0].split()
            rules[current] = (prereqs, [])
        elif line.strip() and not line.startswith("#"):
            current = None
    return rules


def _run_guard(
    tmp_path: Path, **env_overrides: str
) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    install_fake_kubectl(bindir)
    env = {"PATH": f"{bindir}:{_SYSTEM_PATH}", "HOME": str(tmp_path)}
    env.update(env_overrides)
    return subprocess.run(  # nosec B607
        ["bash", str(_GUARD)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def _recorders(bindir: Path, log: Path) -> None:
    """Stubs that log argv; kubectl impersonates the cluster.

    pkill and setsid are stubbed too, so a regression that reaches
    stop-port-forward or port-forward cannot touch the developer's real
    port-forwards: it only shows up in the log.
    """
    install_fake_kubectl(bindir)
    for tool in ("helm", "pkill", "setsid"):
        stub = bindir / tool
        stub.write_text(f'#!/usr/bin/env bash\necho "{tool} $*" >> "{log}"\nexit 0\n')
        stub.chmod(0o755)


class TestGuardVerdict:
    def test_local_k3s_passes(self, tmp_path):
        result = _run_guard(tmp_path)
        assert result.returncode == 0, result.stderr
        assert "Local k3s confirmed" in result.stdout

    def test_multi_node_k3s_passes(self, tmp_path):
        result = _run_guard(
            tmp_path, FAKE_KUBE_PROVIDER_IDS="k3s://node-a\nk3s://node-b"
        )
        assert result.returncode == 0, result.stderr
        assert "2 k3s node(s)" in result.stdout

    @pytest.mark.parametrize("server", ["https://localhost:6443", "https://[::1]:6443"])
    def test_every_loopback_spelling_passes(self, tmp_path, server):
        result = _run_guard(tmp_path, FAKE_KUBE_SERVER=server)
        assert result.returncode == 0, result.stderr

    def test_eks_server_version_is_refused(self, tmp_path):
        result = _run_guard(tmp_path, FAKE_KUBE_GIT_VERSION=EKS_GIT_VERSION)
        assert result.returncode != 0
        assert EKS_GIT_VERSION in result.stderr
        assert "EKS build" in result.stderr

    def test_a_non_k3s_server_version_is_refused(self, tmp_path):
        result = _run_guard(tmp_path, FAKE_KUBE_GIT_VERSION="v1.35.0")
        assert result.returncode != 0
        assert "no +k3s build tag" in result.stderr

    def test_full_eks_impersonation_is_refused_and_reports_what_it_saw(self, tmp_path):
        result = _run_guard(tmp_path, **_EKS)
        assert result.returncode != 0
        assert "whatever-the-machine-calls-it" in result.stderr
        assert _EKS["FAKE_KUBE_SERVER"] in result.stderr
        assert _EKS["FAKE_KUBE_PROVIDER_IDS"] in result.stderr
        assert EKS_GIT_VERSION in result.stderr

    def test_aws_provider_id_is_refused(self, tmp_path):
        result = _run_guard(
            tmp_path, FAKE_KUBE_PROVIDER_IDS=_EKS["FAKE_KUBE_PROVIDER_IDS"]
        )
        assert result.returncode != 0
        assert "is not k3s://" in result.stderr

    def test_mixed_provider_ids_are_refused(self, tmp_path):
        result = _run_guard(
            tmp_path,
            FAKE_KUBE_PROVIDER_IDS=f"k3s://node-a\n{_EKS['FAKE_KUBE_PROVIDER_IDS']}",
        )
        assert result.returncode != 0
        assert "is not k3s://" in result.stderr

    def test_an_empty_node_list_is_refused(self, tmp_path):
        result = _run_guard(tmp_path, FAKE_KUBE_PROVIDER_IDS="")
        assert result.returncode != 0
        assert "lists no nodes" in result.stderr

    def test_an_empty_provider_id_is_refused(self, tmp_path):
        result = _run_guard(tmp_path, FAKE_KUBE_PROVIDER_IDS="\n")
        assert result.returncode != 0
        assert "empty providerID" in result.stderr

    def test_a_trailing_empty_provider_id_is_not_swallowed(self, tmp_path):
        """Command substitution strips trailing newlines; the last node counts."""
        result = _run_guard(tmp_path, FAKE_KUBE_PROVIDER_IDS="k3s://node-a\n")
        assert result.returncode != 0
        assert "empty providerID" in result.stderr

    def test_an_unreachable_cluster_is_refused(self, tmp_path):
        result = _run_guard(tmp_path, FAKE_KUBE_UNREACHABLE="true")
        assert result.returncode != 0
        assert "unreachable" in result.stderr

    def test_missing_kubectl_is_refused(self, tmp_path):
        empty = tmp_path / "empty-bin"
        empty.mkdir()
        bash = subprocess.run(  # nosec B607
            ["bash", "-c", "command -v bash"], capture_output=True, text=True
        ).stdout.strip()
        result = subprocess.run(  # nosec B603
            [bash, str(_GUARD)],
            capture_output=True,
            text=True,
            env={"PATH": str(empty), "HOME": str(tmp_path)},
            timeout=30,
        )
        assert result.returncode != 0
        assert "kubectl is not on PATH" in result.stderr


class TestRemoteK3s:
    _REMOTE = "https://10.0.12.7:6443"

    def test_a_remote_server_is_refused(self, tmp_path):
        result = _run_guard(tmp_path, FAKE_KUBE_SERVER=self._REMOTE)
        assert result.returncode != 0
        assert "is not loopback" in result.stderr
        assert "FANGORN_ALLOW_REMOTE_K3S=true" in result.stderr

    def test_a_remote_k3s_passes_with_the_opt_in(self, tmp_path):
        result = _run_guard(
            tmp_path, FAKE_KUBE_SERVER=self._REMOTE, FANGORN_ALLOW_REMOTE_K3S="true"
        )
        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("value", ["1", "yes", "TRUE", ""])
    def test_only_the_literal_true_opts_in(self, tmp_path, value):
        result = _run_guard(
            tmp_path, FAKE_KUBE_SERVER=self._REMOTE, FANGORN_ALLOW_REMOTE_K3S=value
        )
        assert result.returncode != 0

    def test_the_opt_in_still_refuses_eks(self, tmp_path):
        result = _run_guard(tmp_path, FANGORN_ALLOW_REMOTE_K3S="true", **_EKS)
        assert result.returncode != 0
        assert "EKS build" in result.stderr
        assert "is not k3s://" in result.stderr

    def test_a_loopback_lookalike_host_is_refused(self, tmp_path):
        result = _run_guard(
            tmp_path, FAKE_KUBE_SERVER="https://127.0.0.1.attacker.example:6443"
        )
        assert result.returncode != 0
        assert "is not loopback" in result.stderr


class TestGuardSource:
    def test_no_context_name_literal(self):
        """The decision is the cluster's; a context name must never decide it."""
        code = "\n".join(
            line
            for line in _GUARD.read_text().splitlines()
            if not line.lstrip().startswith("#")
        )
        for literal in ("k3s-local", "default", "docker-desktop", "rancher-desktop"):
            assert literal not in code, f"context-name literal {literal!r} in guard"
        assert "current-context" in code  # read for the report only
        assert not re.search(r'current-context[^\n]*\)"\s*(==|!=|=~)', code)

    def test_fails_closed_shell_options(self):
        assert "set -euo pipefail" in _GUARD.read_text()


class TestMakefileGuards:
    def test_k8s_check_runs_the_guard(self):
        _, recipe = _rules()["k8s-check"]
        assert any("scripts/require-local-k3s.sh" in line for line in recipe)

    def test_k8s_check_runs_no_kubectl_of_its_own(self):
        """The guard reads everything; the recipe adds no extra round trip."""
        _, recipe = _rules()["k8s-check"]
        assert not any(re.search(r"\bkubectl\b", line) for line in recipe)

    @pytest.mark.parametrize("target", sorted(_GUARDED))
    def test_local_target_depends_on_k8s_check(self, target):
        prereqs, _ = _rules()[target]
        assert "k8s-check" in prereqs, f"{target} does not depend on k8s-check"

    def test_clean_all_checks_before_it_stops_or_cleans(self):
        prereqs, _ = _rules()["clean-all"]
        assert prereqs[0] == "k8s-check", prereqs
        assert prereqs.index("k8s-check") < prereqs.index("stop-port-forward")
        assert prereqs.index("k8s-check") < prereqs.index("clean")

    def test_dev_checks_before_any_cluster_prerequisite(self):
        prereqs, _ = _rules()["dev"]
        before = prereqs[: prereqs.index("k8s-check")]
        assert before == [".env-check"], before

    @pytest.mark.parametrize("target", sorted(_AWS_TARGETS))
    def test_aws_and_cluster_agnostic_targets_are_not_guarded(self, target):
        prereqs, _ = _rules()[target]
        assert "k8s-check" not in prereqs

    def test_every_cluster_touching_target_is_classified(self):
        """A new kubectl/helm/script target must be guarded or explicitly exempt."""
        rules = _rules()
        touching = {
            name
            for name, (_, recipe) in rules.items()
            if any(_CLUSTER_CALL.search(line) for line in recipe)
        } - {"k8s-check"}
        unclassified = touching - _GUARDED - set(_UNGUARDED)
        assert not unclassified, (
            f"{sorted(unclassified)} touch a cluster; add k8s-check (local-only "
            f"targets) or list them in _UNGUARDED with the reason"
        )
        stale = (_GUARDED | set(_UNGUARDED)) - set(rules)
        assert not stale, f"{sorted(stale)} are no longer Makefile targets"


@pytest.fixture
def make_sandbox(tmp_path):
    """A directory make can run the real Makefile from, against stub tools.

    The Makefile and the packages tree are symlinked from the repo; the .env is
    a throwaway one with a non-placeholder bucket so `.env-check` passes and the
    first gate `make dev` meets is k8s-check.
    """
    root = tmp_path / "repo"
    root.mkdir()
    (root / "Makefile").symlink_to(_MAKEFILE)
    (root / "packages").symlink_to(_REPO / "packages")
    (root / ".env").write_text("S3_BUCKET=fangorn-test-bucket\n")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "calls.log"
    _recorders(bindir, log)
    yield root, bindir, log


class TestMakeRefusesEks:
    @pytest.mark.parametrize("target", ["clean", "clean-all", "dev", "redeploy"])
    def test_target_stops_before_touching_the_cluster(self, make_sandbox, target):
        root, bindir, log = make_sandbox
        result = subprocess.run(  # nosec B607
            ["make", "--no-print-directory", target],
            capture_output=True,
            text=True,
            cwd=str(root),
            env={
                "PATH": f"{bindir}:{_SYSTEM_PATH}",
                "HOME": str(root),
                "FAKE_KUBE_LOG": str(log),
                **_EKS,
            },
            timeout=60,
        )
        assert result.returncode != 0
        assert "refusing to run a local-only operation" in result.stderr
        calls = log.read_text().splitlines() if log.exists() else []
        assert not [c for c in calls if c.startswith(("helm ", "pkill "))], calls
        mutating = [c for c in calls if _MUTATING.match(c)]
        assert not mutating, mutating
        assert "Port forwarding stopped" not in result.stdout

    def test_a_dry_run_prints_the_guard_without_reaching_a_cluster(self, make_sandbox):
        root, bindir, log = make_sandbox
        result = subprocess.run(  # nosec B607
            ["make", "--no-print-directory", "-n", "k8s-check"],
            capture_output=True,
            text=True,
            cwd=str(root),
            env={
                "PATH": f"{bindir}:{_SYSTEM_PATH}",
                "HOME": str(root),
                "FAKE_KUBE_LOG": str(log),
                **_EKS,
            },
            timeout=60,
        )
        assert result.returncode == 0, result.stderr
        assert "scripts/require-local-k3s.sh" in result.stdout
        assert not log.exists() or not log.read_text(), log.read_text()


def _source_deploy_common(
    tmp_path: Path, mode: str, **env_overrides: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log = tmp_path / "kubectl.log"
    install_fake_kubectl(bindir)
    aws = bindir / "aws"
    aws.write_text("#!/usr/bin/env bash\nexit 1\n")
    aws.chmod(0o755)
    env = {
        "PATH": f"{bindir}:{_SYSTEM_PATH}",
        "HOME": str(tmp_path),
        "MODE": mode,
        "FANGORN_SKIP_CONFIG": "true",
        "FAKE_KUBE_LOG": str(log),
    }
    if mode == "aws":
        env.update({
            "TARGET": "review",
            "AWS_ACCOUNT": "123456789012",
            "AWS_DEFAULT_REGION": "us-west-2",
        })
    env.update(env_overrides)
    result = subprocess.run(  # nosec B607
        ["bash", "-c", f'source "{_DEPLOY_COMMON}"\necho "SOURCED TARGET=$TARGET"'],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(_INFRA),
        timeout=60,
    )
    calls = log.read_text().splitlines() if log.exists() else []
    return result, calls


class TestDeployCommonGuard:
    def test_local_mode_runs_the_guard_and_proceeds_on_k3s(self, tmp_path):
        result, calls = _source_deploy_common(tmp_path, "local")
        assert result.returncode == 0, result.stderr
        assert "SOURCED TARGET=local" in result.stdout
        assert any(c.startswith("version -o json") for c in calls), calls

    def test_local_mode_stops_on_eks_before_any_setup(self, tmp_path):
        result, _ = _source_deploy_common(tmp_path, "local", **_EKS)
        assert result.returncode != 0
        assert "refusing to run a local-only operation" in result.stderr
        assert "SOURCED" not in result.stdout

    def test_aws_mode_never_runs_the_guard(self, tmp_path):
        result, calls = _source_deploy_common(tmp_path, "aws", **_EKS)
        assert result.returncode == 0, result.stderr
        assert "SOURCED TARGET=review" in result.stdout
        assert not any(c.startswith(("version", "get nodes")) for c in calls), calls
        assert "require-local-k3s" not in result.stderr


class TestStandaloneScriptsGuardTheirLocalPath:
    """Scripts that don't source _deploy-common.sh guard their local branch."""

    @pytest.mark.parametrize(
        "script",
        ["register-servers.sh", "register-datasets.sh", "configure-llm-policy.sh"],
    )
    def test_localhost_fallback_runs_the_guard(self, script):
        text = (_SCRIPTS / script).read_text()
        fallback = text.index('gateway_url="http://localhost:3000"')
        branch = text[fallback : text.index("\n    fi\n", fallback)]
        assert "require-local-k3s.sh" in branch, f"{script}: localhost path unguarded"
        assert text.count("require-local-k3s.sh") == 1

    def test_port_forward_start_refuses_eks(self, tmp_path):
        bindir = tmp_path / "bin"
        bindir.mkdir()
        log = tmp_path / "kubectl.log"
        _recorders(bindir, log)
        result = subprocess.run(  # nosec B607
            ["bash", str(_SCRIPTS / "port-forward.sh"), "start"],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bindir}:{_SYSTEM_PATH}",
                "HOME": str(tmp_path),
                "FAKE_KUBE_LOG": str(log),
                **_EKS,
            },
            timeout=30,
        )
        assert result.returncode != 0
        assert "refusing to run a local-only operation" in result.stderr
        calls = log.read_text().splitlines() if log.exists() else []
        assert not [c for c in calls if c.startswith(("port-forward", "pkill"))], calls

    def test_port_forward_stop_needs_no_cluster(self):
        text = (_SCRIPTS / "port-forward.sh").read_text()
        stop = text[text.index("stop_forwards() {") :]
        stop = stop[: stop.index("\n}\n")]
        assert "require-local-k3s.sh" not in stop
