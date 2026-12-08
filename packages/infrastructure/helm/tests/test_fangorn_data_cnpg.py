"""The local platform Postgres is a CloudNativePG Cluster (helm/fangorn-data).

Run with:
    uv run pytest packages/infrastructure/helm/tests/test_fangorn_data_cnpg.py

The chart (formerly fangorn-dev) used to run a hand-rolled postgres Deployment.
It now renders a ``postgresql.cnpg.io/v1`` Cluster plus a ``<release>-postgresql``
alias Service, and every consumer is meant to be unable to tell the difference:
the four DSN Secrets the fangorn chart's db-init and services read must render
exactly as they did before the move, under the fangorn-data release's hostname.
Those expectations are written out literally so a drift in host, keys or
search_path fails here rather than as a connection error in a live cluster.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest
import yaml

_CHART = Path(__file__).resolve().parents[1] / "fangorn-data"
_LOCAL_VALUES = _CHART.parents[1] / "clusters" / "local" / "values.yaml"
_IMAGE = "ghcr.io/cloudnative-pg/postgresql:17.11-minimal-trixie"
# The chart's other required image (its ValkeyCluster); not under test here.
_VALKEY_IMAGE = "valkey.image=docker.io/valkey/valkey:9.0.6-alpine"

# The DSN Secrets as the pre-CNPG chart rendered them with its default values,
# with the host renamed with the release (fangorn-dev -> fangorn-data).
_PG = "fangorn-data-postgresql:5432/fangorn"
_BASE_DSN_SECRETS = {
    "fangorn-db-superuser": {
        "POSTGRES_DSN": f"postgresql://postgres:postgres@{_PG}",
    },
    "warden-db-credentials": {
        "username": "warden_user",
        "password": "warden_pass",  # pragma: allowlist secret
        "POSTGRES_DSN": (
            f"postgresql://warden_user:warden_pass@{_PG}?options=-csearch_path%3Dwarden"
        ),
    },
    "xylem-db-credentials": {
        "username": "xylem_user",
        "password": "xylem_pass",  # pragma: allowlist secret
        "POSTGRES_DSN": (
            f"postgresql://xylem_user:xylem_pass@{_PG}?options=-csearch_path%3Dxylem"
        ),
    },
    "entmoot-db-credentials": {
        "username": "entmoot_user",
        "password": "entmoot_pass",  # pragma: allowlist secret
        "POSTGRES_DSN": (
            f"postgresql://entmoot_user:entmoot_pass@{_PG}"
            "?options=-csearch_path%3Dentmoot"
        ),
    },
}


def _render(*set_args: str) -> subprocess.CompletedProcess[str]:
    cmd = [
        "helm",
        "template",
        "fangorn-data",
        str(_CHART),
        "--namespace",
        "fangorn-platform",
        "--set",
        _VALKEY_IMAGE,
    ]
    for arg in set_args:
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
        pins = (_CHART.parents[1] / "operator-versions.env").read_text()
        pin = next(
            line.split("=", 1)[1].split()[0]
            for line in pins.splitlines()
            if line.startswith("CNPG_POSTGRES_IMAGE_VERSION=")
        )
        sets = [
            _VALKEY_IMAGE,
            *([f"global.imageRegistry={registry}"] if registry else []),
        ]
        result = _render(*sets)
        assert result.returncode == 0, result.stderr
        (cluster,) = [
            d for d in yaml.safe_load_all(result.stdout) if d and d["kind"] == "Cluster"
        ]
        assert cluster["spec"]["imageName"] == (
            f"{prefix}/cloudnative-pg/postgresql:{pin}"
        )

    def test_an_emptied_tag_still_fails_the_render(self):
        result = _render(_VALKEY_IMAGE, "postgresql.image.tag=")
        assert result.returncode != 0
        assert "postgresql.image.tag is required" in result.stderr


class TestTheCluster:
    def test_its_name_comes_from_values_not_the_release(self):
        cluster = _one(
            _docs(f"postgresql.imageName={_IMAGE}", "postgresql.clusterName=other"),
            "Cluster",
        )
        assert cluster["metadata"]["name"] == "other"

    def test_the_default_name(self, cluster):
        assert cluster["metadata"]["name"] == "fangorn-pg"

    def test_single_instance_without_a_pdb(self, cluster):
        assert cluster["spec"]["instances"] == 1
        assert cluster["spec"]["enablePDB"] is False

    def test_storage_comes_from_persistence_values(self):
        cluster = _one(
            _docs(
                f"postgresql.imageName={_IMAGE}",
                "postgresql.persistence.size=7Gi",
                "postgresql.persistence.storageClass=fast",
            ),
            "Cluster",
        )
        assert cluster["spec"]["storage"] == {"size": "7Gi", "storageClass": "fast"}

    def test_an_empty_storage_class_is_left_to_the_cluster_default(self, cluster):
        assert cluster["spec"]["storage"] == {"size": "1Gi"}

    def test_init_sql_runs_at_bootstrap(self, docs, cluster):
        initdb = cluster["spec"]["bootstrap"]["initdb"]
        assert initdb["database"] == "fangorn"
        assert initdb["owner"] == "postgres"
        refs = initdb["postInitApplicationSQLRefs"]["configMapRefs"]
        assert refs == [{"name": "fangorn-data-postgres-init", "key": "init.sql"}]
        configmap = _one(docs, "ConfigMap", "fangorn-data-postgres-init")
        assert "CREATE TABLE IF NOT EXISTS workspaces" in configmap["data"]["init.sql"]

    def test_the_owner_secret_is_basic_auth_for_the_owner(self, docs, cluster):
        name = cluster["spec"]["bootstrap"]["initdb"]["secret"]["name"]
        secret = _one(docs, "Secret", name)
        assert secret["type"] == "kubernetes.io/basic-auth"
        assert secret["stringData"]["username"] == "postgres"

    def test_superuser_access_uses_the_existing_password(self, docs, cluster):
        """db-init connects as the superuser through fangorn-db-superuser."""
        assert cluster["spec"]["enableSuperuserAccess"] is True
        secret = _one(docs, "Secret", cluster["spec"]["superuserSecret"]["name"])
        assert secret["type"] == "kubernetes.io/basic-auth"
        assert secret["stringData"] == {
            "username": "postgres",
            "password": "postgres",  # pragma: allowlist secret
        }

    def test_the_superuser_password_follows_values(self):
        docs = _docs(f"postgresql.imageName={_IMAGE}", "postgresql.auth.password=s3")
        cluster = _one(docs, "Cluster")
        secret = _one(docs, "Secret", cluster["spec"]["superuserSecret"]["name"])
        assert secret["stringData"]["password"] == "s3"  # pragma: allowlist secret

    def test_make_clean_keeps_the_cluster(self, cluster):
        """`helm uninstall` must not take the database (and its PVC) with it."""
        annotations = cluster["metadata"]["annotations"]
        assert annotations["helm.sh/resource-policy"] == "keep"

    def test_the_pods_carry_the_label_the_netpols_select(self, cluster):
        """entmoot-worker, script-scheduler and mlflow egress match on it."""
        labels = cluster["spec"]["inheritedMetadata"]["labels"]
        assert labels["app.kubernetes.io/component"] == "postgresql"

    def test_no_managed_roles_or_databases(self, docs, cluster):
        """Roles and schemas belong to db-init, the path Aurora uses too."""
        assert "managed" not in cluster["spec"]
        assert not [d for d in docs if d["kind"] == "Database"]


class TestTheHandRolledPostgresIsGone:
    def test_no_deployment_or_pvc(self, docs):
        assert not [
            d
            for d in docs
            if d["kind"] in ("Deployment", "PersistentVolumeClaim")
            and "postgres" in d["metadata"]["name"]
        ]


class TestTheAliasService:
    def test_it_selects_the_cnpg_primary(self, docs):
        service = _one(docs, "Service", "fangorn-data-postgresql")
        assert service["spec"]["type"] == "ClusterIP"
        assert service["spec"]["selector"] == {
            "cnpg.io/cluster": "fangorn-pg",
            "cnpg.io/instanceRole": "primary",
        }
        assert [(p["port"], p["targetPort"]) for p in service["spec"]["ports"]] == [
            (5432, 5432)
        ]

    def test_it_is_the_host_the_local_overlay_uses(self, docs):
        overlay = yaml.safe_load(_LOCAL_VALUES.read_text())
        host = overlay["database"]["host"].split(".")[0]
        assert host == "fangorn-data-postgresql"
        _one(docs, "Service", host)

    def test_it_follows_the_cluster_name(self):
        docs = _docs(f"postgresql.imageName={_IMAGE}", "postgresql.clusterName=x")
        service = _one(docs, "Service", "fangorn-data-postgresql")
        assert service["spec"]["selector"]["cnpg.io/cluster"] == "x"


class TestTheDsnSecretsAreUnchanged:
    @pytest.mark.parametrize("name", sorted(_BASE_DSN_SECRETS))
    def test_secret_matches_the_base_render(self, docs, name):
        secret = _one(docs, "Secret", name)
        assert secret["type"] == "Opaque"
        assert secret["stringData"] == _BASE_DSN_SECRETS[name]

    def test_no_dsn_forces_sslmode(self, docs):
        """CNPG serves TLS; libpq's default sslmode=prefer uses it."""
        for name in _BASE_DSN_SECRETS:
            dsn = _one(docs, "Secret", name)["stringData"]["POSTGRES_DSN"]
            assert "sslmode" not in dsn
