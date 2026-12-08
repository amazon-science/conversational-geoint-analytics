"""Shared harness for the install-operators.sh tests.

Runs the whole script against stub helm, kubectl, aws, npx and curl binaries on
PATH that record every call, so nothing reaches a cluster or an account; yq is
real. The stubs' behaviour is set through the environment variables documented
on each one. kubectl is the shared local-k3s stub (``_fake_kubectl.py``), which
answers the MODE=local guard's reads unrecorded and runs this harness's own
stub for every other call.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # nosec B404
import tarfile
from pathlib import Path

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

SCRIPTS = Path(__file__).resolve().parents[1]
INFRA = SCRIPTS.parent
SCRIPT = SCRIPTS / "install-operators.sh"
INSTALL_SH = SCRIPTS / "install.sh"
COMPONENTS = INFRA / "config" / "components.yaml"

REGISTRY = "artifactory.example.com/fangorn"
ENV = "acme"
PREFIX = f"{REGISTRY}/fangorn-{ENV}"
CHART_REPO = f"oci://{PREFIX}-helm"
SECRET = "fangorn-pull"
ACCOUNT = "111122223333"
ECR = f"{ACCOUNT}.dkr.ecr.us-west-2.amazonaws.com"

# The system directories, after the stubs, and the directory of the caller's yq
# (mikefarah v4, which the scripts need) wherever it is installed.
_YQ = shutil.which("yq")
SYSTEM_PATH = ":".join([
    *([os.path.dirname(_YQ)] if _YQ else []),
    "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
])

CHART_VERSIONS = {
    "gateway-helm": "ENVOY_GATEWAY_VERSION",
    "gateway-crds-helm": "ENVOY_GATEWAY_VERSION",
    "cert-manager": "CERT_MANAGER_VERSION",
    "kserve-crd": "KSERVE_CRD_VERSION",
    "kserve-resources": "KSERVE_VERSION",
    "kserve-runtime-configs": "KSERVE_VERSION",
    "external-secrets": "EXTERNAL_SECRETS_VERSION",
    "external-dns": "EXTERNAL_DNS_VERSION",
    "metrics-server": "METRICS_SERVER_VERSION",
    "flink-kubernetes-operator": "FLINK_OPERATOR_VERSION",
    "spark-operator": "SPARK_OPERATOR_VERSION",
    # The fork's operators.
    "cloudnative-pg": "CNPG_VERSION",
    "valkey-operator": "VALKEY_OPERATOR_VERSION",
    "opentelemetry-operator": "OTEL_OPERATOR_VERSION",
    "grafana-operator": "GRAFANA_OPERATOR_VERSION",
    "fluent-operator": "FLUENT_OPERATOR_VERSION",
}

# The charts install_operator_with_crds applies the crds/ of before the release.
CRD_CHARTS = ("valkey-operator", "fluent-operator", "spark-operator")

PULL_SECRET_KEYS = {
    "envoy-gateway": "global.imagePullSecrets",
    "cert-manager": "global.imagePullSecrets",
    "kserve": "kserve.controller.imagePullSecrets",
    "kserve-runtime-configs": "kserve.servingruntime.sklearnserver.imagePullSecrets",
    "flink-kubernetes-operator": "imagePullSecrets",
    "spark-operator": "image.pullSecrets",
    # The fork's operators. The Valkey Operator's value is a list of names
    # (PULL_SECRET_LISTS); the Keycloak Operator is no chart (keycloak-operator.sh).
    "cloudnative-pg": "imagePullSecrets",
    "opentelemetry-operator": "imagePullSecrets",
    "grafana-operator": "imagePullSecrets",
    "fluent-operator": "operator.imagePullSecrets",
}

PULL_SECRET_LISTS = {"valkey-operator": "imagePullSecrets"}

# The fork's operators installed in every profile, and those only with the
# in-cluster Keycloak (always on MODE=local) or only on MODE=local.
EVERY_PROFILE = (
    "cert-manager",
    "opentelemetry-operator",
    "grafana-operator",
    "fluent-operator",
)
IN_CLUSTER_AUTH = ("cloudnative-pg",)
LOCAL_ONLY = ("valkey-operator",)

HELM = """#!/usr/bin/env bash
echo "helm $*" >> "$CALLS"
case "$1" in
  list) echo "[]" ;;
  registry) cat > /dev/null ;;
  template) echo "kind: CustomResourceDefinition" ;;
  pull)
    for dir; do :; done
    crds="$dir/${2##*/}/charts/crds/crds"
    mkdir -p "$crds/generated" "$dir/${2##*/}/crds"
    touch "$crds/gatewayapi-crds.yaml" "$crds/generated/eg.yaml" "$dir/${2##*/}/crds/crds.yaml"
    ;;
esac
exit 0
"""

# `kubectl apply -f <file>` fails when the file is not there, so a CRD path that
# does not exist in the unpacked chart fails the run; with APPLIED set, each
# applied file is appended to it. APPLY_ERROR is what the
# API server answers for a path ending in FAIL_APPLY. MISSING_SECRET_NS lists
# namespaces without the pull secret; UNREACHABLE makes every secret read fail
# as a dead cluster does. K3S_TRAEFIK is present, removing (being deleted) or
# broken (the probe errors); unset is a cluster with no helm.cattle.io API.
# WAIT_FAIL_ONCE names a CRD whose first Established wait fails.
KUBECTL = """#!/usr/bin/env bash
echo "kubectl $*" >> "$CALLS"
case "$1" in
  apply)
    prev=""
    for arg; do
      if [[ "$prev" == "-f" ]]; then
        case "$arg" in
          -) cat > /dev/null ;;
          http*) ;;
          *) [[ -e "$arg" ]] || { echo "error: the path $arg does not exist" >&2; exit 1; } ;;
        esac
        if [[ -n "${APPLIED:-}" && -f "$arg" ]]; then cat "$arg" >> "$APPLIED"; echo "---" >> "$APPLIED"; fi
        if [[ -n "${FAIL_APPLY:-}" && "$arg" == *"$FAIL_APPLY" ]]; then
          echo "$APPLY_ERROR" >&2
          exit 1
        fi
      fi
      prev="$arg"
    done
    ;;
  wait)
    if [[ -n "${WAIT_FAIL_ONCE:-}" && "$*" == *"$WAIT_FAIL_ONCE"* && ! -e "$CALLS.waited" ]]; then
      touch "$CALLS.waited"
      exit 1
    fi
    ;;
  get)
    case "$2" in
      secret)
        if [[ -n "${UNREACHABLE:-}" ]]; then
          echo "Unable to connect to the server: dial tcp 10.0.0.1:6443: i/o timeout" >&2
          exit 1
        fi
        if [[ " ${MISSING_SECRET_NS:-} " == *" $5 "* ]]; then
          echo "Error from server (NotFound): secrets \\"$3\\" not found" >&2
          exit 1
        fi
        echo "secret/$3"
        ;;
      helmcharts.helm.cattle.io)
        case "${K3S_TRAEFIK:-}" in
          present) printf 'traefik-crd ' ;;
          removing) printf 'traefik-crd 2026-11-04T10:00:00Z' ;;
          broken) echo "Unable to connect to the server" >&2; exit 1 ;;
          *) echo 'error: the server doesn'"'"'t have a resource type "helmcharts"' >&2; exit 1 ;;
        esac
        ;;
      validatingwebhookconfiguration) printf CA ;;
      clusterservingruntimes) echo "kserve-sklearnserver" ;;
      deployment)
        if [[ " $* " == *" -o json "* ]]; then
          echo '{"spec":{"selector":{"matchLabels":{"app":"kserve"}}}}'
        else
          echo "$EXTERNAL_DNS_ARGS"
        fi
        ;;
    esac
    ;;
esac
exit 0
"""

# ECR_MISSING lists repositories whose image `aws ecr describe-images` reports
# absent, ECR_NO_REPO repositories that do not exist at all; ECR_ERROR is any
# other error it fails every call with. Otherwise it reports every tag asked
# for, so verify-ecr-mirror.sh (the fork's pre-check) finds the mirror complete.
AWS = """#!/usr/bin/env bash
echo "aws $*" >> "$CALLS"
if [[ "$1 $2" == "ecr describe-images" ]]; then
  if [[ -n "${ECR_ERROR:-}" ]]; then echo "$ECR_ERROR" >&2; exit 254; fi
  for repo in ${ECR_MISSING:-}; do
    if [[ " $* " == *" --repository-name fangorn-integ/$repo "* ]]; then
      echo "An error occurred (ImageNotFoundException) when calling the DescribeImages operation" >&2
      exit 254
    fi
  done
  for repo in ${ECR_NO_REPO:-}; do
    if [[ " $* " == *" --repository-name fangorn-integ/$repo "* ]]; then
      echo "An error occurred (RepositoryNotFoundException) when calling the DescribeImages operation" >&2
      exit 254
    fi
  done
  # Every tag asked for is there, as verify-ecr-mirror.sh's --query reads it.
  for arg; do [[ "$arg" == imageTag=* ]] && printf '%s\t' "${arg#imageTag=}"; done
  echo
  exit 0
fi
echo token
"""

# curl writes what keycloak-operator.sh downloads: each file of
# operator-files.manifest, as a stand-in Keycloak CRD labelled with
# KEYCLOAK_RELEASE, the label the script checks the operator Deployment for.
CURL = """#!/usr/bin/env bash
echo "curl $*" >> "$CALLS"
out=""
prev=""
for arg; do
  [[ "$prev" == "-o" ]] && out="$arg"
  prev="$arg"
done
[[ -n "$out" ]] && cat > "$out" <<EOF
apiVersion: apiextensions.k8s.io/v1
kind: CustomResourceDefinition
metadata:
  name: stub.k8s.keycloak.org
  labels:
    app.kubernetes.io/version: ${KEYCLOAK_RELEASE}
spec:
  group: k8s.keycloak.org
EOF
exit 0
"""

RECORD = """#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$CALLS"
cat > /dev/null
exit 0
"""

# SKOPEO_COPY_FAIL is the error every `skopeo copy` fails with, as from a region
# with no route to the upstream registries.
SKOPEO = """#!/usr/bin/env bash
echo "skopeo $*" >> "$CALLS"
cat > /dev/null
if [[ "$1" == copy && -n "${SKOPEO_COPY_FAIL:-}" ]]; then
  echo "$SKOPEO_COPY_FAIL" >&2
  exit 1
fi
exit 0
"""


def versions() -> dict[str, str]:
    """operator-versions.env, resolved the way the scripts source it."""
    env_file = INFRA / "operator-versions.env"
    names = sorted(set(re.findall(r"^([A-Z0-9_]+)=", env_file.read_text(), re.M)))
    script = f'source "{env_file}"\n' + "".join(
        f'echo "{name}=${{{name}}}"\n' for name in names
    )
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


V = versions()


def ship_tags() -> dict[str, str]:
    """Each operator-images.manifest image's ship tag, from _manifest-lib.sh."""
    script = (
        f'source "{INFRA / "operator-versions.env"}"\n'
        f'source "{SCRIPTS / "_manifest-lib.sh"}"\n'
        'for n in "${ALL_IMAGE_NAMES[@]}"; do echo "$n=$(image_ship_tag "$n")"; done\n'
    )
    out = subprocess.run(  # nosec B603 B607
        ["bash", "-c", script], capture_output=True, text=True, check=True
    ).stdout
    return dict(line.split("=", 1) for line in out.splitlines())


SHIP = ship_tags()


def chart_file(name: str) -> str:
    return f"{name}-{V[CHART_VERSIONS[name]]}.tgz"


def make_tgz(path: Path, files: dict[str, bytes]) -> None:
    src = path.parent / f"{path.name}.src"
    for rel, content in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(content)
    with tarfile.open(path, "w:gz") as tar:
        for child in src.iterdir():
            tar.add(child, arcname=child.name)
    shutil.rmtree(src)


def site_file(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / "site" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def make_charts_dir(tmp_path: Path) -> Path:
    """The operators bundle's charts/: one <chart>-<version>.tgz per chart."""
    charts = tmp_path / "operators" / "charts"
    charts.mkdir(parents=True)
    for name in CHART_VERSIONS:
        files = {f"{name}/Chart.yaml": f"name: {name}\n".encode()}
        if name in CRD_CHARTS:
            files[f"{name}/crds/crds.yaml"] = b"kind: CustomResourceDefinition\n"
        if name == "gateway-helm":
            crds = f"{name}/charts/crds/crds"
            crd = b"kind: CustomResourceDefinition\n"
            files[f"{crds}/gatewayapi-crds.yaml"] = crd
            files[f"{crds}/generated/envoyproxies.yaml"] = crd
        make_tgz(charts / chart_file(name), files)
    return charts


GLOBAL_YAML = (
    f"global:\n  imageRegistry: {PREFIX}\n  imagePullSecrets:\n    - name: {SECRET}\n"
)


def site_values(
    tmp_path: Path, fangorn: str, global_yaml: str = GLOBAL_YAML
) -> list[str]:
    """`--values` as a cluster of your own passes them: components.yaml, then
    site/global.yaml (the registry and pull secret), then the chart's own file."""
    shared = site_file(tmp_path, "global.yaml", global_yaml)
    own = site_file(tmp_path, "fangorn.values.yaml", fangorn)
    return ["--values", str(COMPONENTS), "--values", str(shared), "--values", str(own)]


def lite_values(tmp_path: Path) -> list[str]:
    return site_values(tmp_path, "gateway:\n  hostname: x\n")


def full_values(tmp_path: Path) -> list[str]:
    return site_values(
        tmp_path,
        "features:\n  mlops: {enabled: true}\n  streaming: {enabled: true}\n"
        "flinkStreaming:\n  enabled: true\nsparkCompaction:\n  enabled: true\n",
    )


def bin_dir(tmp_path: Path, helm: str = HELM) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in {
        "helm": helm,
        "aws": AWS,
        "npx": RECORD,
        "sleep": "#!/usr/bin/env bash\nexit 0\n",
        "docker": RECORD,
        "skopeo": SKOPEO,
        "curl": CURL,
    }.items():
        (bindir / name).write_text(body)
        (bindir / name).chmod(0o755)
    install_fake_kubectl(bindir, fallthrough=KUBECTL.split("\n", 1)[1])
    return bindir


# The two sides of each shell pipe the script runs, left then right. Both start
# at once, so either may log first.
PIPES = (
    ("aws ecr get-login-password", "helm registry login"),
    ("helm template ", "kubectl apply --server-side --force-conflicts -f -"),
)


def pipe_order(calls: list[str]) -> list[str]:
    """`calls` with the left side of each pipe before its right side."""
    out = list(calls)
    for i in range(len(out) - 1):
        for left, right in PIPES:
            if out[i].startswith(right) and out[i + 1].startswith(left):
                out[i], out[i + 1] = out[i + 1], out[i]
    return out


def run_install_operators(
    tmp_path: Path,
    *args: str,
    env: dict[str, str],
    script: Path = SCRIPT,
    helm: str = HELM,
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the script; the process and its recorded calls, paths normalised.

    mktemp directories read as `<tmp>`, paths under tmp_path as `<t>`, and each
    pipe's two calls in pipe order.
    """
    bindir = bin_dir(tmp_path, helm)
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(script), *args],
        input="",
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bindir}:{SYSTEM_PATH}",
            "HOME": str(tmp_path),
            "CALLS": str(calls),
            "KUBECONFIG": "/nonexistent/kubeconfig",
            "KEYCLOAK_RELEASE": V["KEYCLOAK_OPERATOR_VERSION"],
            "EXTERNAL_DNS_ARGS": (
                f"--annotation-prefix={V['EXTERNAL_DNS_ANNOTATION_PREFIX']} "
                f"--txt-prefix={V['EXTERNAL_DNS_TXT_PREFIX']} --zone-id-filter=Z1"
            ),
            **env,
        },
        timeout=120,
    )
    temp = re.compile(r"/\S*/tmp\.[A-Za-z0-9]+")
    lines = [
        temp.sub("<tmp>", line).replace(str(tmp_path), "<t>")
        for line in calls.read_text().splitlines()
    ]
    return result, pipe_order(lines)


def ok(tmp_path: Path, *args: str, env: dict[str, str]) -> list[str]:
    result, calls = run_install_operators(tmp_path, *args, env=env)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr
    return calls


AWS_ENV = {
    "TARGET": "integ",
    "AWS_DEFAULT_REGION": "us-west-2",
    "AWS_ACCOUNT": ACCOUNT,
    "FANGORN_SKIP_CONFIG": "true",
    "FANGORN_EDGE": json.dumps({
        "dnsMode": "route53",
        "hostname": "x.example.com",
        "hostedZoneId": "Z1",
    }),
}
LOCAL_ENV = {"MODE": "local", "FANGORN_SKIP_CONFIG": "true"}
CUSTOMER_ENV = {"MODE": "local"}


def installs(calls: list[str]) -> dict[str, list[str]]:
    """Each `helm upgrade --install`, by release: the chart, then the rest."""
    found = {}
    for call in calls:
        words = call.split()
        if words[:3] == ["helm", "upgrade", "--install"]:
            found[words[3]] = words[4:]
    return found


def set_values(args: list[str]) -> dict[str, str]:
    values = {}
    for flag, pair in zip(args, args[1:], strict=False):
        if flag in ("--set", "--set-string"):
            key, _, value = pair.partition("=")
            values[key] = value
    return values


def images(values: dict[str, str]) -> dict[str, str]:
    """The image each `--set` names, by key: tagged when the values give a tag.

    A full reference carries its own tag, a repository takes its sibling `tag`,
    and spark-operator (like the fork's Valkey, Grafana and Fluent Operators)
    splits its image into `registry` and `repository`.
    """
    found = {}
    for key, value in values.items():
        if key.endswith(("image", "Image")):
            stem = key.removesuffix("image") if key.endswith("image") else None
        elif key.endswith(("image.repository", "Image.repository")):
            stem = key.removesuffix("repository")
            if f"{stem}registry" in values:
                value = f"{values[f'{stem}registry']}/{value}"
        else:
            continue
        tag = values.get(f"{stem}tag") if stem is not None else None
        found[key] = f"{value}:{tag}" if tag else value
    return found


def is_tagged(image: str) -> bool:
    return ":" in image.rsplit("/", 1)[-1]
