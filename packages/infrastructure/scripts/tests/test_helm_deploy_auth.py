"""The auth (Keycloak) chart must actually get deployed — and only when wanted.

`deploy-aws.sh` ran fangorn → observability → gateway and nothing installed the
auth chart, so `identity.provider: keycloak` configured the platform to TRUST a
Keycloak that no phase ever deployed. Locally `make dev-auth` covered it; on AWS
there was no equivalent. helm-deploy-auth.sh closes that, and these tests pin the
three properties that make it safe to run in every environment:

  1. a cognito environment is a clean no-op (it must not deploy Keycloak);
  2. an environment pointing at an externally-run Keycloak is also a no-op
     (deploying ours would shadow theirs);
  3. the AWS path redirects both images at the private mirror — the chart's own
     defaults are quay.io / ghcr.io, which fail with no public egress.

The skip decision is one shared function, ``auth_in_cluster_keycloak`` in
_deploy-common.sh, because install-operators.sh asks the same question before
installing the CloudNativePG operator (Keycloak's database is a CNPG Cluster) on
AWS. Its data source — SSM, through the ``aws`` CLI — is stubbed here, so an AWS
environment's answer is driven without credentials, and a cognito environment is
shown to skip both the chart and the operator.
"""

from __future__ import annotations

import re
import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl
from packages.infrastructure.scripts.tests._script_scan import extract_function

_INFRA_DIR = Path(__file__).resolve().parents[2]
_SCRIPT = _INFRA_DIR / "scripts" / "helm-deploy-auth.sh"
_COMMON = _INFRA_DIR / "scripts" / "_deploy-common.sh"
_INSTALL_OPERATORS = _INFRA_DIR / "scripts" / "install-operators.sh"
_PINS = _INFRA_DIR / "operator-versions.env"
_DEPLOY_AWS = _INFRA_DIR / "scripts" / "deploy-aws.sh"
_MAKEFILE = _INFRA_DIR.parents[1] / "Makefile"

_CLEAN_ENV = {
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
    "HOME": str(Path.home()),
}

# helm records its argv and exits HELM_RC (default 1, standing in for "no
# cluster"); kubectl impersonates a local k3s so MODE=local passes the k3s guard,
# and logs its argv. aws answers `ssm get-parameter` from FAKE_SSM_PROVIDER /
# FAKE_SSM_KEYCLOAK_URL (unset = ParameterNotFound) and records every call.
# Neither the real tools nor the developer's kubeconfig or AWS credentials are
# ever reached.
#
# `helm get manifest` answers from FAKE_HELM_MANIFEST (a file; unset = no such
# release) regardless of HELM_RC, and every `--set-file key=path` is logged with
# the file's content as `set-file key=<content>`, so the values a deploy hands
# the chart are checkable after the script has removed its temporary files.
_HELM_STUB = """#!/usr/bin/env bash
echo "helm $*" >> "$HELM_LOG"
if [[ "$1 $2" == "get manifest" ]]; then
    if [[ -n "${FAKE_HELM_MANIFEST:-}" ]]; then
        cat "$FAKE_HELM_MANIFEST"
        exit 0
    fi
    echo "Error: release: not found" >&2
    exit 1
fi
prev=""
for arg in "$@"; do
    if [[ "$prev" == "--set-file" ]]; then
        echo "set-file ${arg%%=*}=$(cat "${arg#*=}")" >> "$HELM_LOG"
        echo "set-file-path ${arg#*=}" >> "$HELM_LOG"
    fi
    prev="$arg"
done
exit "${HELM_RC:-1}"
"""

_AWS_STUB = """#!/usr/bin/env bash
echo "aws $*" >> "$AWS_LOG"
if [[ "$1 $2" == "ssm get-parameter" ]]; then
    case "$*" in
        */auth/provider*) value="${FAKE_SSM_PROVIDER-}" ;;
        */keycloak/url*) value="${FAKE_SSM_KEYCLOAK_URL-}" ;;
        *) value="" ;;
    esac
    if [[ -n "$value" ]]; then
        echo "$value"
        exit 0
    fi
    echo "An error occurred (ParameterNotFound)" >&2
    exit 254
fi
exit 1
"""

# The env an AWS run needs to get through _deploy-common.sh offline: an explicit
# account (no `aws sts`), and the deployment-config generator (npx) bypassed.
_AWS_ENV = {
    "MODE": "aws",
    "TARGET": "review1",
    "AWS_DEFAULT_REGION": "us-west-2",
    "AWS_ACCOUNT": "123456789012",
    "FANGORN_SKIP_CONFIG": "true",
}
_ECR = "123456789012.dkr.ecr.us-west-2.amazonaws.com"

# The credentials an AWS deploy must supply: env var -> chart value it sets.
# The chart's defaults for these are well-known dev literals, so MODE=aws refuses
# to deploy with any of them missing or left at the default.
_AWS_CREDENTIAL_VARS = {
    "FANGORN_AUTH_KEYCLOAK_ADMIN_USER": "keycloak.auth.adminUser",
    "FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD": "keycloak.auth.adminPassword",
    "FANGORN_AUTH_POSTGRES_PASSWORD": "postgresql.auth.password",
    "FANGORN_AUTH_UI_CLIENT_SECRET": "keycloak.realm.clients.ui.secret",
    "FANGORN_AUTH_API_CLIENT_SECRET": "keycloak.realm.clients.api.secret",
}
_AWS_CREDENTIALS = {
    var: f"env-supplied {key} with $pecial 'chars\""
    for var, key in _AWS_CREDENTIAL_VARS.items()
}
# A keycloak AWS environment with everything it needs to reach `helm upgrade`.
_AWS_KEYCLOAK_ENV = {
    **_AWS_ENV,
    **_AWS_CREDENTIALS,
    "FAKE_SSM_PROVIDER": "keycloak",
    "FANGORN_DOMAIN_NAME": "r1.example.com",
}
_CHART_VALUES = _INFRA_DIR / "helm" / "auth" / "values.yaml"


def _chart_default(key: str) -> str:
    node = yaml.safe_load(_CHART_VALUES.read_text())
    for part in key.split("."):
        node = node[part]
    return node


def _pin(name: str) -> str:
    match = re.search(rf"^{name}=(\S+)$", _PINS.read_text(), re.M)
    assert match, f"{name} is not pinned in operator-versions.env"
    return match.group(1)


@pytest.fixture(autouse=True)
def _stub_tools(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir)
    (bindir / "helm").write_text(_HELM_STUB)
    (bindir / "aws").write_text(_AWS_STUB)
    for name in ("helm", "aws"):
        (bindir / name).chmod(0o755)
    monkeypatch.setitem(_CLEAN_ENV, "PATH", f"{bindir}:{_CLEAN_ENV['PATH']}")
    monkeypatch.setitem(_CLEAN_ENV, "HELM_LOG", str(tmp_path / "helm.log"))
    monkeypatch.setitem(_CLEAN_ENV, "AWS_LOG", str(tmp_path / "aws.log"))
    monkeypatch.setitem(_CLEAN_ENV, "FAKE_KUBE_LOG", str(tmp_path / "kubectl.log"))
    monkeypatch.setitem(_CLEAN_ENV, "HOME", str(tmp_path))
    yield tmp_path / "helm.log"


def _log(tmp_path: Path, tool: str) -> str:
    path = tmp_path / f"{tool}.log"
    return path.read_text() if path.exists() else ""


def _run(env: dict[str, str]) -> subprocess.CompletedProcess:
    full = {**_CLEAN_ENV, **env}
    return subprocess.run(  # nosec B603
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        env=full,
        timeout=120,
    )


class TestSkipConditions:
    def test_cognito_environment_is_a_no_op(self):
        r = _run({"MODE": "local", "TARGET": "local", "AUTH_PROVIDER": "cognito"})
        assert r.returncode == 0, r.stderr
        assert "Skipping auth chart" in r.stdout
        assert "helm upgrade" not in r.stdout

    def test_external_keycloak_is_a_no_op(self):
        """An operator-run Keycloak must not be shadowed by ours."""
        r = _run({
            "MODE": "local",
            "TARGET": "local",
            "AUTH_PROVIDER": "keycloak",
            "KEYCLOAK_URL": "https://sso.corp.example.com",
        })
        assert r.returncode == 0, r.stderr
        assert "external" in r.stdout.lower()

    def test_in_cluster_url_still_deploys(self, _stub_tools):
        """A URL naming our own Service is NOT external — it must not skip.

        Non-vacuous guard on the check above: too broad a match would make the
        script skip the very deploy it exists to perform.
        """
        r = _run({
            "MODE": "local",
            "TARGET": "local",
            "AUTH_PROVIDER": "keycloak",
            "KEYCLOAK_URL": "http://fangorn-auth-keycloak.fangorn-auth:80",
        })
        # The helm stub fails like a missing cluster — but the script must have
        # got past the skip checks and attempted the deploy.
        assert "Skipping auth chart" not in r.stdout
        assert "external" not in r.stdout.lower()
        assert "helm upgrade --install fangorn-auth" in _stub_tools.read_text()


class TestWiring:
    def test_deploy_aws_runs_the_auth_phase(self):
        text = _DEPLOY_AWS.read_text()
        assert "auth:Helm deploy auth" in text, (
            "deploy-aws.sh has no auth phase — a keycloak environment would trust "
            "a Keycloak that nothing deploys"
        )
        assert "helm-deploy-auth.sh" in text

    def test_auth_phase_precedes_fangorn(self):
        """The issuer must exist before the services that validate against it."""
        text = _DEPLOY_AWS.read_text()
        assert text.index('"auth:Helm deploy auth') < text.index(
            '"fangorn:Helm deploy'
        ), "auth phase must run before fangorn"

    def test_make_dev_auth_uses_the_same_script(self):
        """Local and AWS share one code path, so they cannot drift."""
        assert "helm-deploy-auth.sh" in _MAKEFILE.read_text()

    def test_aws_path_redirects_images_to_the_mirror(self):
        text = _SCRIPT.read_text()
        assert "global.imageRegistry" in text, (
            "no registry override — the chart would pull keycloak from quay.io, "
            "which fails in a region with no public egress"
        )
        # Versions must come from the single source, not the chart's stale default.
        assert "KEYCLOAK_VERSION" in text and "CNPG_POSTGRES_IMAGE_VERSION" in text

    def test_the_skip_decision_is_the_shared_gate(self):
        """One decision for the chart and the CNPG operator, so they agree."""
        text = _SCRIPT.read_text()
        assert "if ! auth_in_cluster_keycloak; then" in text
        assert "get_ssm" not in text, "the SSM lookup belongs to the shared gate"
        assert "auth_in_cluster_keycloak()" in _COMMON.read_text()
        # install-operators.sh decides it once, for CNPG and the Keycloak Operator.
        assert (
            'if [[ "$MODE" == "local" ]] || auth_in_cluster_keycloak; then'
            in _INSTALL_OPERATORS.read_text()
        )


class TestPostgresImage:
    """Keycloak's database is a CNPG Cluster whose operand image is from the pin."""

    def test_local_pulls_the_upstream_operand(self, tmp_path):
        _run({"MODE": "local", "TARGET": "local"})
        image = (
            f"ghcr.io/cloudnative-pg/postgresql:{_pin('CNPG_POSTGRES_IMAGE_VERSION')}"
        )
        assert f"--set postgresql.imageName={image}" in _log(tmp_path, "helm")

    def test_aws_pulls_the_operand_from_the_mirror(self, tmp_path):
        r = _run(_AWS_KEYCLOAK_ENV)
        assert "Skipping auth chart" not in r.stdout, r.stdout + r.stderr
        helm = _log(tmp_path, "helm")
        image = (
            f"{_ECR}/fangorn-review1/cloudnative-pg/postgresql:"
            f"{_pin('CNPG_POSTGRES_IMAGE_VERSION')}"
        )
        assert f"--set postgresql.imageName={image}" in helm
        assert f"--set global.imageRegistry={_ECR}/fangorn-review1" in helm
        # The old postgres image keys are gone from the chart; setting them would
        # be dead config.
        assert "postgresql.image." not in helm


class TestWaitForTheCluster:
    """helm --wait does not wait on a CR; the script must wait for the Cluster."""

    _WAIT = (
        "wait --for=condition=Ready cluster/fangorn-auth-pg -n fangorn-auth "
        "--timeout=300s"
    )

    def test_waits_for_the_cluster_after_a_successful_release(self, tmp_path):
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "helm upgrade --install fangorn-auth" in _log(tmp_path, "helm")
        assert self._WAIT in _log(tmp_path, "kubectl")

    def test_a_failed_release_is_not_reported_as_waited(self, tmp_path):
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "1"})
        assert r.returncode == 1
        assert self._WAIT not in _log(tmp_path, "kubectl")

    def test_the_helm_timeout_budgets_for_a_first_initdb(self, tmp_path):
        """Image pull + initdb + Keycloak's 90s readiness delay, behind --wait."""
        _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        timeout = re.search(r"--timeout (\d+)s", _log(tmp_path, "helm"))
        assert timeout and int(timeout.group(1)) >= 600


class TestAwsCognitoSkipsChartAndOperator:
    """The AWS answer comes from SSM: cognito means no Keycloak and no CNPG."""

    def test_aws_cognito_skips_the_chart(self, tmp_path):
        r = _run({**_AWS_ENV, "FAKE_SSM_PROVIDER": "cognito"})
        assert r.returncode == 0, r.stderr
        assert "Skipping auth chart (identity.provider=cognito" in r.stdout
        assert _log(tmp_path, "helm") == ""
        assert "/fangorn/review1/auth/provider" in _log(tmp_path, "aws")

    def test_aws_without_the_parameter_is_cognito(self, tmp_path):
        """An environment predating the toggle publishes nothing: cognito."""
        r = _run(_AWS_ENV)
        assert r.returncode == 0, r.stderr
        assert "identity.provider=cognito" in r.stdout
        assert _log(tmp_path, "helm") == ""

    def test_aws_external_keycloak_skips_the_chart(self, tmp_path):
        r = _run({
            **_AWS_ENV,
            "FAKE_SSM_PROVIDER": "keycloak",
            "FAKE_SSM_KEYCLOAK_URL": "https://sso.corp.example.com",
        })
        assert r.returncode == 0, r.stderr
        assert "external" in r.stdout.lower()
        assert _log(tmp_path, "helm") == ""

    @pytest.mark.parametrize(
        ("provider", "url", "installs"),
        [
            ("cognito", "", False),
            ("", "", False),
            ("keycloak", "https://sso.corp.example.com", False),
            ("keycloak", "", True),
            ("keycloak", "http://fangorn-auth-keycloak.fangorn-auth:80", True),
        ],
    )
    def test_aws_installs_the_operator_only_with_the_chart(
        self, tmp_path, provider, url, installs
    ):
        """install-operators.sh's CNPG section, with the real shared gate."""
        actions = tmp_path / "actions.txt"
        body = (
            "set -euo pipefail\n"
            f'_DEPLOY_COMMON_DIR="{_COMMON.parent}"\n'
            "MODE=aws TARGET=review1\n"
            f"ECR_REGISTRY={_ECR} ECR_HELM=oci://{_ECR}/fangorn-review1-helm\n"
            "CNPG_VERSION=0.29.1 CNPG_OPERATOR_IMAGE_VERSION=1.30.1\n"
            f'IMAGE_PREFIX={_ECR}/fangorn-review1 CHART_SOURCE="$ECR_HELM" PULL_SECRET=""\n'
            + extract_function(_COMMON, "auth_in_cluster_keycloak")
            + "\n"
            + _in_cluster_auth_gate()
            + extract_function(_INSTALL_OPERATORS, "chart_name")
            + "\n"
            + extract_function(_INSTALL_OPERATORS, "chart_url")
            + "\n"
            + f'install_operator() {{ echo "install $*" >> "{actions}"; }}\n'
            + f'kubectl() {{ echo "kubectl $*" >> "{actions}"; }}\n'
            + _cnpg_block()
        )
        env = {**_CLEAN_ENV, "FAKE_SSM_PROVIDER": provider}
        env["FAKE_SSM_KEYCLOAK_URL"] = url
        r = subprocess.run(  # nosec B603 B607
            ["bash", "-c", body], capture_output=True, text=True, env=env, timeout=60
        )
        assert r.returncode == 0, r.stderr
        recorded = actions.read_text() if actions.exists() else ""
        if installs:
            assert f"oci://{_ECR}/fangorn-review1-helm/cloudnative-pg" in recorded
            assert (
                f"image.repository={_ECR}/fangorn-review1/cloudnative-pg/"
                "cloudnative-pg" in recorded
            )
            assert "rollout status deploy/cloudnative-pg" in recorded
        else:
            assert recorded == ""
            assert "Skipping CloudNativePG" in r.stdout


def _in_cluster_auth_gate() -> str:
    """install-operators.sh's one IN_CLUSTER_AUTH decision, as shipped."""
    script = _INSTALL_OPERATORS.read_text()
    start = script.index(
        "# CloudNativePG and the Keycloak Operator: always on MODE=local"
    )
    end = script.index("\nfi\n", start) + len("\nfi\n")
    return script[start:end]


def _cnpg_block() -> str:
    script = _INSTALL_OPERATORS.read_text()
    start = script.index("# 2c. CloudNativePG")
    return script[start : script.index("# 2d. Keycloak Operator", start)]


def _keycloak_operator_block() -> str:
    script = _INSTALL_OPERATORS.read_text()
    start = script.index("# 2d. Keycloak Operator")
    return script[start : script.index("# 2e. Valkey Operator", start)]


class TestKeycloakOperatorGate:
    """install-operators.sh installs the Keycloak Operator exactly when the chart
    will need it: always locally, on AWS only behind the shared gate."""

    def _run(self, tmp_path: Path, mode: str, provider: str, url: str = ""):
        actions = tmp_path / "actions.txt"
        body = (
            "set -euo pipefail\n"
            f'_DEPLOY_COMMON_DIR="{_COMMON.parent}"\n'
            f'SCRIPT_DIR="{tmp_path}"\n'
            f"MODE={mode} TARGET=review1\n"
            'IMAGE_PREFIX="registry.example.com/fangorn-review1" PULL_SECRET="pull"\n'
            + extract_function(_COMMON, "auth_in_cluster_keycloak")
            + "\n"
            + _in_cluster_auth_gate()
            + _keycloak_operator_block()
        )
        # keycloak-operator.sh, stubbed where install-operators.sh calls it; it
        # records the image prefix and pull secret it is handed.
        stub = tmp_path / "keycloak-operator.sh"
        stub.write_text(
            "#!/usr/bin/env bash\n"
            f'echo "operator $*" >> "{actions}"\n'
            f'echo "$IMAGE_PREFIX $PULL_SECRET" > "{tmp_path}/handed.txt"\n'
        )
        stub.chmod(0o755)
        env = {**_CLEAN_ENV, "FAKE_SSM_PROVIDER": provider}
        env["FAKE_SSM_KEYCLOAK_URL"] = url
        if mode == "local" and provider:
            env["AUTH_PROVIDER"] = provider
        r = subprocess.run(  # nosec B603 B607
            ["bash", "-c", body], capture_output=True, text=True, env=env, timeout=60
        )
        assert r.returncode == 0, r.stderr
        return r, actions.read_text() if actions.exists() else ""

    @pytest.mark.parametrize(
        ("provider", "url", "installs"),
        [
            ("cognito", "", False),
            ("", "", False),
            ("keycloak", "https://sso.corp.example.com", False),
            ("keycloak", "", True),
        ],
    )
    def test_aws_follows_the_shared_gate(self, tmp_path, provider, url, installs):
        r, recorded = self._run(tmp_path, "aws", provider, url)
        if installs:
            assert recorded == "operator install\n"
        else:
            assert recorded == ""
            assert "Skipping Keycloak Operator" in r.stdout

    def test_local_always_installs(self, tmp_path):
        """Even a local run that says cognito: the operator is cluster plumbing."""
        _, recorded = self._run(tmp_path, "local", "cognito")
        assert recorded == "operator install\n"

    def test_it_is_handed_the_image_prefix_and_the_pull_secret(self, tmp_path):
        self._run(tmp_path, "local", "")
        handed = (tmp_path / "handed.txt").read_text().split()
        assert handed == ["registry.example.com/fangorn-review1", "pull"]

    def test_it_runs_after_cnpg_and_before_kserve(self):
        script = _INSTALL_OPERATORS.read_text()
        assert (
            script.index("# 2c. CloudNativePG")
            < script.index("# 2d. Keycloak Operator")
            < script.index("# 2e. Valkey Operator")
            < script.index("# 3. KServe")
        )


class TestWaitsForTheOperatorCrs:
    """helm --wait cannot see operator-owned workloads; the script waits on the CRs."""

    _WAITS = (
        "wait --for=condition=Ready cluster/fangorn-auth-pg -n fangorn-auth "
        "--timeout=300s",
        "wait --for=condition=Ready keycloak/fangorn-auth-keycloak -n fangorn-auth "
        "--timeout=600s",
        "wait --for=condition=Done keycloakrealmimport/fangorn -n fangorn-auth "
        "--timeout=600s",
    )

    def test_database_then_keycloak_then_realm(self, tmp_path):
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        lines = _log(tmp_path, "kubectl").splitlines()
        positions = [lines.index(w) for w in self._WAITS]
        assert positions == sorted(positions)

    def test_a_failed_release_waits_on_nothing(self, tmp_path):
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "1"})
        assert r.returncode == 1
        kubectl = _log(tmp_path, "kubectl")
        assert not [w for w in self._WAITS if w in kubectl]

    def test_a_failed_wait_fails_the_deploy(self, tmp_path):
        """A Keycloak that never becomes Ready is a failed deploy, not a pass."""
        fail_on = "keycloak/fangorn-auth-keycloak"
        bindir = tmp_path / "bin"
        install_fake_kubectl(
            bindir,
            fallthrough=f'[[ "$*" == *"{fail_on}"* ]] && exit 1\nexit 0',
        )
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        assert r.returncode == 1
        assert "Auth deploy failed" in r.stderr
        assert self._WAITS[2] not in _log(tmp_path, "kubectl")


class TestHostnameAndProxy:
    def test_local_sets_the_localhost_issuer(self, tmp_path):
        _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        helm = _log(tmp_path, "helm")
        assert "--set keycloak.hostname=http://localhost:8080" in helm
        assert "proxyHeaders" not in helm

    def test_aws_sets_the_domain_and_forwarded_headers(self, tmp_path):
        r = _run({**_AWS_KEYCLOAK_ENV, "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        helm = _log(tmp_path, "helm")
        assert "--set keycloak.hostname=https://r1.example.com" in helm
        assert "--set keycloak.proxyHeaders=xforwarded" in helm

    def test_aws_without_a_domain_refuses(self, tmp_path):
        r = _run({**_AWS_ENV, **_AWS_CREDENTIALS, "FAKE_SSM_PROVIDER": "keycloak"})
        assert r.returncode == 1
        assert "FANGORN_DOMAIN_NAME is unset" in r.stderr
        assert _log(tmp_path, "helm") == ""


class TestSharedGate:
    """auth_in_cluster_keycloak itself, with get_ssm stubbed."""

    def _gate(self, mode: str, ssm: dict[str, str], **env: str):
        cases = "".join(
            f'        "{key}") echo "{value}" ;;\n' for key, value in ssm.items()
        )
        body = (
            "set -euo pipefail\n"
            f"MODE={mode} TARGET=t1\n"
            # The function sources ssm-helpers.sh; point it at an empty dir so the
            # stub below is what answers.
            '_DEPLOY_COMMON_DIR="$(mktemp -d)"; touch "$_DEPLOY_COMMON_DIR/ssm-helpers.sh"\n'
            'get_ssm() {\n    case "$1" in\n' + cases + "        *) return 1 ;;\n"
            "    esac\n}\n"
            + extract_function(_COMMON, "auth_in_cluster_keycloak")
            + "\nif auth_in_cluster_keycloak; then echo yes; else"
            ' echo "no: $AUTH_SKIP_REASON"; fi\n'
        )
        return subprocess.run(  # nosec B603 B607
            ["bash", "-c", body],
            capture_output=True,
            text=True,
            env={**_CLEAN_ENV, **env},
            timeout=30,
        ).stdout.strip()

    def test_local_defaults_to_the_in_cluster_keycloak(self):
        assert self._gate("local", {}) == "yes"

    def test_local_honours_an_explicit_cognito(self):
        assert self._gate("local", {}, AUTH_PROVIDER="cognito").startswith("no:")

    def test_aws_keycloak_without_url_is_in_cluster(self):
        assert self._gate("aws", {"/fangorn/t1/auth/provider": "keycloak"}) == "yes"

    def test_aws_cognito_is_not(self):
        out = self._gate("aws", {"/fangorn/t1/auth/provider": "cognito"})
        assert out == "no: identity.provider=cognito, not keycloak"

    def test_aws_missing_parameter_is_cognito(self):
        assert self._gate("aws", {}).startswith("no: identity.provider=cognito")

    def test_aws_external_url_is_not(self):
        out = self._gate(
            "aws",
            {
                "/fangorn/t1/auth/provider": "keycloak",
                "/fangorn/t1/keycloak/url": "https://sso.example.com",
            },
        )
        assert out.startswith("no: identity.keycloak.url points at an external")

    def test_aws_url_of_our_own_service_is_in_cluster(self):
        out = self._gate(
            "aws",
            {
                "/fangorn/t1/auth/provider": "keycloak",
                "/fangorn/t1/keycloak/url": "http://fangorn-auth-keycloak.fangorn-auth",
            },
        )
        assert out == "yes"

    def test_environment_overrides_ssm(self):
        out = self._gate(
            "aws", {"/fangorn/t1/auth/provider": "cognito"}, AUTH_PROVIDER="keycloak"
        )
        assert out == "yes"


def _set_files(helm_log: str) -> dict[str, str]:
    """The ``--set-file`` values the deploy handed the chart, by chart key."""
    pairs = (
        line.removeprefix("set-file ").split("=", 1)
        for line in helm_log.splitlines()
        if line.startswith("set-file ")
    )
    return dict(pairs)


class TestAwsCredentialsFailClosed:
    """MODE=aws must not deploy Keycloak with the chart's dev credentials.

    The chart defaults its admin login, its database password and the realm's
    client secrets to well-known literals (admin/admin, keycloak, fangorn-*-secret)
    so local dev needs no setup. On AWS nothing else overrides them, so the script
    requires each one from the environment — as it requires FANGORN_DOMAIN_NAME —
    and refuses a value left at the chart default.
    """

    def test_no_credentials_refuses_naming_every_variable(self, tmp_path):
        env = {k: v for k, v in _AWS_KEYCLOAK_ENV.items() if k not in _AWS_CREDENTIALS}
        r = _run(env)
        assert r.returncode == 1
        for var in _AWS_CREDENTIAL_VARS:
            assert var in r.stderr
        assert _log(tmp_path, "helm") == ""

    @pytest.mark.parametrize("missing", sorted(_AWS_CREDENTIAL_VARS))
    def test_any_one_missing_refuses(self, tmp_path, missing):
        env = {k: v for k, v in _AWS_KEYCLOAK_ENV.items() if k != missing}
        r = _run(env)
        assert r.returncode == 1
        assert f"{missing} is unset" in r.stderr
        assert _log(tmp_path, "helm") == ""

    @pytest.mark.parametrize("var", sorted(_AWS_CREDENTIAL_VARS))
    def test_the_chart_default_is_refused(self, tmp_path, var):
        """Supplying the dev literal itself is no better than supplying nothing."""
        default = _chart_default(_AWS_CREDENTIAL_VARS[var])
        r = _run({**_AWS_KEYCLOAK_ENV, var: default})
        assert r.returncode == 1
        assert f"{var} is the chart's default" in r.stderr
        assert default not in r.stderr, "the refusal must not echo the credential"
        assert _log(tmp_path, "helm") == ""

    def test_supplied_credentials_reach_the_chart_verbatim(self, tmp_path):
        r = _run({**_AWS_KEYCLOAK_ENV, "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        assert _set_files(_log(tmp_path, "helm")) == {
            key: _AWS_CREDENTIALS[var] for var, key in _AWS_CREDENTIAL_VARS.items()
        }

    def test_credentials_stay_off_the_command_line(self, tmp_path):
        """--set would put them in the process table and any argv-echoing log."""
        _run({**_AWS_KEYCLOAK_ENV, "HELM_RC": "0"})
        upgrade = next(
            line
            for line in _log(tmp_path, "helm").splitlines()
            if line.startswith("helm upgrade")
        )
        for value in _AWS_CREDENTIALS.values():
            assert value not in upgrade

    def test_the_credential_files_are_removed(self, tmp_path):
        r = _run({**_AWS_KEYCLOAK_ENV, "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        paths = [
            line.removeprefix("set-file-path ")
            for line in _log(tmp_path, "helm").splitlines()
            if line.startswith("set-file-path ")
        ]
        assert len(paths) == len(_AWS_CREDENTIAL_VARS)
        assert not [p for p in paths if Path(p).exists()]

    def test_local_needs_none_and_keeps_the_chart_defaults(self, tmp_path):
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "--set-file" not in _log(tmp_path, "helm")


# What `helm get manifest fangorn-auth` printed for a release from before the
# CloudNativePG move: the hand-rolled postgres kept its data in this PVC, with no
# resource-policy keep, so the next upgrade deletes it.
_LEGACY_MANIFEST = """---
# Source: auth/templates/postgresql.yaml
apiVersion: v1
kind: Service
metadata:
  name: fangorn-auth-postgresql
  labels:
    app.kubernetes.io/component: postgresql
spec:
  ports:
    - port: 5432
---
# Source: auth/templates/postgresql.yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: fangorn-auth-postgresql
  labels:
    app.kubernetes.io/name: auth
    app.kubernetes.io/component: postgresql
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
"""


def _current_manifest() -> str:
    """The current chart's objects, as `helm get manifest` would list them."""
    real_helm = shutil.which("helm")
    assert real_helm, "helm is not on PATH"
    result = subprocess.run(  # nosec B603
        [
            real_helm,
            "template",
            "fangorn-auth",
            str(_INFRA_DIR / "helm" / "auth"),
            "-n",
            "fangorn-auth",
            "--set",
            "postgresql.imageName=ghcr.io/cloudnative-pg/postgresql:test",
            "--set",
            "keycloak.image.tag=26.8.1",
            "--set",
            "keycloak.hostname=http://localhost:8080",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


class TestLegacyPostgresPvcGuard:
    """An upgrade over the pre-CNPG release would delete Keycloak's data silently.

    The old chart's PVC carried no resource-policy keep and the new chart no
    longer lists it, so helm deletes it on the first upgrade while the new CNPG
    Cluster initdbs empty — every runtime user, client and admin edit gone. The
    script stops first unless the operator acknowledges the loss.
    """

    def _with(self, tmp_path: Path, manifest: str, **env: str):
        path = tmp_path / "manifest.yaml"
        path.write_text(manifest)
        return _run({
            "MODE": "local",
            "TARGET": "local",
            "HELM_RC": "0",
            "FAKE_HELM_MANIFEST": str(path),
            **env,
        })

    def test_a_legacy_release_is_refused_before_the_upgrade(self, tmp_path):
        r = self._with(tmp_path, _LEGACY_MANIFEST)
        assert r.returncode == 1
        assert "PersistentVolumeClaim/fangorn-auth-postgresql" in r.stderr
        assert "make clean-all" in r.stderr
        assert "backup" in r.stderr
        assert "FANGORN_AUTH_ACCEPT_DATA_LOSS=true" in r.stderr
        helm = _log(tmp_path, "helm")
        assert "helm get manifest fangorn-auth -n fangorn-auth" in helm
        assert "helm upgrade" not in helm

    def test_the_acknowledgement_lets_it_proceed(self, tmp_path):
        r = self._with(tmp_path, _LEGACY_MANIFEST, FANGORN_AUTH_ACCEPT_DATA_LOSS="true")
        assert r.returncode == 0, r.stdout + r.stderr
        assert "helm upgrade --install fangorn-auth" in _log(tmp_path, "helm")

    @pytest.mark.parametrize("value", ["", "1", "yes", "TRUE", "false"])
    def test_only_an_explicit_true_acknowledges(self, tmp_path, value):
        r = self._with(tmp_path, _LEGACY_MANIFEST, FANGORN_AUTH_ACCEPT_DATA_LOSS=value)
        assert r.returncode == 1
        assert "helm upgrade" not in _log(tmp_path, "helm")

    def test_the_current_chart_is_not_mistaken_for_it(self, tmp_path):
        """Non-vacuous: today's release has a Service of that name, but no PVC."""
        manifest = _current_manifest()
        assert "name: fangorn-auth-postgresql" in manifest
        r = self._with(tmp_path, manifest)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "helm upgrade --install fangorn-auth" in _log(tmp_path, "helm")

    def test_a_pvc_of_another_name_is_not_it(self, tmp_path):
        manifest = _LEGACY_MANIFEST.replace(
            "kind: PersistentVolumeClaim\nmetadata:\n  name: fangorn-auth-postgresql",
            "kind: PersistentVolumeClaim\nmetadata:\n  name: something-else",
        )
        r = self._with(tmp_path, manifest)
        assert r.returncode == 0, r.stdout + r.stderr

    def test_no_release_proceeds(self, tmp_path):
        r = _run({"MODE": "local", "TARGET": "local", "HELM_RC": "0"})
        assert r.returncode == 0, r.stdout + r.stderr
        assert "helm upgrade --install fangorn-auth" in _log(tmp_path, "helm")

    def test_aws_is_guarded_too(self, tmp_path):
        path = tmp_path / "manifest.yaml"
        path.write_text(_LEGACY_MANIFEST)
        r = _run({
            **_AWS_KEYCLOAK_ENV,
            "HELM_RC": "0",
            "FAKE_HELM_MANIFEST": str(path),
        })
        assert r.returncode == 1
        assert "PersistentVolumeClaim/fangorn-auth-postgresql" in r.stderr
        assert "helm upgrade" not in _log(tmp_path, "helm")
