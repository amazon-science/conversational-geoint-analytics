"""AWS teardown of the in-cluster Keycloak and its CloudNativePG database.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_auth_teardown.py

install-operators.sh installs CloudNativePG and the Keycloak Operator on an AWS
environment that runs the in-cluster Keycloak (auth_in_cluster_keycloak), and
helm-deploy-auth.sh deploys the fangorn-auth release into fangorn-auth. So
helm-destroy.sh must take them down — the release, the CRs while their
operators still run, the operators, then their CRDs (the CNPG chart keeps its
CRDs) and the namespace — and cleanup-orphan-crds.sh must sweep the same CRD
groups and refuse to while either operator is installed.

helm-destroy.sh is driven offline: kubectl, helm and aws are stubs that log
every call, and the kubectl stub reports one of each CR and CRD.
"""

from __future__ import annotations

import os
import re
import subprocess  # nosec B404
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1]
_DESTROY = _SCRIPTS / "helm-destroy.sh"
_ORPHANS = _SCRIPTS / "cleanup-orphan-crds.sh"

_AUTH_CRDS = (
    "clusters.postgresql.cnpg.io",
    "keycloaks.k8s.keycloak.org",
    "keycloakrealmimports.k8s.keycloak.org",
)

# Answers `get <kind> -n fangorn-auth -o name` with one item for each auth CR
# kind and for PVCs, and `get crd -o name` with the auth CRDs; everything else
# is empty.
_KUBECTL = r"""#!/usr/bin/env bash
printf 'kubectl %s\n' "$*" >> "$CALL_LOG"
if [[ "$1" == "get" && "$2" == "crd" && "$*" == *"-o name"* ]]; then
    for crd in $AUTH_CRDS; do echo "customresourcedefinition.apiextensions.k8s.io/$crd"; done
    exit 0
fi
if [[ "$1" == "get" && "$*" == *"-n fangorn-auth"* && "$*" == *"-o name"* ]]; then
    for kind in $AUTH_CRDS persistentvolumeclaims; do
        [[ "$2" == "$kind" ]] && echo "${kind%%.*}/fangorn-auth-x"
    done
    exit 0
fi
exit 0
"""

_LOGGING_STUB = """#!/usr/bin/env bash
printf '%s %s\\n' "$(basename "$0")" "$*" >> "$CALL_LOG"
exit {code}
"""


@pytest.fixture
def destroy_calls(tmp_path: Path) -> list[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (
        ("kubectl", _KUBECTL),
        ("helm", _LOGGING_STUB.format(code=0)),
        ("aws", _LOGGING_STUB.format(code=1)),
    ):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)
    log = tmp_path / "calls.log"
    log.touch()
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TARGET": "review9",
        "CALL_LOG": str(log),
        "AUTH_CRDS": " ".join(_AUTH_CRDS),
        "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
    }
    result = subprocess.run(  # nosec B603
        ["bash", str(_DESTROY)],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    # Not the exit status: with no exec-plugin kubeconfig to cache a token for,
    # the script's EXIT trap ends on a false `[[ -n "" ]]`, which bash returns.
    assert "=== Done in " in result.stdout, result.stderr
    return log.read_text().splitlines()


def _first(calls: list[str], pattern: str) -> int:
    for i, call in enumerate(calls):
        if re.search(pattern, call):
            return i
    raise AssertionError(f"no call matches {pattern!r}")


class TestHelmDestroy:
    def test_the_auth_release_is_uninstalled(self, destroy_calls):
        _first(destroy_calls, r"^helm uninstall fangorn-auth -n fangorn-auth ")

    @pytest.mark.parametrize("crd", _AUTH_CRDS)
    def test_each_auth_cr_goes_after_the_release(self, destroy_calls, crd):
        release = _first(destroy_calls, r"^helm uninstall fangorn-auth ")
        cr = _first(
            destroy_calls, rf"^kubectl delete {re.escape(crd)} --all -n fangorn-auth"
        )
        assert release < cr

    @pytest.mark.parametrize("crd", _AUTH_CRDS)
    def test_each_auth_cr_goes_before_both_operators(self, destroy_calls, crd):
        cr = _first(
            destroy_calls, rf"^kubectl delete {re.escape(crd)} --all -n fangorn-auth"
        )
        cnpg = _first(
            destroy_calls, r"^helm uninstall cloudnative-pg -n fangorn-infrastructure "
        )
        keycloak = _first(
            destroy_calls,
            r"^kubectl delete \S*clusterrole\S* -l app\.kubernetes\.io/name=keycloak-operator -A",
        )
        assert cr < cnpg
        assert cr < keycloak

    def test_the_keycloak_operator_and_its_cluster_rbac_are_removed(
        self, destroy_calls
    ):
        call = destroy_calls[
            _first(
                destroy_calls,
                r"^kubectl delete .* -l app\.kubernetes\.io/name=keycloak-operator",
            )
        ]
        kinds = call.split()[2].split(",")
        assert {"deployment", "clusterrole", "clusterrolebinding"} <= set(kinds)

    def test_the_keycloak_operator_goes_by_the_shared_teardown(self, destroy_calls):
        """keycloak_operator_teardown, the path `make clean-all` takes too: the
        operator by label, then its CRDs by name, nothing fetched."""
        operator = _first(
            destroy_calls,
            r"^kubectl delete \S+ -l app\.kubernetes\.io/name=keycloak-operator",
        )
        crds = _first(
            destroy_calls,
            r"^kubectl delete crd keycloaks\.k8s\.keycloak\.org --ignore-not-found",
        )
        assert operator < crds
        assert not [c for c in destroy_calls if c.startswith("curl")]

    @pytest.mark.parametrize("crd", _AUTH_CRDS)
    def test_the_crds_go_after_both_operators(self, destroy_calls, crd):
        cnpg = _first(destroy_calls, r"^helm uninstall cloudnative-pg ")
        keycloak = _first(
            destroy_calls, r"-l app\.kubernetes\.io/name=keycloak-operator"
        )
        deleted = _first(
            destroy_calls,
            rf"^kubectl delete --timeout=60s .*customresourcedefinition\S*/{re.escape(crd)}",
        )
        assert cnpg < deleted
        assert keycloak < deleted

    def test_the_auth_namespace_is_swept_and_deleted(self, destroy_calls):
        pvcs = _first(
            destroy_calls,
            r"^kubectl delete persistentvolumeclaims --all -n fangorn-auth",
        )
        secrets = _first(
            destroy_calls, r"^kubectl delete secrets --all -n fangorn-auth"
        )
        namespace = _first(destroy_calls, r"^kubectl delete namespace fangorn-auth ")
        assert pvcs < namespace
        assert secrets < namespace


class TestCleanupOrphanCrds:
    @pytest.mark.parametrize("script", [_DESTROY, _ORPHANS])
    @pytest.mark.parametrize("group", ["postgresql.cnpg.io", "k8s.keycloak.org"])
    def test_the_crd_groups_are_swept(self, script, group):
        text = script.read_text()
        groups = text[text.index("CRD_GROUPS=(") :]
        groups = groups[: groups.index(")")]
        assert f"    {group}\n" in groups

    def test_it_refuses_while_cloudnative_pg_is_installed(self):
        live = re.search(r"grep -E '\^\(([^)]*)\)'", _ORPHANS.read_text())
        assert live, "no live-release guard in cleanup-orphan-crds.sh"
        assert "cloudnative-pg" in live.group(1).split("|")

    def test_it_refuses_while_the_keycloak_operator_runs(self):
        text = _ORPHANS.read_text()
        guard = text.index("-l app.kubernetes.io/name=keycloak-operator")
        assert guard < text.index('for grp in "${CRD_GROUPS[@]}"')
        assert "exit 1" in text[guard : text.index('for grp in "${CRD_GROUPS[@]}"')]

    @pytest.mark.parametrize("script", [_DESTROY, _ORPHANS])
    def test_the_namespace_list_covers_fangorn_auth(self, script):
        line = re.search(r"^NAMESPACES=\(([^)]*)\)", script.read_text(), re.M)
        assert line
        assert "fangorn-auth" in line.group(1).split()
