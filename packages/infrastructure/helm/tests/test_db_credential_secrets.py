"""No DB password may reach the cluster under IAM database auth.

With database.iamAuth on (review/integ), NOTHING authenticates with a password:
every service DSN (MLflow's included) is a passwordless plain value, no workload
mounts a database credential secret, and db-init creates none — it logs in as
the master user with an IAM token of its own. With it off, the password topology
must render byte-for-byte as before (DSNs from per-service credential secrets).
"""

import pytest
from helm_test_helpers import helm_template_with_values

DSN_ENV_VARS = {
    "XYLEM_POSTGRES_DSN",
    "WARDEN_DATABASE_URL",
    "ENTMOOT_POSTGRES_DSN",
    "ENTMOOT_SCHEDULER_POSTGRES_DSN",
    "ROOTS_CAPABILITIES_POSTGRES_DSN",
    # MLflow builds its own SQLAlchemy engine from this URL; under IAM auth the
    # `rds_iam` plugin (fangorn.heartwood.db.sqlalchemy_iam) mints its tokens.
    "MLFLOW_BACKEND_STORE_URI",
}

# The Iceberg catalog is a PostgreSQL DSN too (schema `xylem`), consumed by
# xylem, every Roots MCP server and the Spark compaction driver. values.yaml.tpl
# turns icebergStorage on for every AWS environment, so the IAM-auth invariant
# has to hold for these as well — the chart default is off, which is why the
# values below enable it explicitly rather than inherit a vacuous pass.
ICEBERG_URI_SUFFIX = "ICEBERG_CATALOG_URI"
ICEBERG_IAM_SUFFIX = "ICEBERG_IAM_AUTH"


@pytest.fixture(scope="module")
def iam_manifests() -> list[dict]:
    return helm_template_with_values(_values(iam_auth=True))


@pytest.fixture(scope="module")
def password_manifests() -> list[dict]:
    return helm_template_with_values(_values(iam_auth=False))


def _values(*, iam_auth: bool) -> dict:
    values: dict = {
        "database": {
            "host": "proxy.example.internal",
            "directHost": "direct.example.internal",
            "name": "fangorn",
            "sslMode": "require",
            "superuserSecretName": "fangorn-db-credentials",
            "iamAuth": iam_auth,
        },
        "dbInit": {"enabled": True},
        "mlops": {"enabled": True},
        "scriptScheduler": {"enabled": True},
        "objectStorage": {"bucket": "test-bucket", "region": "us-east-1"},
        # Mirror values.yaml.tpl: Iceberg on, catalog DSN from the master secret.
        "icebergStorage": {
            "enabled": True,
            "secretName": "fangorn-db-credentials",
            "secretKey": "POSTGRES_DSN",
        },
        # Spark compaction is a catalog consumer outside any pod template.
        "features": {"streaming": {"enabled": True}},
        "sparkCompaction": {"enabled": True},
        "flinkStreaming": {"enabled": False},
    }
    if iam_auth:
        values["database"]["region"] = "us-east-1"
    return values


def _iter_containers(manifests: list[dict]):
    for doc in manifests:
        spec = (doc.get("spec") or {}).get("template", {}).get("spec") or (
            (doc.get("spec") or {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("spec", {})
        )
        if not spec:
            continue
        for container in spec.get("containers", []) + spec.get("initContainers", []):
            yield doc["metadata"]["name"], container


def _env_entries(manifests: list[dict]):
    for name, container in _iter_containers(manifests):
        for env in container.get("env", []):
            yield name, container["name"], env


def _spark_driver_env(manifests: list[dict]):
    """(app name, envVars, envSecretKeyRefs) for every Spark application driver.

    The Spark operator CRD carries flat env maps rather than a pod template, so
    the container walk above never sees them.
    """
    found = False
    for doc in manifests:
        if doc.get("kind") not in {"SparkApplication", "ScheduledSparkApplication"}:
            continue
        spec = doc["spec"]
        driver = spec.get("template", spec).get("driver", {})
        found = True
        yield (
            doc["metadata"]["name"],
            driver.get("envVars", {}),
            driver.get("envSecretKeyRefs", {}),
        )
    assert found, "no Spark application rendered — streaming values not applied?"


class TestIamAuthTopology:
    def test_service_dsns_are_passwordless_plain_values(self, iam_manifests):
        seen = set()
        for workload, _container, env in _env_entries(iam_manifests):
            if env["name"] not in DSN_ENV_VARS:
                continue
            seen.add(env["name"])
            assert "valueFrom" not in env, (
                f"{workload}: {env['name']} must not come from a secret"
            )
            dsn = env["value"]
            assert dsn.startswith("postgresql://"), f"{workload}: {dsn}"
            user_info = dsn.split("@", 1)[0].removeprefix("postgresql://")
            assert ":" not in user_info, f"{workload}: {env['name']} embeds a password"
        assert seen == DSN_ENV_VARS

    def test_no_workload_mounts_a_db_credential_secret(self, iam_manifests):
        offenders = []
        for workload, container, env in _env_entries(iam_manifests):
            ref = (env.get("valueFrom") or {}).get("secretKeyRef") or {}
            name = ref.get("name", "")
            if name.endswith("db-credentials"):
                offenders.append(f"{workload}/{container}: {env['name']} <- {name}")
        for app, _env_vars, secret_refs in _spark_driver_env(iam_manifests):
            for var, ref in secret_refs.items():
                if ref.get("name", "").endswith("db-credentials"):
                    offenders.append(f"{app}/driver: {var} <- {ref['name']}")
        assert not offenders, offenders

    def test_iceberg_catalog_uris_are_passwordless_with_iam_flag(self, iam_manifests):
        """Every catalog consumer gets a xylem_user DSN plus its IAM flag.

        A consumer with the URI but not the flag would try password auth
        against a proxy that has none; one with neither silently falls back to
        Parquet.
        """
        by_workload: dict[str, dict[str, dict]] = {}
        for workload, _container, env in _env_entries(iam_manifests):
            if env["name"].endswith((ICEBERG_URI_SUFFIX, ICEBERG_IAM_SUFFIX)):
                by_workload.setdefault(workload, {})[env["name"]] = env
        # xylem plus at least one Roots MCP server (the chart's default server
        # set is small without config/components.yaml; every server shares the
        # one helper, so one rendered server pins the code path).
        assert any(w.endswith("xylem") for w in by_workload), by_workload.keys()
        assert any(not w.endswith("xylem") for w in by_workload), by_workload.keys()
        for workload, envs in by_workload.items():
            uri = next(e for n, e in envs.items() if n.endswith(ICEBERG_URI_SUFFIX))
            flag = next(e for n, e in envs.items() if n.endswith(ICEBERG_IAM_SUFFIX))
            assert "valueFrom" not in uri, f"{workload}: catalog URI from a secret"
            assert uri["value"].startswith("postgresql://xylem_user@"), (
                f"{workload}: {uri['value']}"
            )
            assert "sslmode=require" in uri["value"], workload
            assert flag["value"] == "true", workload
        for app, env_vars, _refs in _spark_driver_env(iam_manifests):
            assert env_vars[ICEBERG_URI_SUFFIX].startswith(
                "postgresql://xylem_user@"
            ), app
            assert env_vars[ICEBERG_IAM_SUFFIX] == "true", app

    def test_db_init_creates_no_kubernetes_secret(self, iam_manifests):
        containers = {
            container["name"]
            for workload, container in _iter_containers(iam_manifests)
            if workload.endswith("db-init")
        }
        assert "create-secrets" not in containers
        assert "db-iam-bootstrap" in containers
        script = _db_init_script(iam_manifests, "init")
        assert "kubectl create secret" not in script
        assert "secretsmanager get-secret-value" not in script
        for user in (
            "warden_user",
            "xylem_user",
            "entmoot_user",
            "capabilities_user",
            "mlflow_user",
        ):
            assert f'"{user}"' not in script, user

    def test_db_init_has_no_secrets_rbac(self, iam_manifests):
        # With no Secret to create, the Role that allowed it would be standing
        # permission for nothing.
        rbac = [
            doc["metadata"]["name"]
            for doc in iam_manifests
            if doc.get("kind") in {"Role", "RoleBinding"}
            and doc["metadata"]["name"].endswith("db-init")
        ]
        assert rbac == []

    def test_db_init_admin_dsn_comes_from_the_iam_bootstrap_container(
        self, iam_manifests
    ):
        script = _db_init_script(iam_manifests, "init")
        assert "POSTGRES_SUPERUSER_DSN=$(cat /credentials/admin.url)" in script
        # The bootstrap SQL runs in IAM mode: passwordless roles, no -v
        # <service>_password anywhere.
        assert "-v iam_auth=true" in script
        assert "_password" not in script
        # DATABASE_URL must not gain a second '?' — the admin URL already
        # carries sslmode.
        assert 'export DATABASE_URL="$POSTGRES_SUPERUSER_DSN"' in script
        for _workload, container, env in _env_entries(iam_manifests):
            if container == "init":
                assert env["name"] != "POSTGRES_SUPERUSER_DSN"

    def test_db_init_bootstrap_container_has_no_secret_reference(self, iam_manifests):
        bootstrap = next(
            container
            for workload, container in _iter_containers(iam_manifests)
            if workload.endswith("db-init") and container["name"] == "db-iam-bootstrap"
        )
        env = {entry["name"]: entry.get("value") for entry in bootstrap["env"]}
        assert env["DB_ADMIN_USER"] == "fangorn_admin"
        # db-init has no Secrets Manager access; the deploy converts a new
        # cluster's master user before this runs.
        assert not any("SECRET" in name for name in env)
        assert not any("secretKeyRef" in str(entry) for entry in bootstrap["env"])
        # The DIRECT cluster endpoint: the master user is not registered with
        # the proxy, so a proxy host here is an authentication failure.
        assert env["DB_DIRECT_HOST"] == "direct.example.internal"
        assert env["AWS_DEFAULT_REGION"] == "us-east-1"
        assert bootstrap["command"] == ["python", "/scripts/db_iam_bootstrap.py"]

    def test_no_proxy_dsn_carries_libpq_options(self, iam_manifests):
        # RDS Proxy rejects any connection whose startup packet carries the
        # libpq `options` parameter ("Feature not supported: RDS Proxy
        # currently doesn't support command-line options"), so a DSN pointed at
        # the proxy must not set it. Schemas come from role defaults instead.
        proxy_dsns = [
            (workload, env["value"])
            for workload, _container, env in _env_entries(iam_manifests)
            if "@proxy.example.internal" in str(env.get("value", ""))
        ]
        assert proxy_dsns, "no proxy DSN rendered; the fixture changed"
        offenders = [(w, v) for w, v in proxy_dsns if "options=" in v]
        assert offenders == []

    def test_mlflow_dsn_reaches_the_proxy_with_the_token_plugin(self, iam_manifests):
        # Two consumers — the schema init container and the server — must agree,
        # or one of them authenticates in a way the cluster cannot serve.
        seen = 0
        for workload, _container, env in _env_entries(iam_manifests):
            if env["name"] != "MLFLOW_BACKEND_STORE_URI":
                continue
            seen += 1
            assert env["value"] == (
                "postgresql://mlflow_user@proxy.example.internal:5432/fangorn"
                "?sslmode=require&plugin=rds_iam"
            ), workload
            # RDS Proxy refuses the libpq `options` startup parameter; the
            # schema comes from mlflow_user's role default search_path.
            assert "options=" not in env["value"], workload
        assert seen == 2

    def test_iam_auth_renders_without_any_master_secret_value(self):
        values = _values(iam_auth=True)
        assert "masterSecretArn" not in values["database"]
        db_init_docs = [
            doc
            for doc in helm_template_with_values(values)
            if doc and "db-i" in doc["metadata"]["name"]
        ]
        assert db_init_docs, "no db-init resources rendered; the fixture changed"
        assert "secretsmanager" not in str(db_init_docs).lower()


class TestPasswordTopology:
    def test_service_dsns_come_from_credential_secrets(self, password_manifests):
        seen = set()
        for workload, _container, env in _env_entries(password_manifests):
            if env["name"] not in DSN_ENV_VARS:
                continue
            seen.add(env["name"])
            ref = (env.get("valueFrom") or {}).get("secretKeyRef") or {}
            assert ref.get("key") == "POSTGRES_DSN", (
                f"{workload}: {env['name']} must come from a credential secret"
            )
        assert seen == DSN_ENV_VARS

    def test_iceberg_catalog_uris_come_from_the_iceberg_secret(
        self, password_manifests
    ):
        seen = 0
        for workload, _container, env in _env_entries(password_manifests):
            if env["name"].endswith(ICEBERG_IAM_SUFFIX):
                pytest.fail(f"{workload}: IAM flag rendered in the password topology")
            if not env["name"].endswith(ICEBERG_URI_SUFFIX):
                continue
            seen += 1
            ref = env["valueFrom"]["secretKeyRef"]
            assert (ref["name"], ref["key"]) == (
                "fangorn-db-credentials",
                "POSTGRES_DSN",
            )
        assert seen > 1
        for app, env_vars, refs in _spark_driver_env(password_manifests):
            assert ICEBERG_IAM_SUFFIX not in env_vars, app
            assert refs[ICEBERG_URI_SUFFIX]["name"] == "fangorn-db-credentials", app

    def test_db_init_generates_k8s_secrets(self, password_manifests):
        script = _db_init_script(password_manifests, "create-secrets")
        assert 'create_or_update_secret "warden-db-credentials" "warden_user"' in script
        assert "db_iam_bootstrap" not in script

    def test_db_init_keeps_its_secrets_rbac(self, password_manifests):
        rbac = {
            (doc["kind"], doc["metadata"].get("namespace"))
            for doc in password_manifests
            if doc.get("kind") in {"Role", "RoleBinding"}
            and doc["metadata"]["name"].endswith("db-init")
        }
        assert ("Role", None) in rbac
        assert ("RoleBinding", None) in rbac

    def test_mlflow_dsn_comes_from_its_credential_secret(self, password_manifests):
        seen = 0
        for _workload, _container, env in _env_entries(password_manifests):
            if env["name"] != "MLFLOW_BACKEND_STORE_URI":
                continue
            seen += 1
            ref = env["valueFrom"]["secretKeyRef"]
            assert (ref["name"], ref["key"]) == (
                "mlflow-db-credentials",
                "POSTGRES_DSN",
            )
        assert seen == 2

    def test_db_init_superuser_dsn_comes_from_k8s_secret(self, password_manifests):
        for _workload, container, env in _env_entries(password_manifests):
            if container == "init" and env["name"] == "POSTGRES_SUPERUSER_DSN":
                ref = env["valueFrom"]["secretKeyRef"]
                assert ref["name"] == "fangorn-db-credentials"
                return
        pytest.fail("db-init init container lost POSTGRES_SUPERUSER_DSN")


def _db_init_script(manifests: list[dict], container_name: str) -> str:
    for workload, container in _iter_containers(manifests):
        if workload.endswith("db-init") and container["name"] == container_name:
            return "\n".join(container.get("command", []) + container.get("args", []))
    pytest.fail(f"db-init container {container_name} not found")
