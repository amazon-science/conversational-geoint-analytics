"""teardown-local.sh — what `make clean-all` removes after `make clean`.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_teardown_local.py

`make clean` uninstalls the Helm releases but keeps the CNPG Clusters and the
ValkeyCluster (helm.sh/resource-policy: keep). `make clean-all` then runs
teardown-local.sh, which removes those, every operator `make dev` installed
and its CRDs, the PVCs and the namespaces — each operator's CRs while it still
runs, so their finalizers clear, then the operator, then its CRDs.

The Keycloak Operator is no Helm release, and its teardown is one function,
keycloak_operator_teardown (_keycloak-operator-lib.sh), shared with
helm-destroy.sh: by label and CRD name, with nothing downloaded or rendered.

Offline: kubectl and helm are stubs logging every call to one file in order.
The kubectl stub passes the local-k3s guard (``_fake_kubectl``), reports every
CRD in ``_CRDS`` as installed and lists the Fluent Bit ClusterRole the operator
leaves behind; ``curl`` is a stub that fails, so any download would show.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._fake_kubectl import (
    EKS_GIT_VERSION,
    install_fake_kubectl,
)

_REPO = Path(__file__).resolve().parents[4]
_SCRIPTS = _REPO / "packages" / "infrastructure" / "scripts"
_TEARDOWN = _SCRIPTS / "teardown-local.sh"
_LIB = _SCRIPTS / "_keycloak-operator-lib.sh"
_DESTROY = _SCRIPTS / "helm-destroy.sh"
_KEYCLOAK = _SCRIPTS / "keycloak-operator.sh"

_KEYCLOAK_CRDS = (
    "keycloaks.k8s.keycloak.org",
    "keycloakrealmimports.k8s.keycloak.org",
    "keycloakoidcclients.k8s.keycloak.org",
    "keycloaksamlclients.k8s.keycloak.org",
)
_CRDS = (
    "clusters.postgresql.cnpg.io",
    "poolers.postgresql.cnpg.io",
    "valkeyclusters.valkey.io",
    "opentelemetrycollectors.opentelemetry.io",
    "grafanas.grafana.integreatly.org",
    "fluentbits.fluentbit.fluent.io",
    "clusterfluentdconfigs.fluentd.fluent.io",
    # Look-alikes no sweep may touch.
    "fluentbits.fluentbit.fluent.io.example",
    "certificates.cert-manager.io",
    *_KEYCLOAK_CRDS,
)

_KUBECTL_FALLTHROUGH = r"""
printf 'kubectl %s\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "get" && "$2" == "crd" ]]; then
    if [[ "$3" == "-o" ]]; then
        for crd in $FAKE_CRDS; do
            echo "customresourcedefinition.apiextensions.k8s.io/$crd"
        done
        exit 0
    fi
    [[ " $FAKE_CRDS " == *" $3 "* ]] && exit 0
    exit 1
fi
if [[ "$1" == "get" && "$2" == "clusterrolebinding,clusterrole" ]]; then
    echo "clusterrolebinding.rbac.authorization.k8s.io/fluent-operator-fluent-bit"
    echo "clusterrole.rbac.authorization.k8s.io/fluent-operator-fluent-bit"
    echo "clusterrole.rbac.authorization.k8s.io/cert-manager-controller"
    exit 0
fi
if [[ "$1" == "delete" && -n "${FAIL_DELETE:-}" && "$*" == *"$FAIL_DELETE"* ]]; then
    exit 1
fi
exit 0
"""

_LOGGING_STUB = """#!/usr/bin/env bash
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$CALL_LOG"
exit {code}
"""


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir, fallthrough=_KUBECTL_FALLTHROUGH)
    for name, code in (("helm", 0), ("curl", 1)):
        stub = bindir / name
        stub.write_text(_LOGGING_STUB.format(code=code))
        stub.chmod(0o755)
    log = tmp_path / "calls.log"
    log.touch()
    return {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "CALL_LOG": str(log),
        "FAKE_CRDS": " ".join(_CRDS),
    }


def _run(env: dict[str, str], **extra: str) -> list[str]:
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_TEARDOWN)],
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return Path(env["CALL_LOG"]).read_text().splitlines()


def _make_n(target: str) -> list[str]:
    result = subprocess.run(  # nosec B603 B607
        ["make", "--no-print-directory", "-n", target],
        capture_output=True,
        text=True,
        cwd=str(_REPO),
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


@pytest.fixture(scope="module")
def recipe() -> list[str]:
    return _make_n("clean-all")


@pytest.fixture
def calls(env: dict[str, str]) -> list[str]:
    return _run(env)


def _first(calls: list[str], pattern: str) -> int:
    for i, call in enumerate(calls):
        if re.search(pattern, call):
            return i
    raise AssertionError(f"no call matches {pattern!r}")


def _deleted_crds(calls: list[str]) -> set[str]:
    deleted = set()
    for call in calls:
        if call.startswith("kubectl delete"):
            deleted |= set(re.findall(r"customresourcedefinition\S*/(\S+)", call))
            deleted |= set(re.findall(r"^kubectl delete crd (\S+)", call))
    return deleted


class TestCnpg:
    def test_clusters_then_operator_then_crds(self, calls):
        clusters = _first(
            calls, r"^kubectl delete clusters\.postgresql\.cnpg\.io --all -A --wait"
        )
        operator = _first(calls, r"^helm uninstall cloudnative-pg -n fangorn-infra")
        crds = _first(calls, r"^kubectl delete .*/clusters\.postgresql\.cnpg\.io")
        assert clusters < operator < crds

    def test_clusters_go_before_any_operator(self, calls):
        """Both fangorn-pg and fangorn-auth-pg, while CNPG clears finalizers."""
        clusters = _first(calls, r"^kubectl delete clusters\.postgresql\.cnpg\.io")
        uninstalls = [i for i, c in enumerate(calls) if c.startswith("helm uninstall")]
        keycloak = _first(calls, r"-l app\.kubernetes\.io/name=keycloak-operator")
        assert uninstalls and clusters < min(uninstalls)
        assert clusters < keycloak

    def test_the_auth_pvcs_go_after_the_clusters(self, calls):
        clusters = _first(calls, r"^kubectl delete clusters\.postgresql\.cnpg\.io")
        pvcs = _first(calls, r"^kubectl delete pvc -n fangorn-auth --all")
        assert clusters < pvcs

    def test_no_clusters_are_deleted_without_the_crd(self, env):
        calls = _run(env, FAKE_CRDS="")
        assert not [c for c in calls if "delete clusters.postgresql" in c]


class TestValkey:
    def test_clusters_then_pvcs_then_operator_then_crds(self, calls):
        clusters = _first(
            calls, r"^kubectl delete valkeyclusters\.valkey\.io --all -A --wait"
        )
        pvcs = _first(calls, r"^kubectl delete pvc -A -l valkey\.io/cluster ")
        operator = _first(calls, r"^helm uninstall valkey-operator -n fangorn-infra")
        crds = _first(calls, r"^kubectl delete .*/valkeyclusters\.valkey\.io")
        assert clusters < pvcs < operator < crds


class TestKeycloakOperator:
    def test_crs_then_operator_by_label_then_crds(self, calls):
        imports = _first(
            calls, r"^kubectl delete keycloakrealmimports\.k8s\.keycloak\.org --all -A"
        )
        keycloaks = _first(
            calls, r"^kubectl delete keycloaks\.k8s\.keycloak\.org --all -A"
        )
        operator = _first(
            calls, r"^kubectl delete \S+ -l app\.kubernetes\.io/name=keycloak-operator"
        )
        crds = [
            _first(calls, rf"^kubectl delete crd {re.escape(c)} ")
            for c in _KEYCLOAK_CRDS
        ]
        assert imports < keycloaks < operator < min(crds)

    def test_the_label_delete_covers_the_cluster_rbac(self, calls):
        call = calls[_first(calls, r"-l app\.kubernetes\.io/name=keycloak-operator")]
        kinds = set(call.split()[2].split(","))
        assert {"deployment", "clusterrole", "clusterrolebinding"} <= kinds
        assert " -A " in call

    def test_it_downloads_and_renders_nothing(self, calls):
        assert not [c for c in calls if c.startswith("curl")]
        assert not [c for c in calls if " -f " in c or "kustomize" in c]

    def test_it_goes_before_the_cnpg_operator(self, calls):
        """Keycloak's database is a CNPG Cluster."""
        keycloak = _first(calls, r"-l app\.kubernetes\.io/name=keycloak-operator")
        assert keycloak < _first(calls, r"^helm uninstall cloudnative-pg ")

    def test_a_failure_warns_and_the_teardown_goes_on(self, env):
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_TEARDOWN)],
            env={**env, "FAIL_DELETE": "keycloak-operator"},
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode == 0, result.stderr
        assert "WARNING: Keycloak Operator teardown incomplete" in result.stdout
        calls = Path(env["CALL_LOG"]).read_text().splitlines()
        # The CRDs are still attempted, and so is everything after.
        _first(calls, r"^kubectl delete crd keycloaks\.k8s\.keycloak\.org ")
        _first(calls, r"^kubectl delete namespace ")


class TestObservabilityOperators:
    @pytest.mark.parametrize(
        ("release", "crd"),
        [
            ("opentelemetry-operator", "opentelemetrycollectors.opentelemetry.io"),
            ("grafana-operator", "grafanas.grafana.integreatly.org"),
            ("fluent-operator", "fluentbits.fluentbit.fluent.io"),
            ("fluent-operator", "clusterfluentdconfigs.fluentd.fluent.io"),
        ],
    )
    def test_operator_then_crds_then_namespaces(self, calls, release, crd):
        operator = _first(calls, rf"^helm uninstall {release} -n fangorn-infra")
        crds = _first(calls, rf"^kubectl delete .*/{re.escape(crd)}( |$)")
        namespaces = _first(calls, r"^kubectl delete namespace ")
        assert operator < crds < namespaces

    def test_otel_crds_go_before_cert_manager(self, calls):
        crds = _first(calls, r"^kubectl delete .*/opentelemetrycollectors\.")
        assert crds < _first(calls, r"^helm uninstall cert-manager ")

    def test_fluent_crs_go_while_the_operator_runs(self, calls):
        crs = _first(
            calls, r"^kubectl delete fluentbits\.fluentbit\.fluent\.io --all -A"
        )
        cluster_crs = _first(
            calls,
            r"^kubectl delete clusterfluentbitconfigs\.fluentbit\.fluent\.io,"
            r"clusterinputs\.fluentbit\.fluent\.io,clusterfilters\.fluentbit\.fluent\.io,"
            r"clusterparsers\.fluentbit\.fluent\.io,clusteroutputs\.fluentbit\.fluent\.io --all",
        )
        operator = _first(calls, r"^helm uninstall fluent-operator ")
        assert crs < cluster_crs < operator

    def test_the_operators_own_fluent_bit_rbac_goes_after_it(self, calls):
        operator = _first(calls, r"^helm uninstall fluent-operator ")
        rbac = _first(
            calls, r"^kubectl delete .*clusterrole\S*/fluent-operator-fluent-bit"
        )
        assert operator < rbac
        assert not [
            c for c in calls if "delete" in c and "cert-manager-controller" in c
        ]


class TestSweeps:
    def test_only_the_operators_crds_are_deleted(self, calls):
        assert _deleted_crds(calls) == set(_CRDS) - {
            "fluentbits.fluentbit.fluent.io.example",
            "certificates.cert-manager.io",
        }

    @pytest.mark.parametrize(
        "release",
        [
            "flink-kubernetes-operator",
            "spark-operator",
            "kserve-runtime-configs",
            "kserve",
            "kserve-crd",
            "cert-manager",
        ],
    )
    def test_every_installed_operator_is_uninstalled(self, calls, release):
        _first(calls, rf"^helm uninstall {release} -n fangorn-infrastructure$")

    def test_envoy_gateway_is_uninstalled(self, calls):
        _first(calls, r"^helm uninstall envoy-gateway -n fangorn-gateway$")

    @pytest.mark.parametrize(
        "ns", ["fangorn-platform", "fangorn-auth", "fangorn-observability"]
    )
    def test_pvcs_then_namespaces(self, calls, ns):
        pvcs = _first(calls, rf"^kubectl delete pvc -n {ns} --all")
        assert pvcs < _first(calls, r"^kubectl delete namespace ")

    def test_every_namespace_is_deleted(self, calls):
        call = calls[_first(calls, r"^kubectl delete namespace ")]
        assert set(call.split()[3:]) == {
            "fangorn-platform",
            "fangorn-mlops",
            "fangorn-auth",
            "fangorn-infrastructure",
            "fangorn-observability",
            "fangorn-gateway",
        }


class TestGuard:
    def test_a_non_k3s_cluster_is_refused_before_anything(self, env):
        result = subprocess.run(  # nosec B603 B607
            ["bash", str(_TEARDOWN)],
            env={**env, "FAKE_KUBE_GIT_VERSION": EKS_GIT_VERSION},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode != 0
        assert "not a local k3s" in result.stderr
        assert Path(env["CALL_LOG"]).read_text() == ""


class TestMakeCleanAll:
    def test_it_runs_the_script_after_the_guard_and_clean(self, recipe):
        guard = _first(recipe, r"require-local-k3s\.sh")
        script = _first(recipe, r"teardown-local\.sh")
        for release in ("fangorn-observability", "fangorn-auth", "fangorn-data"):
            assert guard < _first(recipe, rf"helm uninstall {release} ") < script

    def test_the_recipe_holds_no_teardown_logic(self):
        makefile = (_REPO / "Makefile").read_text()
        body = makefile[makefile.index("\nclean-all:") + 1 :]
        body = body[: body.index("\n\n")]
        lines = [line for line in body.splitlines()[1:] if line.strip()]
        assert lines == ["\t@./packages/infrastructure/scripts/teardown-local.sh"]


class TestOneKeycloakTeardownPath:
    @pytest.mark.parametrize("script", [_TEARDOWN, _DESTROY])
    def test_both_teardowns_call_the_shared_function(self, script):
        text = script.read_text()
        assert "_keycloak-operator-lib.sh" in text
        assert re.search(r"^\s*keycloak_operator_teardown\b", text, re.M)

    @pytest.mark.parametrize("script", [_TEARDOWN, _DESTROY])
    def test_neither_keeps_its_own_label_delete(self, script):
        assert "name=keycloak-operator" not in script.read_text()

    def test_keycloak_operator_sh_has_no_uninstall(self):
        assert "uninstall" not in re.sub(r"#.*", "", _KEYCLOAK.read_text())

    def test_the_function_runs_every_step_and_reports_a_failure(self, env):
        script = f'source "{_LIB}"; keycloak_operator_teardown; echo "rc=$?"'
        result = subprocess.run(  # nosec B603 B607
            ["bash", "-c", script],
            env={**env, "FAIL_DELETE": "keycloaks.k8s.keycloak.org --all"},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert "rc=1" in result.stdout, result.stderr
        calls = Path(env["CALL_LOG"]).read_text().splitlines()
        for crd in _KEYCLOAK_CRDS:
            _first(calls, rf"^kubectl delete crd {re.escape(crd)} --ignore-not-found")
        assert not [c for c in calls if "namespace" in c]

    def test_the_function_succeeds_on_a_cluster_without_keycloak(self, env):
        script = f'source "{_LIB}"; keycloak_operator_teardown; echo "rc=$?"'
        result = subprocess.run(  # nosec B603 B607
            ["bash", "-c", script],
            env={**env, "FAKE_CRDS": ""},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert "rc=0" in result.stdout, result.stderr
        calls = Path(env["CALL_LOG"]).read_text().splitlines()
        assert not [c for c in calls if "--all -A" in c]
