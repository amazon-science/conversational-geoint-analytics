"""install_operator's skip gate — the decision about whether a run reaches the cluster.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/

Operators are installed idempotently: the gate skips a release that is already
what this run would produce. Its *key* is therefore the whole contract — anything
outside it is a change that is accepted, logged as applied, and silently never
deployed until some unrelated version bump reinstalls the release.

That has misfired twice. An external-dns image bump keyed only on chart version
sat unapplied for a month and then landed together with the next one, crossing a
breaking change nobody reviewed; and a flag added without touching either version
could not reach a cluster already at that chart and image.

So the gate compares every value the run would `--set` against the deployed
release, and these drive that comparison directly: `helm` and `kubectl` are
stubbed on PATH, and the functions are pulled out of the shipped script (which
runs its installs at import and cannot be sourced).
"""

from __future__ import annotations

import json
import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "install-operators.sh"


_INFRA = _SCRIPT.parents[1]
_OWN_PREFIX = "registry.example.com/fangorn-acme"


def _scheme(mode: str, own_registry: bool = False) -> str:
    """The shipped chart and image scheme, set up as install-operators.sh does:
    the manifests, chart_name / chart_url / pull_chart, and the IMAGE_PREFIX,
    CHART_SOURCE and PULL_SECRET of EKS (its ECR, ecr.example/fangorn-x), of a
    cluster with no registry (public charts and images), or, with
    `own_registry`, of a cluster of your own (`install.sh --registry`'s layout
    and a pull secret)."""
    if mode == "aws":
        prefix, source, secret = (
            "ecr.example/fangorn-x",
            "oci://ecr.example/fangorn-x-helm",
            "",
        )
    elif own_registry:
        prefix, source, secret = (
            _OWN_PREFIX,
            f"oci://{_OWN_PREFIX}-helm",
            "fangorn-pull",
        )
    else:
        prefix, source, secret = "", "", ""
    return (
        f'source "{_INFRA / "operator-versions.env"}"\n'
        f'source "{_INFRA / "scripts" / "_manifest-lib.sh"}"\n'
        f"MODE={mode}\nTARGET=x\nECR_REGISTRY=ecr.example\n"
        f'IMAGE_PREFIX="{prefix}"\nCHART_SOURCE="{source}"\nPULL_SECRET="{secret}"\n'
        + "".join(
            extract_function(_SCRIPT, name) + "\n"
            for name in ("chart_name", "chart_url", "pull_chart")
        )
    )


def _auth_gate() -> str:
    """The shipped IN_CLUSTER_AUTH decision (CloudNativePG, Keycloak Operator)."""
    script = _SCRIPT.read_text()
    start = script.index(
        "# CloudNativePG and the Keycloak Operator: always on MODE=local"
    )
    end = script.index("\nfi\n", start) + len("\nfi\n")
    return script[start:end]


def _pull_stub(tmp_path: Path, chart: str) -> str:
    """`helm pull` answered in-process: recorded, and untarring a chart with a
    crds/ dir into -d; every other helm call goes to the PATH stub."""
    return (
        "helm() {\n"
        + '  if [[ "$1" == pull ]]; then\n'
        + f'    printf "pull %s\\n" "$*" >> "{tmp_path}/actions.txt"\n'
        + '    local dir="" prev=""\n'
        + '    for a in "$@"; do [[ "$prev" == -d ]] && dir="$a"; prev="$a"; done\n'
        + f'    mkdir -p "$dir/{chart}/crds"\n'
        + '  else command helm "$@"; fi\n'
        + "}\n"
    )


# The release-tracking globals install_operator reads, as the script defines them.
_PRELUDE = """
set -euo pipefail
OPERATOR_APPLIED=":"
operator_applied() { [[ "$OPERATOR_APPLIED" == *":$1:"* ]]; }
_record_applied()  { OPERATOR_APPLIED="${OPERATOR_APPLIED}$1:"; }
"""

# Two CRDs as cert-manager's chart renders them, with their names quoted.
_QUOTED_CRD_MANIFEST = """---
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: "challenges.acme.cert-manager.io"
  annotations:
    helm.sh/resource-policy: keep
---
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: "orders.acme.cert-manager.io"
"""


def _stub_bin(
    tmp_path: Path,
    deployed: object,
    chart: str | None,
    manifest: str = "",
    crds: tuple[str, ...] | None = None,
) -> Path:
    """helm/kubectl stubs: a release at `chart` whose user values are `deployed`.

    `chart is None` stands for a release that is not installed. The helm stub
    records an `upgrade` or `uninstall` as a line in actions.txt, which is how the
    tests below tell "skipped" from "applied" — the gate's only observable effect.
    `manifest` is the release's manifest, and `crds` the CRDs on the cluster,
    each found only by its exact name; `None` finds every one.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    listed = (
        [] if chart is None else [{"name": "rel", "status": "deployed", "chart": chart}]
    )
    (tmp_path / "list.json").write_text(json.dumps(listed))
    (tmp_path / "values.json").write_text(json.dumps(deployed))
    (bindir / "helm").write_text(
        "#!/usr/bin/env bash\n"
        'case "$1" in\n'
        f'  list) cat "{tmp_path}/list.json" ;;\n'
        "  get)\n"
        f'    [[ "$2" == values ]] && cat "{tmp_path}/values.json"\n'
        f'    [[ "$2" == manifest ]] && cat "{tmp_path}/manifest.yaml"\n'
        "    ;;\n"
        f'  upgrade|uninstall) printf "%s %s\\n" "$1" "$*" >> "{tmp_path}/actions.txt" ;;\n'
        "esac\n"
        "exit 0\n"
    )
    (tmp_path / "manifest.yaml").write_text(manifest)
    kubectl = "#!/usr/bin/env bash\nexit 0\n"
    if crds is not None:
        (tmp_path / "crds.txt").write_text("".join(f"{c}\n" for c in crds))
        kubectl = (
            "#!/usr/bin/env bash\n"
            'if [[ "$1 $2" == "get crd" ]]; then\n'
            f'  grep -qxF -- "$3" "{tmp_path}/crds.txt"\n'
            "  exit\n"
            "fi\n"
            "exit 0\n"
        )
    (bindir / "kubectl").write_text(kubectl)
    for name in ("helm", "kubectl"):
        (bindir / name).chmod(0o755)
    return bindir


def _bash(
    tmp_path: Path,
    body: str,
    deployed: object,
    chart: str | None,
    **cluster: object,
):
    bindir = _stub_bin(tmp_path, deployed, chart, **cluster)
    script = (
        _PRELUDE
        + "".join(
            extract_function(_SCRIPT, name) + "\n"
            for name in (
                "changed_set_value",
                "release_crds",
                "wait_crds_settled",
                "uninstall_release",
            )
        )
        + extract_function(_SCRIPT, "install_operator")
        + "\n"
        + body
    )
    return subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(Path.home()),
        },
        timeout=60,
    )


def _changed(tmp_path: Path, deployed: object, *set_args: str):
    """What changed_set_value reports for these `--set` args against `deployed`."""
    quoted = " ".join(f"'{arg}'" for arg in set_args)
    result = _bash(
        tmp_path,
        f"changed_set_value rel ns {quoted}\n",
        deployed,
        chart="x-1.0.0",
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _actions(tmp_path: Path) -> str:
    path = tmp_path / "actions.txt"
    return path.read_text() if path.exists() else ""


class TestValueComparison:
    """What counts as "already deployed", across the key shapes this repo uses."""

    def test_a_matching_value_is_not_a_change(self, tmp_path):
        assert (
            _changed(tmp_path, {"image": {"tag": "v1"}}, "--set", "image.tag=v1") == ""
        )

    def test_a_differing_value_names_its_key(self, tmp_path):
        assert (
            _changed(tmp_path, {"image": {"tag": "v1"}}, "--set", "image.tag=v2")
            == "image.tag"
        )

    def test_a_key_the_release_does_not_carry_is_a_change(self, tmp_path):
        """The external-dns case: a flag added at an unchanged chart and image.

        Nothing in the version pins moves, so a gate keyed on versions skips — and
        the flag never reaches the cluster.
        """
        assert (
            _changed(
                tmp_path,
                {"image": {"tag": "v0.23.0"}},
                "--set",
                "extraArgs[0]=--annotation-prefix=external-dns.alpha.kubernetes.io/",
            )
            == "extraArgs[0]"
        )

    def test_a_template_value_already_set_is_not_a_change(self, tmp_path):
        """external-dns's txtPrefix carries `%{...}` and a trailing dot.

        Neither may read as list syntax or a key separator, or every deploy would
        upgrade a release whose value is already in place.
        """
        assert (
            _changed(
                tmp_path,
                {"txtPrefix": "extdns-%{record_type}."},
                "--set",
                "txtPrefix=extdns-%{record_type}.",
            )
            == ""
        )

    def test_a_template_value_the_release_lacks_is_a_change(self, tmp_path):
        assert (
            _changed(
                tmp_path,
                {"txtOwnerId": "fangorn-integ"},
                "--set",
                "txtPrefix=extdns-%{record_type}.",
            )
            == "txtPrefix"
        )

    def test_an_indexed_key_already_set_is_not_a_change(self, tmp_path):
        assert (
            _changed(
                tmp_path,
                {"extraArgs": ["--annotation-prefix=p/"]},
                "--set",
                "extraArgs[0]=--annotation-prefix=p/",
            )
            == ""
        )

    def test_a_deeply_nested_image_key_is_compared(self, tmp_path):
        """Envoy Gateway pins images under global.images, not `image.tag`.

        A gate that only recognised the bare `image.tag=` form left Envoy — the
        other component in the outage path — with the deferred-bump behaviour.
        """
        deployed = {"global": {"images": {"envoyGateway": {"image": "r/gateway:v1"}}}}
        assert (
            _changed(
                tmp_path,
                deployed,
                "--set",
                "global.images.envoyGateway.image=r/gateway:v2",
            )
            == "global.images.envoyGateway.image"
        )

    def test_a_kserve_style_tag_key_is_compared(self, tmp_path):
        deployed = {"kserve": {"controller": {"tag": "v0.18.1"}}}
        assert (
            _changed(tmp_path, deployed, "--set", "kserve.controller.tag=v0.18.1") == ""
        )
        assert (
            _changed(tmp_path, deployed, "--set", "kserve.controller.tag=v0.19.0")
            == "kserve.controller.tag"
        )

    def test_list_syntax_matches_a_deployed_list(self, tmp_path):
        """`--set x={a,b}` is helm's list form; the release stores a YAML list."""
        deployed = {"args": ["--kubelet-insecure-tls"]}
        assert (
            _changed(tmp_path, deployed, "--set", "args={--kubelet-insecure-tls}") == ""
        )
        assert _changed(tmp_path, deployed, "--set", "args={--other}") == "args"

    def test_an_escaped_dot_in_a_key_is_one_segment(self, tmp_path):
        """Annotation keys contain dots that are NOT path separators.

        Splitting on them would look up a path that cannot exist, and every run
        would reapply the release for a value that never changed.
        """
        deployed = {
            "certgen": {
                "job": {"annotations": {"helm.sh/hook-delete-policy": "a,b"}},
            }
        }
        assert (
            _changed(
                tmp_path,
                deployed,
                "--set-string",
                "certgen.job.annotations.helm\\.sh/hook-delete-policy=a\\,b",
            )
            == ""
        )

    def test_a_value_this_run_no_longer_sets_is_a_change(self, tmp_path):
        """`helm upgrade` replaces user values rather than merging them.

        Deleting a `--set` from the script therefore changes the cluster, so the
        gate has to look in both directions — otherwise the removal is accepted,
        logged as deployed, and silently never applied.
        """
        deployed = {"image": {"tag": "v1"}, "webhook": {"create": False}}
        assert (
            _changed(tmp_path, deployed, "--set", "image.tag=v1")
            == "webhook.create (deployed, no longer set)"
        )

    def test_a_list_under_a_key_this_run_sets_is_not_an_orphan(self, tmp_path):
        """`--set args={a}` names the list; its members are the same declaration.

        Comparing leaf paths naively would read `args[0]` as a value nobody sets
        and reapply metrics-server on every run.
        """
        deployed = {"args": ["--kubelet-insecure-tls", "--second"]}
        assert (
            _changed(
                tmp_path, deployed, "--set", "args={--kubelet-insecure-tls,--second}"
            )
            == ""
        )

    def test_an_explicit_null_matches_an_absent_value(self, tmp_path):
        """`--set x=null` clears a chart default and reads back as absent.

        Treating that as a change would reapply envoy-gateway on every single run.
        """
        assert (
            _changed(tmp_path, {}, "--set", "podDisruptionBudget.minAvailable=null")
            == ""
        )

    def test_a_release_with_no_user_values_compares_cleanly(self, tmp_path):
        """`helm get values` answers `null` for a release installed with none."""
        assert _changed(tmp_path, None) == ""

    def test_an_unresolvable_path_counts_as_changed(self, tmp_path):
        """The bias is to apply: an unapplied change costs more than a revision.

        Here the deployed value is a map where the run sets a scalar, so there is
        nothing to compare — which must not read as "already deployed".
        """
        deployed = {"image": {"tag": {"unexpected": "map"}}}
        assert _changed(tmp_path, deployed, "--set", "image.tag=v1") == "image.tag"

    def test_numbers_and_booleans_compare_by_their_rendered_form(self, tmp_path):
        """helm types `--set` values; the release stores 2 and false, not "2".

        Comparing types rather than rendered values would report every numeric and
        boolean flag as changed, and nothing would ever skip.
        """
        deployed = {
            "deployment": {"replicas": 2},
            "webhook": {"create": False},
            "installCRDs": True,
        }
        args = (
            "--set",
            "deployment.replicas=2",
            "--set",
            "webhook.create=false",
            "--set",
            "installCRDs=true",
        )
        assert _changed(tmp_path, deployed, *args) == ""

    def test_flags_that_are_not_values_are_ignored(self, tmp_path):
        assert (
            _changed(
                tmp_path,
                {"image": {"tag": "v1"}},
                "--wait",
                "--timeout",
                "15m",
                "--set",
                "image.tag=v1",
            )
            == ""
        )


class TestTheGateDecides:
    """The observable effect: whether `helm upgrade` runs."""

    _ARGS = '--set "image.tag=v1" --wait'

    def test_a_release_that_matches_is_skipped(self, tmp_path):
        result = _bash(
            tmp_path,
            f"install_operator rel ns chart 1.0.0 {self._ARGS}\n",
            {"image": {"tag": "v1"}},
            chart="chart-1.0.0",
        )
        assert result.returncode == 0, result.stderr
        assert "already at 1.0.0 — skipping" in result.stdout
        assert "upgrade" not in _actions(tmp_path), _actions(tmp_path)

    def test_a_healthy_release_whose_chart_quotes_its_crd_names_is_skipped(
        self, tmp_path
    ):
        """cert-manager's chart writes `name: "challenges.acme.cert-manager.io"`.

        Read with its quotes, no CRD of the release was ever found, so every run
        uninstalled and reinstalled a healthy cert-manager.
        """
        result = _bash(
            tmp_path,
            f"install_operator rel ns chart 1.0.0 {self._ARGS}\n",
            {"image": {"tag": "v1"}},
            chart="chart-1.0.0",
            manifest=_QUOTED_CRD_MANIFEST,
            crds=("challenges.acme.cert-manager.io", "orders.acme.cert-manager.io"),
        )
        assert result.returncode == 0, result.stderr
        assert "already at 1.0.0 — skipping" in result.stdout
        assert _actions(tmp_path) == ""

    def test_a_release_missing_one_of_its_crds_is_reinstalled(self, tmp_path):
        result = _bash(
            tmp_path,
            f"install_operator rel ns chart 1.0.0 {self._ARGS}\n",
            {"image": {"tag": "v1"}},
            chart="chart-1.0.0",
            manifest=_QUOTED_CRD_MANIFEST,
            crds=("challenges.acme.cert-manager.io",),
        )
        assert result.returncode == 0, result.stderr
        assert "CRD orders.acme.cert-manager.io missing" in result.stdout
        assert "upgrade" in _actions(tmp_path)

    def test_a_changed_value_is_applied_and_named(self, tmp_path):
        result = _bash(
            tmp_path,
            f"install_operator rel ns chart 1.0.0 {self._ARGS}\n",
            {"image": {"tag": "v0"}},
            chart="chart-1.0.0",
        )
        assert result.returncode == 0, result.stderr
        assert "image.tag differs from the deployed value" in result.stdout
        assert "upgrade" in _actions(tmp_path)
        # A value change is an upgrade, never an uninstall: wiping a healthy
        # release to change one flag takes the subsystem down to do it.
        assert "uninstall" not in _actions(tmp_path), _actions(tmp_path)

    def test_a_chart_version_change_upgrades_in_place(self, tmp_path):
        """Uninstalling first deleted the chart's CRDs, and every CR with them.

        External Secrets templates its CRDs, so a version bump that uninstalled
        the release left the CRD terminating while the reinstall ran, and the
        CRD then vanished under the new release.
        """
        result = _bash(
            tmp_path,
            f"install_operator rel ns chart 2.0.0 {self._ARGS}\n",
            {"image": {"tag": "v1"}},
            chart="chart-1.0.0",
        )
        assert result.returncode == 0, result.stderr
        assert "chart chart-1.0.0 → 2.0.0" in result.stdout
        actions = _actions(tmp_path)
        assert "upgrade" in actions, actions
        assert "uninstall" not in actions, actions

    def test_a_force_after_reinstall_of_a_crd_less_chart_completes(self, tmp_path):
        """The KServe bump: kserve-crd upgrades, then kserve reinstalls after it.

        The kserve chart carries no CRDs. Reading an empty CRD list once aborted
        the whole script under `set -euo pipefail`, silently, between the two.
        """
        result = _bash(
            tmp_path,
            "_record_applied kserve-crd\n"
            f"install_operator rel ns chart 1.0.0 --force-after kserve-crd {self._ARGS}\n"
            "echo finished\n",
            {"image": {"tag": "v1"}},
            chart="chart-1.0.0",
        )
        assert result.returncode == 0, result.stderr
        assert "finished" in result.stdout
        actions = _actions(tmp_path)
        assert "uninstall" in actions and "upgrade" in actions, actions

    def test_an_uninstalled_release_is_installed(self, tmp_path):
        result = _bash(
            tmp_path,
            f"install_operator rel ns chart 1.0.0 {self._ARGS}\n",
            {},
            chart=None,
        )
        assert result.returncode == 0, result.stderr
        assert "not installed" in result.stdout
        assert "upgrade" in _actions(tmp_path)

    def test_an_operator_with_no_helm_args_at_all(self, tmp_path):
        """`install_operator kserve-crd … "$KSERVE_CRD_VERSION"` passes zero args.

        On bash 3.2 an unguarded expansion of the resulting empty array aborts the
        CRD install under `set -u`; bash 5 does not, so CI alone cannot see it.
        test_shell_empty_array_safety.py holds the source to the guarded form.
        """
        result = _bash(
            tmp_path,
            "install_operator rel ns chart 1.0.0\n",
            {},
            chart="chart-1.0.0",
        )
        assert result.returncode == 0, result.stderr
        assert "unbound variable" not in result.stderr
        assert "already at 1.0.0 — skipping" in result.stdout

    def test_a_rebuilt_image_with_a_new_ship_tag_is_rolled_out(self, tmp_path):
        """A rebuild ships as <upstream>-fangorn.<hash of its build inputs>.

        Shipped under the upstream tag, a fixed metrics-server build never
        changed image.tag, so the gate skipped it at an unchanged chart and the
        broken binary kept running. A new build is a new tag, so it applies.
        """
        result = _bash(
            tmp_path,
            "install_operator rel ns chart 3.14.0"
            ' --set "image.tag=v0.9.1-fangorn.0123456789ab"\n',
            {"image": {"tag": "v0.9.1-fangorn.ba9876543210"}},
            chart="chart-3.14.0",
        )
        assert result.returncode == 0, result.stderr
        assert "image.tag differs from the deployed value" in result.stdout
        assert "upgrade" in _actions(tmp_path)

    def test_an_unchanged_ship_tag_is_skipped(self, tmp_path):
        result = _bash(
            tmp_path,
            "install_operator rel ns chart 3.14.0"
            ' --set "image.tag=v0.9.1-fangorn.0123456789ab"\n',
            {"image": {"tag": "v0.9.1-fangorn.0123456789ab"}},
            chart="chart-3.14.0",
        )
        assert result.returncode == 0, result.stderr
        assert "already at 3.14.0 — skipping" in result.stdout
        assert _actions(tmp_path) == ""


def _cnpg_block() -> str:
    """The shipped CloudNativePG install section, run as-is below."""
    script = _SCRIPT.read_text()
    start = script.index("# 2c. CloudNativePG")
    # Up to the next section (the Keycloak Operator, covered in
    # test_helm_deploy_auth.py), which shells out to keycloak-operator.sh.
    end = script.index("# 2d. Keycloak Operator", start)
    return script[start:end]


class TestCloudNativePg:
    """The CNPG install goes through the same gate: always on local k3s, on AWS
    only for an environment running the in-cluster Keycloak."""

    _PINS = (
        "CNPG_VERSION=0.29.1\n"
        "CNPG_OPERATOR_IMAGE_VERSION=1.30.1\n"
        "ECR_HELM=oci://ecr.example/fangorn-x-helm\n"
    )
    _DEPLOYED = {
        "image": {"tag": "1.30.1"},
        "monitoring": {
            "podMonitorEnabled": False,
            "grafanaDashboard": {"create": False},
        },
    }

    def _run(
        self,
        tmp_path: Path,
        mode: str,
        deployed: object,
        chart: str | None,
        in_cluster_keycloak: bool = False,
        own_registry: bool = False,
    ):
        # kubectl as a function, so the rollout wait is recorded alongside helm's
        # actions (the PATH stub only answers `get crd`). The shared auth gate
        # (_deploy-common.sh, driven for real in test_helm_deploy_auth.py) is
        # stubbed; it records being asked, so MODE=local can prove it never is.
        gate = (
            "auth_in_cluster_keycloak() {\n"
            f'    echo "gate" >> "{tmp_path}/gate.txt"\n'
            + (
                "    return 0\n"
                if in_cluster_keycloak
                else '    AUTH_SKIP_REASON="stubbed: no keycloak"; return 1\n'
            )
            + "}\n"
        )
        body = (
            _scheme(mode, own_registry)
            + gate
            + self._PINS
            + _auth_gate()
            + f'kubectl() {{ printf "kubectl %s\\n" "$*" >> "{tmp_path}/actions.txt"; }}\n'
            + _cnpg_block()
        )
        return _bash(tmp_path, body, deployed, chart)

    def test_local_installs_the_pinned_operator_then_waits_for_it(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        upgrade = next(line for line in lines if line.startswith("upgrade"))
        assert "oci://ghcr.io/cloudnative-pg/charts/cloudnative-pg" in upgrade
        assert "--version 0.29.1" in upgrade
        assert "image.tag=1.30.1" in upgrade
        assert "monitoring.podMonitorEnabled=false" in upgrade
        assert "monitoring.grafanaDashboard.create=false" in upgrade
        # The Cluster CR is admitted by the operator's webhooks, so the rollout
        # wait must follow the install.
        rollout = [line for line in lines if "rollout status" in line]
        assert rollout == [
            "kubectl rollout status deploy/cloudnative-pg -n fangorn-infrastructure "
            "--timeout=300s"
        ]
        assert lines.index(rollout[0]) > lines.index(upgrade)

    def test_a_matching_release_is_skipped(self, tmp_path):
        result = self._run(
            tmp_path, "local", self._DEPLOYED, chart="cloudnative-pg-0.29.1"
        )
        assert result.returncode == 0, result.stderr
        assert "already at 0.29.1 — skipping" in result.stdout
        assert "upgrade" not in _actions(tmp_path)

    def test_an_operator_image_bump_is_applied(self, tmp_path):
        deployed = {**self._DEPLOYED, "image": {"tag": "1.30.0"}}
        result = self._run(tmp_path, "local", deployed, chart="cloudnative-pg-0.29.1")
        assert result.returncode == 0, result.stderr
        assert "image.tag differs from the deployed value" in result.stdout
        assert "upgrade" in _actions(tmp_path)

    def test_local_installs_without_asking_the_auth_gate(self, tmp_path):
        """The platform Postgres needs it locally whatever the identity provider."""
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        assert "upgrade" in _actions(tmp_path)
        assert not (tmp_path / "gate.txt").exists()

    def test_aws_without_the_in_cluster_keycloak_does_not_install_it(self, tmp_path):
        """AWS runs Aurora: no in-cluster Postgres for the operator to manage."""
        result = self._run(tmp_path, "aws", {}, chart=None)
        assert result.returncode == 0, result.stderr
        assert _actions(tmp_path) == ""
        assert "Skipping CloudNativePG" in result.stdout
        assert "stubbed: no keycloak" in result.stdout
        assert (tmp_path / "gate.txt").exists()

    def test_aws_with_the_in_cluster_keycloak_installs_from_the_mirror(self, tmp_path):
        """Keycloak's database is a CNPG Cluster, so its operator must be there."""
        result = self._run(tmp_path, "aws", {}, chart=None, in_cluster_keycloak=True)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        upgrade = next(line for line in lines if line.startswith("upgrade"))
        assert "oci://ecr.example/fangorn-x-helm/cloudnative-pg" in upgrade
        assert (
            "image.repository=ecr.example/fangorn-x/cloudnative-pg/cloudnative-pg"
            in upgrade
        )
        assert "image.tag=1.30.1" in upgrade
        rollout = [line for line in lines if "rollout status" in line]
        assert rollout and lines.index(rollout[0]) > lines.index(upgrade)

    def test_a_cluster_of_your_own_takes_the_registry_and_the_pull_secret(
        self, tmp_path
    ):
        result = self._run(tmp_path, "local", {}, chart=None, own_registry=True)
        assert result.returncode == 0, result.stderr
        upgrade = next(
            line
            for line in _actions(tmp_path).splitlines()
            if line.startswith("upgrade")
        )
        assert f"oci://{_OWN_PREFIX}-helm/cloudnative-pg --version 0.29.1" in upgrade
        assert (
            f"image.repository={_OWN_PREFIX}/cloudnative-pg/cloudnative-pg" in upgrade
        )
        assert "imagePullSecrets[0].name=fangorn-pull" in upgrade

    def test_local_with_no_registry_sets_no_repository_or_secret(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        assert "image.repository" not in _actions(tmp_path)
        assert "imagePullSecrets" not in _actions(tmp_path)

    @pytest.mark.parametrize(
        ("mode", "url"),
        [
            ("local", "oci://ghcr.io/cloudnative-pg/charts/cloudnative-pg"),
            ("aws", "oci://ecr.example/fangorn-x-helm/cloudnative-pg"),
        ],
    )
    def test_chart_url_resolves_in_both_modes(self, tmp_path, mode, url):
        body = _scheme(mode) + self._PINS + "chart_url cloudnative-pg 0.29.1\n"
        result = _bash(tmp_path, body, {}, chart=None)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == url


def _crd_helper() -> str:
    """install_operator_with_crds and the temp-dir tracking it uses, as shipped."""
    return "".join(
        extract_function(_SCRIPT, name) + "\n"
        for name in (
            "_remove_temp_dirs",
            "_track_temp_dir",
            "install_operator_with_crds",
        )
    )


def _valkey_block() -> str:
    """The shipped Valkey Operator install section, run as-is below."""
    script = _SCRIPT.read_text()
    start = script.index("# 2e. Valkey Operator")
    end = script.index("# 2f. cert-manager readiness", start)
    return script[start:end]


class TestValkeyOperator:
    """Local-only, CRDs applied from the pulled chart before the release."""

    _PINS = (
        "VALKEY_OPERATOR_VERSION=0.8.0\n"
        "VALKEY_OPERATOR_IMAGE_VERSION=v0.8.0\n"
        "ECR_HELM=oci://ecr.example/fangorn-x-helm\n"
    )
    _DEPLOYED = {"image": {"tag": "v0.8.0"}, "metrics": {"enabled": False}}

    def _run(
        self,
        tmp_path: Path,
        mode: str,
        deployed: object,
        chart: str | None,
        own_registry: bool = False,
    ):
        # kubectl is a function so the CRD apply and rollout wait are recorded
        # in order.
        body = (
            _scheme(mode, own_registry)
            + self._PINS
            + _pull_stub(tmp_path, "valkey-operator")
            + f'kubectl() {{ printf "kubectl %s\\n" "$*" >> "{tmp_path}/actions.txt"; }}\n'
            + _crd_helper()
            + _valkey_block()
        )
        return _bash(tmp_path, body, deployed, chart)

    def test_a_cluster_of_your_own_takes_the_registry_and_the_pull_secret(
        self, tmp_path
    ):
        """The chart's imagePullSecrets is a list of names, not of {name:}."""
        result = self._run(tmp_path, "local", {}, chart=None, own_registry=True)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        pull = next(line for line in lines if line.startswith("pull"))
        assert f"pull oci://{_OWN_PREFIX}-helm/valkey-operator --version 0.8.0" in pull
        upgrade = next(line for line in lines if line.startswith("upgrade"))
        assert f"image.registry={_OWN_PREFIX}" in upgrade
        assert "image.repository=valkey-io/valkey-operator" in upgrade
        assert "imagePullSecrets[0]=fangorn-pull" in upgrade
        assert "imagePullSecrets[0].name" not in upgrade

    def test_local_pulls_applies_crds_installs_then_waits(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        pull = next(i for i, line in enumerate(lines) if line.startswith("pull"))
        assert "valkey-operator --repo https://valkey.io/valkey-helm" in lines[pull]
        assert "--version 0.8.0" in lines[pull]
        crds = next(i for i, line in enumerate(lines) if "kubectl apply" in line)
        assert "--server-side --force-conflicts -f " in lines[crds]
        assert lines[crds].endswith("/valkey-operator/crds/")
        upgrade = next(i for i, line in enumerate(lines) if line.startswith("upgrade"))
        # The release is installed from the same pull whose CRDs were applied.
        crd_dir = lines[crds].split(" -f ", 1)[1].removesuffix("crds/").rstrip("/")
        assert f" {crd_dir} " in lines[upgrade]
        assert "--version 0.8.0" in lines[upgrade]
        assert "image.tag=v0.8.0" in lines[upgrade]
        assert "metrics.enabled=false" in lines[upgrade]
        rollout = [i for i, line in enumerate(lines) if "rollout status" in line]
        assert [lines[i] for i in rollout] == [
            "kubectl rollout status deploy/valkey-operator -n fangorn-infrastructure "
            "--timeout=300s"
        ]
        assert pull < crds < upgrade < rollout[0]

    def test_crds_are_reapplied_even_when_the_release_is_skipped(self, tmp_path):
        """Helm never upgrades crds/: the apply is what moves them on a bump."""
        result = self._run(
            tmp_path, "local", self._DEPLOYED, chart="valkey-operator-0.8.0"
        )
        assert result.returncode == 0, result.stderr
        assert "already at 0.8.0 — skipping" in result.stdout
        actions = _actions(tmp_path)
        assert "kubectl apply --server-side --force-conflicts" in actions
        assert "upgrade" not in actions

    def test_an_operator_image_bump_is_applied(self, tmp_path):
        deployed = {**self._DEPLOYED, "image": {"tag": "v0.7.1"}}
        result = self._run(tmp_path, "local", deployed, chart="valkey-operator-0.8.0")
        assert result.returncode == 0, result.stderr
        assert "image.tag differs from the deployed value" in result.stdout
        assert "upgrade" in _actions(tmp_path)

    def test_aws_installs_nothing(self, tmp_path):
        """AWS runs ElastiCache Serverless: no ValkeyCluster to reconcile."""
        result = self._run(tmp_path, "aws", {}, chart=None)
        assert result.returncode == 0, result.stderr
        assert _actions(tmp_path) == ""
        assert "Skipping Valkey Operator (AWS uses ElastiCache Serverless)" in (
            result.stdout
        )

    def test_chart_url_is_the_https_repo_locally(self, tmp_path):
        body = _scheme("local") + self._PINS + "chart_url valkey-operator 0.8.0\n"
        result = _bash(tmp_path, body, {}, chart=None)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "https://valkey.io/valkey-helm"

    def test_chart_url_refuses_on_aws(self, tmp_path):
        body = _scheme("aws") + self._PINS + "chart_url valkey-operator 0.8.0\n"
        result = _bash(tmp_path, body, {}, chart=None)
        assert result.returncode != 0
        assert "AWS uses ElastiCache" in result.stderr


def _otel_block() -> str:
    """The shipped cert-manager wait + OpenTelemetry Operator section, as-is."""
    script = _SCRIPT.read_text()
    start = script.index("# 2f. cert-manager readiness")
    end = script.index("# 2g. The Grafana Operator", start)
    return script[start:end]


class TestOpenTelemetryOperator:
    """Both modes, after the cert-manager webhook has its CA bundle."""

    _PINS = (
        "OTEL_OPERATOR_VERSION=0.126.2\n"
        "OTEL_OPERATOR_IMAGE_VERSION=0.161.0\n"
        "OTEL_COLLECTOR_IMAGE_VERSION=0.163.2\n"
        "ECR_HELM=oci://ecr.example/fangorn-x-helm\n"
    )
    # What `helm get values` returns for a local release this script installed.
    _DEPLOYED = {
        "admissionWebhooks": {
            "certManager": {"enabled": True},
            "pods": {
                "namespaceSelector": {
                    "matchLabels": {
                        "kubernetes.io/metadata.name": "fangorn-observability"
                    }
                }
            },
        },
        "crds": {"annotations": {"helm.sh/resource-policy": "keep"}},
        "manager": {
            "collectorImage": {
                "repository": "docker.io/otel/opentelemetry-collector",
                "tag": "0.163.2",
            },
            "image": {"tag": "0.161.0"},
            "resources": {
                "limits": {"cpu": "500m", "memory": "256Mi"},
                "requests": {"cpu": "50m", "memory": "128Mi"},
            },
        },
    }

    def _run(
        self,
        tmp_path: Path,
        mode: str,
        deployed: object,
        chart: str | None,
        ca_bundle: str = "Q0E=",
        own_registry: bool = False,
    ):
        # kubectl as a function: every call is recorded in order, and the
        # webhook-configuration read answers with `ca_bundle`. sleep is a no-op
        # so the never-injected case does not wait out the real 5-minute loop.
        kubectl = (
            "kubectl() {\n"
            f'  printf "kubectl %s\\n" "$*" >> "{tmp_path}/actions.txt"\n'
            '  if [[ "$1 $2" == "get validatingwebhookconfiguration" ]]; then\n'
            f'    printf "%s" "{ca_bundle}"\n'
            "  fi\n"
            "}\n"
            "sleep() { :; }\n"
        )
        body = _scheme(mode, own_registry) + self._PINS + kubectl + _otel_block()
        return _bash(tmp_path, body, deployed, chart)

    def test_local_waits_for_cert_manager_installs_then_waits(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        webhook = lines.index(
            "kubectl rollout status deployment/cert-manager-webhook "
            "-n fangorn-infrastructure --timeout=300s"
        )
        ca = next(i for i, line in enumerate(lines) if "caBundle" in line)
        upgrade = next(i for i, line in enumerate(lines) if line.startswith("upgrade"))
        rollout = lines.index(
            "kubectl rollout status deploy/opentelemetry-operator "
            "-n fangorn-infrastructure --timeout=300s"
        )
        assert webhook < ca < upgrade < rollout
        install = lines[upgrade]
        assert (
            "opentelemetry-operator oci://ghcr.io/open-telemetry/"
            "opentelemetry-helm-charts/opentelemetry-operator --version 0.126.2"
        ) in install
        assert "-n fangorn-infrastructure" in install
        for flag in (
            "manager.image.tag=0.161.0",
            "manager.collectorImage.repository=docker.io/otel/opentelemetry-collector",
            "manager.collectorImage.tag=0.163.2",
            "admissionWebhooks.certManager.enabled=true",
            "crds.annotations.helm\\.sh/resource-policy=keep",
            "manager.resources.requests.memory=128Mi",
            "manager.resources.limits.memory=256Mi",
        ):
            assert flag in install, flag
        # Local pulls the operator image from upstream.
        assert "manager.image.repository" not in install

    def test_aws_pulls_chart_and_images_from_the_mirror(self, tmp_path):
        result = self._run(tmp_path, "aws", {}, chart=None)
        assert result.returncode == 0, result.stderr
        install = next(
            line
            for line in _actions(tmp_path).splitlines()
            if line.startswith("upgrade")
        )
        assert "oci://ecr.example/fangorn-x-helm/opentelemetry-operator" in install
        assert (
            "manager.image.repository=ecr.example/fangorn-x/open-telemetry/"
            "opentelemetry-operator/opentelemetry-operator"
        ) in install
        assert (
            "manager.collectorImage.repository=ecr.example/fangorn-x/otel/"
            "opentelemetry-collector"
        ) in install

    def test_a_cluster_of_your_own_takes_the_registry_and_the_pull_secret(
        self, tmp_path
    ):
        result = self._run(tmp_path, "local", {}, chart=None, own_registry=True)
        assert result.returncode == 0, result.stderr
        install = next(
            line
            for line in _actions(tmp_path).splitlines()
            if line.startswith("upgrade")
        )
        assert f"oci://{_OWN_PREFIX}-helm/opentelemetry-operator" in install
        assert (
            f"manager.image.repository={_OWN_PREFIX}/open-telemetry/"
            "opentelemetry-operator/opentelemetry-operator"
        ) in install
        assert (
            f"manager.collectorImage.repository={_OWN_PREFIX}/otel/"
            "opentelemetry-collector"
        ) in install
        assert "imagePullSecrets[0].name=fangorn-pull" in install

    def test_a_matching_release_is_skipped(self, tmp_path):
        """The escaped-dot keys read back as deployed: no reinstall every run."""
        result = self._run(
            tmp_path, "local", self._DEPLOYED, chart="opentelemetry-operator-0.126.2"
        )
        assert result.returncode == 0, result.stderr
        assert "opentelemetry-operator already at 0.126.2 — skipping" in result.stdout
        assert "upgrade" not in _actions(tmp_path)

    def test_an_operator_image_bump_is_applied(self, tmp_path):
        deployed = {
            **self._DEPLOYED,
            "manager": {**self._DEPLOYED["manager"], "image": {"tag": "0.160.0"}},
        }
        result = self._run(
            tmp_path, "local", deployed, chart="opentelemetry-operator-0.126.2"
        )
        assert result.returncode == 0, result.stderr
        assert "manager.image.tag differs from the deployed value" in result.stdout

    def test_no_ca_bundle_stops_before_the_install(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None, ca_bundle="")
        assert result.returncode != 0
        assert "CA bundle never injected" in result.stderr
        assert "upgrade" not in _actions(tmp_path)

    def test_the_wait_runs_whatever_the_mlops_profile(self):
        """It used to live inside the KServe (features.mlops) block."""
        script = _SCRIPT.read_text()
        wait = script.index("kubectl rollout status deployment/cert-manager-webhook")
        assert (
            script.count("kubectl rollout status deployment/cert-manager-webhook") == 1
        )
        assert wait < script.index('if [[ "$MLOPS" != "true" ]]; then')


def _grafana_block() -> str:
    """The shipped Grafana Operator install section, run as-is below."""
    script = _SCRIPT.read_text()
    start = script.index("# 2g. The Grafana Operator")
    end = script.index("# 2h. The Fluent Operator", start)
    return script[start:end]


class TestGrafanaOperator:
    """Both modes; mutable CRDs, scoped to fangorn-observability, then a wait."""

    _PINS = (
        "GRAFANA_OPERATOR_VERSION=5.25.0\n"
        "GRAFANA_OPERATOR_IMAGE_VERSION=v5.25.0\n"
        "ECR_HELM=oci://ecr.example/fangorn-x-helm\n"
    )
    # What `helm get values` returns for a local release this script installed.
    _DEPLOYED = {
        "crds": {"immutable": False},
        "watchNamespaces": "fangorn-observability",
        "image": {"tag": "v5.25.0"},
        "resources": {
            "limits": {"cpu": "500m", "memory": "256Mi"},
            "requests": {"cpu": "50m", "memory": "64Mi"},
        },
    }

    def _run(
        self,
        tmp_path: Path,
        mode: str,
        deployed: object,
        chart: str | None,
        own_registry: bool = False,
    ):
        kubectl = (
            "kubectl() {\n"
            f'  printf "kubectl %s\\n" "$*" >> "{tmp_path}/actions.txt"\n'
            "}\n"
        )
        body = _scheme(mode, own_registry) + self._PINS + kubectl + _grafana_block()
        return _bash(tmp_path, body, deployed, chart)

    def test_a_cluster_of_your_own_takes_the_registry_and_the_pull_secret(
        self, tmp_path
    ):
        result = self._run(tmp_path, "local", {}, chart=None, own_registry=True)
        assert result.returncode == 0, result.stderr
        install = next(
            line
            for line in _actions(tmp_path).splitlines()
            if line.startswith("upgrade")
        )
        assert f"oci://{_OWN_PREFIX}-helm/grafana-operator" in install
        assert f"image.registry={_OWN_PREFIX}" in install
        assert "image.repository=grafana/grafana-operator" in install
        assert "imagePullSecrets[0].name=fangorn-pull" in install

    def test_local_installs_then_waits_for_the_rollout(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        upgrade = next(i for i, line in enumerate(lines) if line.startswith("upgrade"))
        rollout = lines.index(
            "kubectl rollout status deploy/grafana-operator "
            "-n fangorn-infrastructure --timeout=300s"
        )
        assert upgrade < rollout
        install = lines[upgrade]
        assert (
            "grafana-operator oci://ghcr.io/grafana/helm-charts/grafana-operator "
            "--version 5.25.0"
        ) in install
        assert "-n fangorn-infrastructure" in install
        for flag in (
            "crds.immutable=false",
            "watchNamespaces=fangorn-observability",
            "image.tag=v5.25.0",
            "resources.requests.memory=64Mi",
            "resources.limits.memory=256Mi",
        ):
            assert flag in install, flag
        # Local pulls the operator image from upstream ghcr.io.
        assert "image.registry" not in install
        assert "image.repository" not in install

    def test_aws_pulls_chart_and_image_from_the_mirror(self, tmp_path):
        result = self._run(tmp_path, "aws", {}, chart=None)
        assert result.returncode == 0, result.stderr
        install = next(
            line
            for line in _actions(tmp_path).splitlines()
            if line.startswith("upgrade")
        )
        assert "oci://ecr.example/fangorn-x-helm/grafana-operator" in install
        # The same image as before the registry scheme, split at the prefix.
        assert "image.registry=ecr.example/fangorn-x " in install
        assert "image.repository=grafana/grafana-operator" in install

    def test_a_matching_release_is_skipped(self, tmp_path):
        result = self._run(
            tmp_path, "local", self._DEPLOYED, chart="grafana-operator-5.25.0"
        )
        assert result.returncode == 0, result.stderr
        assert "grafana-operator already at 5.25.0 — skipping" in result.stdout
        assert "upgrade" not in _actions(tmp_path)

    def test_an_operator_image_bump_is_applied(self, tmp_path):
        deployed = {**self._DEPLOYED, "image": {"tag": "v5.24.0"}}
        result = self._run(tmp_path, "local", deployed, chart="grafana-operator-5.25.0")
        assert result.returncode == 0, result.stderr
        assert "image.tag differs from the deployed value" in result.stdout

    def test_it_installs_before_kserve_whatever_the_mlops_profile(self):
        """helm-deploy-observability.sh needs it in every profile."""
        script = _SCRIPT.read_text()
        install = script.index("install_operator grafana-operator ")
        assert install < script.index('if [[ "$MLOPS" != "true" ]]; then')


def _fluent_block() -> str:
    """The shipped Fluent Operator install section, run as-is below."""
    script = _SCRIPT.read_text()
    start = script.index("# 2h. The Fluent Operator")
    end = script.index("# 3. KServe", start)
    return script[start:end]


class TestFluentOperator:
    """Both modes; CRDs applied from the pulled chart, no chart pipeline."""

    _PINS = (
        "FLUENT_OPERATOR_VERSION=4.3.0\n"
        "FLUENT_OPERATOR_IMAGE_VERSION=3.10.0\n"
        "ECR_HELM=oci://ecr.example/fangorn-x-helm\n"
    )
    # What `helm get values` returns for a local release this script installed.
    _DEPLOYED = {
        "containerRuntime": "containerd",
        "fluentbit": {"enable": False, "input": {"systemd": {"enable": False}}},
        "operator": {
            "disableComponentControllers": "fluentd",
            "image": {"tag": "3.10.0"},
            "resources": {
                "limits": {"cpu": "200m", "memory": "256Mi"},
                "requests": {"cpu": "50m", "memory": "64Mi"},
            },
        },
    }

    def _run(
        self,
        tmp_path: Path,
        mode: str,
        deployed: object,
        chart: str | None,
        own_registry: bool = False,
    ):
        # kubectl is a function so the CRD apply and rollout wait are recorded
        # in order.
        body = (
            _scheme(mode, own_registry)
            + self._PINS
            + _pull_stub(tmp_path, "fluent-operator")
            + f'kubectl() {{ printf "kubectl %s\\n" "$*" >> "{tmp_path}/actions.txt"; }}\n'
            + _crd_helper()
            + _fluent_block()
        )
        return _bash(tmp_path, body, deployed, chart)

    def test_a_cluster_of_your_own_takes_the_registry_and_the_pull_secret(
        self, tmp_path
    ):
        result = self._run(tmp_path, "local", {}, chart=None, own_registry=True)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        pull = next(line for line in lines if line.startswith("pull"))
        assert f"pull oci://{_OWN_PREFIX}-helm/fluent-operator --version 4.3.0" in pull
        install = next(line for line in lines if line.startswith("upgrade"))
        assert f"operator.image.registry={_OWN_PREFIX}" in install
        assert (
            "operator.image.repository=fluent/fluent-operator/fluent-operator"
            in install
        )
        assert "operator.imagePullSecrets[0].name=fangorn-pull" in install

    def test_local_pulls_applies_crds_installs_then_waits(self, tmp_path):
        result = self._run(tmp_path, "local", {}, chart=None)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        pull = next(i for i, line in enumerate(lines) if line.startswith("pull"))
        assert (
            "fluent-operator --repo https://fluent.github.io/helm-charts" in lines[pull]
        )
        assert "--version 4.3.0" in lines[pull]
        crds = next(i for i, line in enumerate(lines) if "kubectl apply" in line)
        assert "--server-side --force-conflicts -f " in lines[crds]
        assert lines[crds].endswith("/fluent-operator/crds/")
        upgrade = next(i for i, line in enumerate(lines) if line.startswith("upgrade"))
        # The release is installed from the same pull whose CRDs were applied.
        crd_dir = lines[crds].split(" -f ", 1)[1].removesuffix("crds/").rstrip("/")
        assert f" {crd_dir} " in lines[upgrade]
        install = lines[upgrade]
        assert "--version 4.3.0" in install
        assert "-n fangorn-infrastructure" in install
        for flag in (
            "fluentbit.enable=false",
            "containerRuntime=containerd",
            "fluentbit.input.systemd.enable=false",
            "operator.disableComponentControllers=fluentd",
            "operator.image.tag=3.10.0",
            "operator.resources.limits.memory=256Mi",
        ):
            assert flag in install, flag
        # Local pulls the operator image from upstream ghcr.io.
        assert "operator.image.registry" not in install
        assert "operator.image.repository" not in install
        rollout = lines.index(
            "kubectl rollout status deploy/fluent-operator "
            "-n fangorn-infrastructure --timeout=300s"
        )
        assert pull < crds < upgrade < rollout

    def test_aws_pulls_chart_and_image_from_the_mirror(self, tmp_path):
        result = self._run(tmp_path, "aws", {}, chart=None)
        assert result.returncode == 0, result.stderr
        lines = _actions(tmp_path).splitlines()
        pull = next(line for line in lines if line.startswith("pull"))
        assert "pull oci://ecr.example/fangorn-x-helm/fluent-operator " in pull
        assert "--repo" not in pull
        install = next(line for line in lines if line.startswith("upgrade"))
        # The same image as before the registry scheme, split at the prefix.
        assert "operator.image.registry=ecr.example/fangorn-x " in install
        assert (
            "operator.image.repository=fluent/fluent-operator/fluent-operator"
            in install
        )
        assert "fluentbit.enable=false" in install

    def test_crds_are_reapplied_even_when_the_release_is_skipped(self, tmp_path):
        """Helm never upgrades crds/: the apply is what moves them on a bump."""
        result = self._run(
            tmp_path, "local", self._DEPLOYED, chart="fluent-operator-4.3.0"
        )
        assert result.returncode == 0, result.stderr
        assert "fluent-operator already at 4.3.0 — skipping" in result.stdout
        actions = _actions(tmp_path)
        assert "upgrade" not in actions
        assert "/fluent-operator/crds/" in actions

    def test_an_operator_image_bump_is_applied(self, tmp_path):
        deployed = {
            **self._DEPLOYED,
            "operator": {**self._DEPLOYED["operator"], "image": {"tag": "3.9.0"}},
        }
        result = self._run(tmp_path, "local", deployed, chart="fluent-operator-4.3.0")
        assert result.returncode == 0, result.stderr
        assert "operator.image.tag differs from the deployed value" in result.stdout

    def test_it_installs_in_every_profile_before_kserve(self):
        """helm-deploy-observability.sh needs it whatever the profile."""
        script = _SCRIPT.read_text()
        install = script.index("install_operator_with_crds fluent-operator ")
        assert script.index("install_operator grafana-operator ") < install
        assert install < script.index('if [[ "$MLOPS" != "true" ]]; then')
