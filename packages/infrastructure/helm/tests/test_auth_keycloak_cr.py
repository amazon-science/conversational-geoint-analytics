"""Keycloak is a Keycloak Operator CR (helm/auth), not a hand-rolled Deployment.

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_auth_keycloak_cr.py

The chart renders a ``k8s.keycloak.org/v2beta1`` Keycloak named
``fangorn-auth-keycloak`` plus the Secrets it reads, and keeps the old
``fangorn-auth-keycloak`` Service as an alias for the operator's pods, so every
consumer URL (port-forward.sh, the platform's identity URL, KEYCLOAK_INTERNAL_URL,
WARDEN_SERVICE_TOKEN_URL) is unchanged. The operator labels its Keycloak pods
``app=keycloak`` and ``app.kubernetes.io/instance=<CR name>`` (confirmed on a live
k3s pod); its realm-import Job pods carry ``app=keycloak-realm-import``, so the
alias never routes to them.

The per-mode values (hostname, proxy headers, Service type, mirrored image) come
from helm-deploy-auth.sh, so the last classes drive the script with a helm that
renders instead of installing.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl
from packages.infrastructure.scripts.tests._install_operators_harness import SHIP

_INFRA = Path(__file__).resolve().parents[2]
_CHART = _INFRA / "helm" / "auth"
_SCRIPT = _INFRA / "scripts" / "helm-deploy-auth.sh"
_REQUIRED = (
    "postgresql.imageName=ghcr.io/cloudnative-pg/postgresql:test",
    "keycloak.image.tag=26.8.1",
    "keycloak.hostname=http://localhost:8080",
)
_NAME = "fangorn-auth-keycloak"
_ECR = "123456789012.dkr.ecr.us-west-2.amazonaws.com/fangorn-review1"

# helm that renders where the script would install: `upgrade --install` becomes
# `helm template` with the same chart and flags (minus the install-only ones).
_RENDERING_HELM = """#!/usr/bin/env bash
if [[ "$1" == upgrade ]]; then
    shift 2
    args=()
    while (($#)); do
        case "$1" in
            --wait|--create-namespace) shift ;;
            --timeout) shift 2 ;;
            *) args+=("$1"); shift ;;
        esac
    done
    exec "$REAL_HELM" template "${args[@]}" > "$RENDER_OUT"
fi
exit 1
"""

_AWS_STUB = """#!/usr/bin/env bash
if [[ "$1 $2" == "ssm get-parameter" && "$*" == */auth/provider* ]]; then
    echo keycloak
    exit 0
fi
exit 254
"""


def _render(*set_args: str, base: tuple[str, ...] = _REQUIRED):
    cmd = ["helm", "template", "fangorn-auth", str(_CHART), "-n", "fangorn-auth"]
    for arg in (*base, *set_args):
        cmd += ["--set", arg]
    return subprocess.run(  # nosec B603 B607
        cmd, capture_output=True, text=True, timeout=60
    )


def _docs(*set_args: str) -> list[dict]:
    result = _render(*set_args)
    assert result.returncode == 0, result.stderr
    return [d for d in yaml.safe_load_all(result.stdout) if d]


def _one(docs: list[dict], kind: str, name: str | None = None) -> dict:
    found = [
        d
        for d in docs
        if d["kind"] == kind and (name is None or d["metadata"]["name"] == name)
    ]
    assert len(found) == 1, f"expected one {kind} {name or ''}, got {len(found)}"
    return found[0]


def _script_render(tmp: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    """Run helm-deploy-auth.sh with helm rendering into tmp/render.yaml."""
    real_helm = shutil.which("helm")
    assert real_helm, "helm is not on PATH"
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    install_fake_kubectl(bindir)
    (bindir / "helm").write_text(_RENDERING_HELM)
    (bindir / "aws").write_text(_AWS_STUB)
    for name in ("helm", "aws"):
        (bindir / name).chmod(0o755)
    return subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp),
            "REAL_HELM": real_helm,
            "RENDER_OUT": str(tmp / "render.yaml"),
            **env,
        },
    )


def _rendered(tmp: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all((tmp / "render.yaml").read_text()) if d]


# helm-deploy-auth.sh on AWS refuses the chart's dev credentials; these stand in
# for the environment-supplied ones.
_AWS_CREDENTIALS = {
    "FANGORN_AUTH_KEYCLOAK_ADMIN_USER": "ops-admin",
    "FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD": "aws-admin-pw",  # pragma: allowlist secret
    "FANGORN_AUTH_POSTGRES_PASSWORD": "aws-db-pw",  # pragma: allowlist secret
    "FANGORN_AUTH_UI_CLIENT_SECRET": "aws-ui-secret",  # pragma: allowlist secret
    "FANGORN_AUTH_API_CLIENT_SECRET": "aws-api-secret",  # pragma: allowlist secret
}
_AWS_ENV = {
    "MODE": "aws",
    "TARGET": "review1",
    "AWS_DEFAULT_REGION": "us-west-2",
    "AWS_ACCOUNT": "123456789012",
    "FANGORN_SKIP_CONFIG": "true",
    **_AWS_CREDENTIALS,
}


@pytest.fixture(scope="module")
def docs() -> list[dict]:
    return _docs()


@pytest.fixture(scope="module")
def keycloak(docs: list[dict]) -> dict:
    return _one(docs, "Keycloak", _NAME)


@pytest.fixture(scope="module")
def local_docs(tmp_path_factory) -> list[dict]:
    tmp = tmp_path_factory.mktemp("auth-local")
    result = _script_render(tmp, {"MODE": "local", "TARGET": "local"})
    assert result.returncode == 0, result.stdout + result.stderr
    return _rendered(tmp)


@pytest.fixture(scope="module")
def aws_docs(tmp_path_factory) -> list[dict]:
    tmp = tmp_path_factory.mktemp("auth-aws")
    result = _script_render(
        tmp, {**_AWS_ENV, "FANGORN_DOMAIN_NAME": "review1.example.com"}
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return _rendered(tmp)


class TestTheCr:
    def test_it_is_a_v2beta1_keycloak(self, keycloak):
        assert keycloak["apiVersion"] == "k8s.keycloak.org/v2beta1"

    def test_one_instance_from_the_stock_image(self, keycloak):
        assert keycloak["spec"]["instances"] == 1
        assert keycloak["spec"]["startOptimized"] is False

    def test_http_on_8080_without_an_operator_ingress(self, keycloak):
        assert keycloak["spec"]["http"] == {"httpEnabled": True, "httpPort": 8080}
        assert keycloak["spec"]["ingress"] == {"enabled": False}

    def test_hostname_is_not_strict(self, keycloak):
        assert keycloak["spec"]["hostname"] == {
            "hostname": "http://localhost:8080",
            "strict": False,
        }

    def test_memory_stays_at_a_gigabyte_or_more(self, keycloak):
        """Production `start` builds on every boot; less than 1Gi OOMs it."""
        limit = keycloak["spec"]["resources"]["limits"]["memory"]
        assert limit.endswith("Gi") and float(limit[:-2]) >= 1, limit

    def test_the_heap_is_set_through_env(self, keycloak):
        env = {e["name"]: e["value"] for e in keycloak["spec"]["env"]}
        assert "-XX:MaxHeapSize=512m" in env["JAVA_OPTS_KC_HEAP"]

    def test_additional_options_pass_through(self):
        cr = _one(
            _docs(
                "keycloak.additionalOptions[0].name=log-level",
                "keycloak.additionalOptions[0].value=debug",
            ),
            "Keycloak",
        )
        assert cr["spec"]["additionalOptions"] == [
            {"name": "log-level", "value": "debug"}
        ]

    def test_no_additional_options_by_default(self, keycloak):
        assert "additionalOptions" not in keycloak["spec"]

    def test_no_proxy_headers_by_default(self, keycloak):
        assert "proxy" not in keycloak["spec"]


class TestRequiredValues:
    def test_an_emptied_image_tag_fails_the_render(self):
        result = _render("keycloak.image.tag=", base=(_REQUIRED[0], _REQUIRED[2]))
        assert result.returncode != 0
        assert "keycloak.image.tag is required" in result.stderr

    def test_without_a_tag_it_is_the_keycloak_pin(self):
        """A direct `helm install` from a bundle sets no tag: the ship tag of
        Fangorn's Keycloak rebuild (held by sync-derived-versions.py), the tag
        install.sh pushed it under, under the registry."""
        result = _render(
            "global.imageRegistry=registry.example.com/fangorn-acme",
            base=(_REQUIRED[0], _REQUIRED[2]),
        )
        assert result.returncode == 0, result.stderr
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        (keycloak,) = [d for d in docs if d["kind"] == "Keycloak"]
        assert keycloak["spec"]["image"] == (
            f"registry.example.com/fangorn-acme/keycloak/keycloak:{SHIP['keycloak']}"
        )

    def test_the_hostname_is_required(self):
        result = _render(base=_REQUIRED[:2])
        assert result.returncode != 0
        assert "keycloak.hostname is required" in result.stderr

    def test_the_chart_default_is_the_pin_not_a_stale_tag(self):
        """The default is KEYCLOAK_VERSION's ship tag, which
        sync-derived-versions.py --check holds equal
        (test_sync_derived_versions.py)."""
        values = yaml.safe_load((_CHART / "values.yaml").read_text())
        assert values["keycloak"]["image"]["tag"] == SHIP["keycloak"]

    def test_the_image_comes_from_values(self, keycloak):
        assert keycloak["spec"]["image"] == "quay.io/keycloak/keycloak:26.8.1"


class TestSecretRefs:
    def test_bootstrap_admin_from_a_basic_auth_secret(self, docs, keycloak):
        name = keycloak["spec"]["bootstrapAdmin"]["user"]["secret"]
        secret = _one(docs, "Secret", name)
        assert secret["type"] == "kubernetes.io/basic-auth"
        assert secret["stringData"] == {
            "username": "admin",
            "password": "admin",  # pragma: allowlist secret
        }

    def test_the_admin_follows_values(self):
        docs = _docs("keycloak.auth.adminUser=root", "keycloak.auth.adminPassword=pw")
        name = _one(docs, "Keycloak")["spec"]["bootstrapAdmin"]["user"]["secret"]
        assert _one(docs, "Secret", name)["stringData"] == {
            "username": "root",
            "password": "pw",  # pragma: allowlist secret
        }

    def test_the_database_credentials_are_the_owner_secret(self, docs, keycloak):
        db = keycloak["spec"]["db"]
        for field, key in (
            ("usernameSecret", "username"),
            ("passwordSecret", "password"),
        ):
            ref = db[field]
            assert ref["key"] == key
            assert key in _one(docs, "Secret", ref["name"])["stringData"]

    def test_no_credential_is_inlined_in_the_cr(self, keycloak):
        text = yaml.safe_dump(keycloak["spec"])
        assert "KC_DB_PASSWORD" not in text and "KC_BOOTSTRAP_ADMIN" not in text


class TestTheAliasService:
    def test_it_keeps_the_old_name_and_selects_the_operator_pods(self, docs):
        service = _one(docs, "Service", _NAME)
        assert service["spec"]["selector"] == {
            "app": "keycloak",
            "app.kubernetes.io/instance": _NAME,
        }
        assert [p["targetPort"] for p in service["spec"]["ports"]] == [8080]

    def test_local_is_a_load_balancer_on_8080(self, local_docs):
        service = _one(local_docs, "Service", _NAME)
        assert service["spec"]["type"] == "LoadBalancer"
        assert [p["port"] for p in service["spec"]["ports"]] == [8080]

    def test_aws_is_a_cluster_ip_on_80(self, aws_docs):
        service = _one(aws_docs, "Service", _NAME)
        assert service["spec"]["type"] == "ClusterIP"
        assert [p["port"] for p in service["spec"]["ports"]] == [80]


class TestNoHandRolledKeycloak:
    def test_no_workload_in_the_chart(self, docs):
        """The operator owns the StatefulSet; the chart renders none."""
        assert not [
            d for d in docs if d["kind"] in ("Deployment", "StatefulSet", "Pod", "Job")
        ]


class TestHostnamePerMode:
    def test_local_issuer_is_localhost_8080(self, local_docs):
        spec = _one(local_docs, "Keycloak")["spec"]
        assert spec["hostname"]["hostname"] == "http://localhost:8080"
        assert "proxy" not in spec

    def test_aws_issuer_is_the_domain_behind_the_gateway(self, aws_docs):
        spec = _one(aws_docs, "Keycloak")["spec"]
        assert spec["hostname"]["hostname"] == "https://review1.example.com"
        assert spec["proxy"] == {"headers": "xforwarded"}

    def test_aws_without_a_domain_fails_closed(self, tmp_path):
        """No usable issuer: a localhost one would reject every real client."""
        result = _script_render(tmp_path, _AWS_ENV)
        assert result.returncode != 0
        assert "FANGORN_DOMAIN_NAME is unset" in result.stderr
        assert not (tmp_path / "render.yaml").exists()

    def test_aws_keycloak_image_comes_from_the_mirror(self, aws_docs):
        image = _one(aws_docs, "Keycloak")["spec"]["image"]
        assert image.startswith(f"{_ECR}/keycloak/keycloak:")

    def test_aws_realm_requires_ssl(self, aws_docs):
        realm = _one(aws_docs, "KeycloakRealmImport")["spec"]["realm"]
        assert realm["sslRequired"] == "external"


class TestAwsCredentials:
    """The environment's credentials, not the chart's dev literals, are rendered."""

    def test_the_bootstrap_admin_is_the_supplied_one(self, aws_docs):
        secret = _one(aws_docs, "Secret", f"{_NAME}-bootstrap-admin")
        assert secret["stringData"] == {
            "username": _AWS_CREDENTIALS["FANGORN_AUTH_KEYCLOAK_ADMIN_USER"],
            "password": _AWS_CREDENTIALS["FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD"],
        }

    def test_the_database_owner_password_is_the_supplied_one(self, aws_docs):
        secret = _one(aws_docs, "Secret", "fangorn-auth-postgresql-owner")
        assert (
            secret["stringData"]["password"]
            == _AWS_CREDENTIALS["FANGORN_AUTH_POSTGRES_PASSWORD"]
        )

    def test_the_realm_client_secrets_are_the_supplied_ones(self, aws_docs):
        secret = _one(aws_docs, "Secret", "fangorn-auth-realm-clients")
        assert secret["stringData"] == {
            "fangorn-ui": _AWS_CREDENTIALS["FANGORN_AUTH_UI_CLIENT_SECRET"],
            "fangorn-api": _AWS_CREDENTIALS["FANGORN_AUTH_API_CLIENT_SECRET"],
        }


class TestTheNotes:
    def test_they_do_not_print_the_admin_password(self):
        """helm prints NOTES.txt on every install — into the deploy log on AWS."""
        notes = (_CHART / "templates" / "NOTES.txt").read_text()
        assert "adminPassword" not in notes
        assert "-bootstrap-admin" in notes, "they should say where the login is"
