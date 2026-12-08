"""Every chart deploy passes clusters/<spec>/global.yaml, once, when it exists.

The values every chart shares live in one optional file,
clusters/<spec>/global.yaml. The promises:

- helm-deploy-fangorn.sh, -gateway.sh, -auth.sh and -observability.sh, in both
  deploy modes, and helm-deploy-data.sh (`make dev-infra`, the local
  fangorn-data release), each hand helm that file with `-f`;
- the fangorn and gateway deploys pass it after config/components.yaml and
  before the environment's own values file, so that file can still override it;
- with no such file they hand helm nothing extra.

helm, kubectl and aws are stubbed on PATH and the infrastructure tree is a copy
under tmp_path (FANGORN_INFRA_DIR), so the test is offline and writes nothing
into the source tree.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.helm.render_invariants import images
from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_SCRIPTS = Path(__file__).resolve().parents[1]
# The operator APIs the observability chart gates its CRs on (as
# helm/tests/helm_test_helpers.OBSERVABILITY_API_VERSIONS).
OBSERVABILITY_API_VERSIONS = (
    "opentelemetry.io/v1beta1",
    "grafana.integreatly.org/v1beta1",
    "fluentbit.fluent.io/v1alpha2",
)
_INFRA = _SCRIPTS.parent

# Records the arguments of `helm upgrade`, and keeps a copy of each -f file
# (as "<file> <copy>" lines): the deploy removes its temporary ones on exit.
_HELM_STUB = """#!/usr/bin/env bash
[[ "$1" == "get" ]] && { echo '{}'; exit 0; }
# No release is installed (helm-deploy-data.sh refuses a leftover fangorn-dev).
[[ "$1" == "status" ]] && exit 1
[[ "$1" != "upgrade" ]] && exit 0
printf '%s\\n' "$@" > "$HELM_ARGS"
n=0
previous=""
for arg in "$@"; do
  if [[ "$previous" == "-f" && -f "$arg" ]]; then
    n=$((n + 1))
    cp "$arg" "$HELM_ARGS.$n.yaml"
    echo "$arg $HELM_ARGS.$n.yaml" >> "$HELM_ARGS.files"
  fi
  # A --set-file's file goes with the deploy's temporary dir too: keep a copy
  # and record its key=path argument against key=copy.
  if [[ "$previous" == "--set-file" && -f "${arg#*=}" ]]; then
    n=$((n + 1))
    cp "${arg#*=}" "$HELM_ARGS.$n.set"
    echo "$arg ${arg%%=*}=$HELM_ARGS.$n.set" >> "$HELM_ARGS.files"
  fi
  previous="$arg"
done
exit 0
"""
_SILENT_STUB = "#!/usr/bin/env bash\nexit 0\n"
_FAILING_STUB = "#!/usr/bin/env bash\nexit 1\n"

_DEPLOYS = {
    "helm-deploy-fangorn.sh": ("local", "local"),
    "helm-deploy-fangorn.sh aws": ("aws", "review"),
    "helm-deploy-fangorn.sh integ": ("aws", "integ"),
    "helm-deploy-gateway.sh": ("local", "local"),
    "helm-deploy-auth.sh": ("local", "local"),
    "helm-deploy-observability.sh": ("local", "local"),
    "helm-deploy-gateway.sh aws": ("aws", "review"),
    "helm-deploy-auth.sh aws": ("aws", "review"),
    "helm-deploy-observability.sh aws": ("aws", "review"),
    "helm-deploy-data.sh": ("local", "local"),
}


_PULL_SECRETS = {"global": {"imagePullSecrets": [{"name": "registry-pull"}]}}


def _infra_copy(tmp_path: Path, spec: str, global_values: dict | None) -> Path:
    infra = tmp_path / "infra"
    for part in ("helm", f"clusters/{spec}"):
        shutil.copytree(_INFRA / part, infra / part)
    (infra / "config").mkdir()
    shutil.copy(_INFRA / "config/components.yaml", infra / "config")
    shutil.copy(_INFRA / "operator-versions.env", infra)
    if global_values is not None:
        (infra / "clusters" / spec / "global.yaml").write_text(
            yaml.safe_dump(global_values)
        )
    return infra


def _helm_upgrade_args(
    tmp_path: Path, deploy: str, global_values: dict | None
) -> list[str]:
    script = deploy.split()[0]
    mode, spec = _DEPLOYS[deploy]
    infra = _infra_copy(tmp_path, spec, global_values)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (
        ("helm", _HELM_STUB),
        ("aws", _FAILING_STUB),
    ):
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    # A local k3s to the MODE=local guard; every other call succeeds silently.
    install_fake_kubectl(bindir)
    helm_args = tmp_path / "helm-args.txt"
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPTS / script)],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp_path),
            "KUBECONFIG": str(tmp_path / "no-kubeconfig"),
            "MODE": mode,
            "TARGET": spec,
            "CLUSTER_SPEC": spec,
            "FANGORN_INFRA_DIR": str(infra),
            "FANGORN_REPO_ROOT": str(tmp_path),
            # helm-deploy-fangorn.sh skips its values entirely under this seam.
            "FANGORN_SKIP_CONFIG": "false"
            if script == "helm-deploy-fangorn.sh"
            else "true",
            "AUTH_PROVIDER": "keycloak",
            # What the fork's in-cluster Keycloak on AWS requires: its public
            # hostname, and credentials that are not the chart's dev defaults.
            "FANGORN_DOMAIN_NAME": "fangorn.example.com",
            "FANGORN_AUTH_KEYCLOAK_ADMIN_USER": "site-admin",
            "FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD": "not-the-default",  # pragma: allowlist secret
            "FANGORN_AUTH_POSTGRES_PASSWORD": "not-the-default",  # pragma: allowlist secret
            "FANGORN_AUTH_UI_CLIENT_SECRET": "not-the-default",  # pragma: allowlist secret
            "FANGORN_AUTH_API_CLIENT_SECRET": "not-the-default",  # pragma: allowlist secret
            "FANGORN_EDGE": '{"termination": "none"}',
            "S3_BUCKET": "bucket",
            "AWS_ACCOUNT": "123456789012",
            "AWS_DEFAULT_REGION": "us-east-1",
            "CONTENT_HASH_PYTHON": "abc",
            "CONTENT_HASH_UI": "def",
            "CONTENT_HASH_SPARK": "spk",
            "HELM_ARGS": str(helm_args),
        },
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return helm_args.read_text().splitlines()


def _values_files(args: list[str]) -> list[str]:
    return [args[i + 1] for i, arg in enumerate(args) if arg == "-f"]


@pytest.mark.parametrize("deploy", sorted(_DEPLOYS))
class TestEveryChartDeployPassesTheGlobalValues:
    def test_the_file_is_passed_once(self, tmp_path: Path, deploy: str) -> None:
        files = _values_files(_helm_upgrade_args(tmp_path, deploy, _PULL_SECRETS))
        global_files = [f for f in files if f.endswith("/global.yaml")]
        spec = _DEPLOYS[deploy][1]
        assert global_files == [str(tmp_path / "infra/clusters" / spec / "global.yaml")]

    def test_nothing_is_passed_without_one(self, tmp_path: Path, deploy: str) -> None:
        files = _values_files(_helm_upgrade_args(tmp_path, deploy, None))
        assert not [f for f in files if f.endswith("/global.yaml")]


_OWN_VALUES_FILE = {
    "helm-deploy-fangorn.sh": "clusters/local/values.yaml",
    "helm-deploy-fangorn.sh aws": "clusters/review/values.yaml",
    "helm-deploy-gateway.sh": "helm/gateway/values-local.yaml",
    "helm-deploy-gateway.sh aws": "helm/gateway/values-review.yaml",
}


@pytest.mark.parametrize("deploy", sorted(_OWN_VALUES_FILE))
def test_it_goes_after_components_and_before_the_environments_own_file(
    tmp_path: Path, deploy: str
) -> None:
    files = _values_files(_helm_upgrade_args(tmp_path, deploy, _PULL_SECRETS))
    infra = tmp_path / "infra"
    spec = _DEPLOYS[deploy][1]
    order = [
        files.index(str(infra / "config/components.yaml")),
        files.index(str(infra / "clusters" / spec / "global.yaml")),
        files.index(str(infra / _OWN_VALUES_FILE[deploy])),
    ]
    assert order == sorted(order), files


_ECR_REGISTRY = "123456789012.dkr.ecr.us-east-1.amazonaws.com"
_ECR_MIRROR = f"{_ECR_REGISTRY}/fangorn-review"
_UPGRADE_ONLY_FLAGS = {"--install", "--create-namespace", "--wait", "--atomic"}


def _render_what_helm_was_given(tmp_path: Path, args: list[str]) -> list[dict]:
    """`helm template` with the arguments the deploy gave `helm upgrade`."""
    copies = dict(
        line.split()
        for line in (tmp_path / "helm-args.txt.files").read_text().splitlines()
    )
    template_args = []
    rest = iter(args[1:])
    for arg in rest:
        if arg in _UPGRADE_ONLY_FLAGS:
            continue
        if arg == "--timeout":
            next(rest)
            continue
        template_args.append(copies.get(arg, arg))
    # The observability chart renders its collector only where the operator's
    # API is served, as on the cluster the deploy targets.
    for api_version in OBSERVABILITY_API_VERSIONS:
        template_args += ["--api-versions", api_version]
    result = subprocess.run(  # nosec B603 B607
        ["helm", "template", *template_args],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [doc for doc in yaml.safe_load_all(result.stdout) if doc]


@pytest.mark.parametrize(
    "deploy",
    [
        "helm-deploy-fangorn.sh aws",
        "helm-deploy-gateway.sh aws",
        "helm-deploy-auth.sh aws",
        "helm-deploy-observability.sh aws",
    ],
)
def test_an_eks_deploy_pulls_from_its_own_mirror_whatever_global_yaml_names(
    tmp_path: Path, deploy: str
) -> None:
    """A registry in global.yaml is for a direct helm install. The EKS deploy
    sets its own, which must replace it rather than stack under it."""
    site = {"global": {"imageRegistry": "artifactory.example.com/fangorn/site"}}
    args = _helm_upgrade_args(tmp_path, deploy, site)
    found = images(_render_what_helm_was_given(tmp_path, args))
    assert found
    assert not [i for i in found if not i.startswith(f"{_ECR_MIRROR}")], sorted(found)


def test_the_integ_deploy_pulls_spark_from_its_ecr_repository(tmp_path: Path) -> None:
    """CI pushes Spark to `<ECR registry>/fangorn-<target>-spark` like every
    first-party image, and integ runs Spark compaction, so both of its Spark
    applications pull that repository at the content-hash tag."""
    args = _helm_upgrade_args(tmp_path, "helm-deploy-fangorn.sh integ", None)
    spark_images = {
        doc["spec"]["template"]["image"]
        for doc in _render_what_helm_was_given(tmp_path, args)
        if doc["kind"] == "ScheduledSparkApplication"
    }
    assert spark_images == {f"{_ECR_REGISTRY}/fangorn-integ-spark:ctx-spk"}
