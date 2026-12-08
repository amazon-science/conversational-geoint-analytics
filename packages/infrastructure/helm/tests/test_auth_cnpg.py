"""Keycloak's Postgres is a CloudNativePG Cluster (helm/auth).

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_auth_cnpg.py

The chart used to run a hand-rolled postgres Deployment + PVC. It now renders a
``postgresql.cnpg.io/v1`` Cluster, the basic-auth Secret its initdb reads, and a
Service under the old hostname, which the Keycloak CR's ``spec.db.host`` names.

No AWS environment deploys this chart today, but helm-deploy-auth.sh can (an
environment with ``identity.provider: keycloak`` and no external URL), so the
last class drives the script in MODE=aws with a helm that renders instead of
installing — the render must succeed with exactly the flags the script passes,
and every image must come from the mirror.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

from packages.infrastructure.scripts.tests._fake_kubectl import install_fake_kubectl

_INFRA = Path(__file__).resolve().parents[2]
_CHART = _INFRA / "helm" / "auth"
_SCRIPT = _INFRA / "scripts" / "helm-deploy-auth.sh"
_IMAGE = "ghcr.io/cloudnative-pg/postgresql:17.11-minimal-trixie"
# Where Keycloak connected before the move (jdbc:postgresql://<this>/keycloak);
# it must not change.
_KC_DB = {
    "vendor": "postgres",
    "host": "fangorn-auth-postgresql",
    "port": 5432,
    "database": "keycloak",
}
# The other values helm-deploy-auth.sh always sets, required by the chart.
_KEYCLOAK_SETS = (
    "keycloak.image.tag=26.8.1",
    "keycloak.hostname=http://localhost:8080",
)


def _render(*set_args: str) -> subprocess.CompletedProcess[str]:
    cmd = [
        "helm",
        "template",
        "fangorn-auth",
        str(_CHART),
        "--namespace",
        "fangorn-auth",
    ]
    for arg in (*_KEYCLOAK_SETS, *set_args):
        cmd += ["--set", arg]
    return subprocess.run(  # nosec B603 B607
        cmd, capture_output=True, text=True, timeout=60
    )


def _pin(name: str) -> str:
    """A pin from operator-versions.env."""
    for line in (_INFRA / "operator-versions.env").read_text().splitlines():
        if line.startswith(f"{name}="):
            return line.split("=", 1)[1].split()[0]
    raise AssertionError(f"{name} is not pinned")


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


def _keycloak_db(docs: list[dict]) -> dict:
    return _one(docs, "Keycloak", "fangorn-auth-keycloak")["spec"]["db"]


@pytest.fixture(scope="module")
def docs() -> list[dict]:
    return _docs(f"postgresql.imageName={_IMAGE}")


@pytest.fixture(scope="module")
def cluster(docs: list[dict]) -> dict:
    return _one(docs, "Cluster")


class TestTheImage:
    def test_image_name_comes_from_values(self, cluster):
        assert cluster["apiVersion"] == "postgresql.cnpg.io/v1"
        assert cluster["spec"]["imageName"] == _IMAGE

    @pytest.mark.parametrize(
        ("registry", "prefix"),
        [("", "ghcr.io"), ("registry.example.com/fangorn-acme",) * 2],
    )
    def test_without_an_image_it_is_the_pin_under_the_registry(self, registry, prefix):
        """A direct `helm install` from a bundle sets no image: the operand is
        CNPG_POSTGRES_IMAGE_VERSION's copy (held by sync-derived-versions.py)
        under global.imageRegistry, where `install.sh --registry` pushed it."""
        pin = _pin("CNPG_POSTGRES_IMAGE_VERSION")
        sets = (f"global.imageRegistry={registry}",) if registry else ()
        cluster = _one(_docs(*sets), "Cluster")
        assert cluster["spec"]["imageName"] == (
            f"{prefix}/cloudnative-pg/postgresql:{pin}"
        )

    def test_an_emptied_tag_still_fails_the_render(self):
        result = _render("postgresql.image.tag=")
        assert result.returncode != 0
        assert "postgresql.image.tag is required" in result.stderr


class TestTheCluster:
    def test_the_default_name(self, cluster):
        assert cluster["metadata"]["name"] == "fangorn-auth-pg"

    def test_its_name_comes_from_values_not_the_release(self):
        cluster = _one(
            _docs(f"postgresql.imageName={_IMAGE}", "postgresql.clusterName=other"),
            "Cluster",
        )
        assert cluster["metadata"]["name"] == "other"

    def test_single_instance_without_a_pdb(self, cluster):
        assert cluster["spec"]["instances"] == 1
        assert cluster["spec"]["enablePDB"] is False

    def test_storage_comes_from_persistence_values(self):
        cluster = _one(
            _docs(
                f"postgresql.imageName={_IMAGE}",
                "postgresql.persistence.size=3Gi",
                "postgresql.persistence.storageClass=fast",
            ),
            "Cluster",
        )
        assert cluster["spec"]["storage"] == {"size": "3Gi", "storageClass": "fast"}

    def test_an_empty_storage_class_is_left_to_the_cluster_default(self, cluster):
        assert cluster["spec"]["storage"] == {"size": "1Gi"}

    def test_initdb_creates_the_keycloak_database_and_owner(self, cluster):
        initdb = cluster["spec"]["bootstrap"]["initdb"]
        assert initdb["database"] == "keycloak"
        assert initdb["owner"] == "keycloak"

    def test_no_superuser_access(self, cluster):
        """Keycloak connects as the owner; nothing needs the superuser."""
        assert cluster["spec"]["enableSuperuserAccess"] is False
        assert "superuserSecret" not in cluster["spec"]

    def test_make_clean_keeps_the_cluster(self, cluster):
        """`helm uninstall` must not take Keycloak's database with it."""
        annotations = cluster["metadata"]["annotations"]
        assert annotations["helm.sh/resource-policy"] == "keep"

    def test_the_chart_sets_no_postgres_security_context(self, cluster):
        """CNPG runs Postgres as UID 26 with its own securityContext."""
        spec = cluster["spec"]
        assert "postgresUID" not in spec and "postgresGID" not in spec
        assert "fsGroup" not in yaml.safe_dump(spec)
        assert "capabilities" not in yaml.safe_dump(spec)


class TestTheOwnerSecret:
    def test_it_is_basic_auth_from_the_existing_values(self, docs, cluster):
        name = cluster["spec"]["bootstrap"]["initdb"]["secret"]["name"]
        secret = _one(docs, "Secret", name)
        assert secret["type"] == "kubernetes.io/basic-auth"
        assert secret["stringData"] == {
            "username": "keycloak",
            "password": "keycloak",  # pragma: allowlist secret
        }
        assert secret["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"

    def test_it_follows_values_and_keycloak_uses_the_same(self):
        docs = _docs(
            f"postgresql.imageName={_IMAGE}",
            "postgresql.auth.username=kc",
            "postgresql.auth.password=s3",
        )
        secret = _one(docs, "Secret", "fangorn-auth-postgresql-owner")
        assert secret["stringData"] == {"username": "kc", "password": "s3"}
        assert _one(docs, "Cluster")["spec"]["bootstrap"]["initdb"]["owner"] == "kc"

    def test_keycloak_reads_its_credentials_from_it(self, docs):
        db = _keycloak_db(docs)
        assert db["usernameSecret"] == {
            "name": "fangorn-auth-postgresql-owner",
            "key": "username",
        }
        assert db["passwordSecret"] == {
            "name": "fangorn-auth-postgresql-owner",
            "key": "password",
        }

    def test_there_is_no_superuser_secret(self, docs):
        """enableSuperuserAccess is false, so no Secret carries a superuser."""
        names = [d["metadata"]["name"] for d in docs if d["kind"] == "Secret"]
        assert "fangorn-auth-postgresql-owner" in names
        assert not [n for n in names if "superuser" in n]


class TestTheHandRolledPostgresIsGone:
    def test_no_postgres_deployment_or_pvc(self, docs):
        assert not [
            d
            for d in docs
            if d["kind"] in ("Deployment", "StatefulSet", "PersistentVolumeClaim")
            and "postgres" in d["metadata"]["name"]
        ]


class TestTheAliasService:
    def test_it_selects_the_cnpg_primary(self, docs):
        service = _one(docs, "Service", "fangorn-auth-postgresql")
        assert service["spec"]["type"] == "ClusterIP"
        assert service["spec"]["selector"] == {
            "cnpg.io/cluster": "fangorn-auth-pg",
            "cnpg.io/instanceRole": "primary",
        }
        assert [(p["port"], p["targetPort"]) for p in service["spec"]["ports"]] == [
            (5432, 5432)
        ]

    def test_it_follows_the_cluster_name(self):
        docs = _docs(f"postgresql.imageName={_IMAGE}", "postgresql.clusterName=x")
        service = _one(docs, "Service", "fangorn-auth-postgresql")
        assert service["spec"]["selector"]["cnpg.io/cluster"] == "x"

    def test_keycloak_connects_where_it_did(self, docs):
        db = _keycloak_db(docs)
        assert {k: db[k] for k in _KC_DB} == _KC_DB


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

_ECR = "123456789012.dkr.ecr.us-west-2.amazonaws.com/fangorn-review1"


@pytest.fixture(scope="module")
def aws_docs(tmp_path_factory) -> list[dict]:
    """The chart as helm-deploy-auth.sh MODE=aws would install it."""
    real_helm = shutil.which("helm")
    assert real_helm, "helm is not on PATH"
    tmp = tmp_path_factory.mktemp("auth-aws")
    bindir = tmp / "bin"
    bindir.mkdir()
    install_fake_kubectl(bindir)
    (bindir / "helm").write_text(_RENDERING_HELM)
    (bindir / "aws").write_text(_AWS_STUB)
    for name in ("helm", "aws"):
        (bindir / name).chmod(0o755)
    out = tmp / "render.yaml"
    result = subprocess.run(  # nosec B603 B607
        ["bash", str(_SCRIPT)],
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
            "HOME": str(tmp),
            "REAL_HELM": real_helm,
            "RENDER_OUT": str(out),
            "MODE": "aws",
            "TARGET": "review1",
            "AWS_DEFAULT_REGION": "us-west-2",
            "AWS_ACCOUNT": "123456789012",
            "FANGORN_SKIP_CONFIG": "true",
            "FANGORN_DOMAIN_NAME": "review1.example.com",
            # On AWS the script refuses the chart's dev credentials.
            "FANGORN_AUTH_KEYCLOAK_ADMIN_USER": "ops-admin",
            "FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD": "aws-admin-pw",  # pragma: allowlist secret
            "FANGORN_AUTH_POSTGRES_PASSWORD": "aws-db-pw",  # pragma: allowlist secret
            "FANGORN_AUTH_UI_CLIENT_SECRET": "aws-ui-secret",  # pragma: allowlist secret
            "FANGORN_AUTH_API_CLIENT_SECRET": "aws-api-secret",  # pragma: allowlist secret
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return [d for d in yaml.safe_load_all(out.read_text()) if d]


class TestTheAwsRender:
    def test_it_renders_the_cluster(self, aws_docs):
        cluster = _one(aws_docs, "Cluster", "fangorn-auth-pg")
        assert cluster["spec"]["imageName"].startswith(
            f"{_ECR}/cloudnative-pg/postgresql:"
        )

    def test_every_image_comes_from_the_mirror(self, aws_docs):
        images = [
            _one(aws_docs, "Keycloak")["spec"]["image"],
            _one(aws_docs, "Cluster")["spec"]["imageName"],
        ]
        assert all(image.startswith(f"{_ECR}/") for image in images), images

    def test_keycloak_connects_where_it_did(self, aws_docs):
        db = _keycloak_db(aws_docs)
        assert {k: db[k] for k in _KC_DB} == _KC_DB
