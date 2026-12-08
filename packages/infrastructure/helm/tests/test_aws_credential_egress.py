"""NetworkPolicy egress must let AWS-signing pods reach their credential endpoint.

Rendered against the real AWS cluster overlays, because the bug these guard
against only exists there: under EKS Pod Identity a pod fetches credentials over
plain HTTP from link-local 169.254.170.23 before it can sign anything. An egress
policy that allows 443 but not that fetch blackholes it, and botocore reports a
connect timeout rather than a denial — so on a cluster that actually enforces
NetworkPolicies the pod dies with a network error that reads like an outage.

Live symptom this came from: the ``fangorn-mlflow`` policy allowed 443 and
in-cluster Postgres only, so on review8 (where enforcement is on) the
``db-upgrade`` init container crash-looped on CredentialRetrievalError and
``helm --wait`` burned the deploy job's 30-minute timeout on every attempt.
"""

from __future__ import annotations

import subprocess  # nosec B404

import pytest
import yaml
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    CHART_PATH,
    CLUSTERS_DIR,
    render_aws_env,
)

POD_IDENTITY_CIDR = "169.254.170.23/32"
IMDS_CIDR = "169.254.169.254/32"

AWS_ENVS = sorted(AWS_ENV_VALUES_FILES)


def _netpols(manifests: list[dict]) -> list[dict]:
    return [d for d in manifests if d.get("kind") == "NetworkPolicy"]


def _name(netpol: dict) -> str:
    return netpol.get("metadata", {}).get("name", "<unnamed>")


def _allows(netpol: dict, port: int, cidr: str | None = None) -> bool:
    """Whether the policy has an egress rule reaching `port` (optionally at `cidr`)."""
    for rule in netpol.get("spec", {}).get("egress", []):
        if not any(p.get("port") == port for p in rule.get("ports", [])):
            continue
        if cidr is None:
            return True
        peers = rule.get("to") or []
        if any(peer.get("ipBlock", {}).get("cidr") == cidr for peer in peers):
            return True
    return False


def _reaches_aws_api(netpol: dict) -> bool:
    """Egress to 443 with no peer restriction — i.e. out to AWS service endpoints."""
    for rule in netpol.get("spec", {}).get("egress", []):
        if any(p.get("port") == 443 for p in rule.get("ports", [])) and not rule.get(
            "to"
        ):
            return True
    return False


def _opens_postgres(netpol: dict, port: int) -> bool:
    return _allows(netpol, port)


@pytest.fixture(scope="module", params=AWS_ENVS)
def aws_env(request) -> tuple[str, list[dict]]:
    return request.param, render_aws_env(request.param)


class TestAwsCredentialEgress:
    def test_policies_that_reach_aws_can_also_authenticate(self, aws_env):
        """A policy that can call an AWS API must be able to fetch credentials.

        Derived rather than a hardcoded component list, so a NetworkPolicy added
        later is covered the day it lands.
        """
        env, manifests = aws_env
        offenders = [
            _name(np)
            for np in _netpols(manifests)
            if _reaches_aws_api(np) and not _allows(np, 80, POD_IDENTITY_CIDR)
        ]
        assert not offenders, (
            f"{env}: {offenders} allow egress to AWS APIs on 443 but cannot reach "
            f"the Pod Identity credential endpoint ({POD_IDENTITY_CIDR}:80), so every "
            f"signed call fails with a connect timeout. Include "
            f'`{{{{- include "fangorn.awsCredentialEgress" . | nindent 4 }}}}`.'
        )

    def test_policies_that_open_postgres_can_mint_an_iam_token(self, aws_env):
        """Under IAM database auth a token is minted per connection, from the
        same credential endpoint — so DB egress without it is equally dead."""
        env, manifests = aws_env
        port = 5432
        offenders = [
            _name(np)
            for np in _netpols(manifests)
            if _opens_postgres(np, port) and not _allows(np, 80, POD_IDENTITY_CIDR)
        ]
        assert not offenders, (
            f"{env}: {offenders} allow Postgres egress but cannot reach "
            f"{POD_IDENTITY_CIDR}:80 to mint an RDS IAM auth token, so every "
            f"connection attempt times out."
        )

    def test_credential_egress_covers_instance_metadata_too(self, aws_env):
        """Pod Identity is the deployed mechanism, but the instance-role path
        must keep working for clusters that have not migrated."""
        env, manifests = aws_env
        covered = [
            np for np in _netpols(manifests) if _allows(np, 80, POD_IDENTITY_CIDR)
        ]
        assert covered, f"{env}: no NetworkPolicy allows the credential endpoint"
        missing = [np for np in covered if not _allows(np, 80, IMDS_CIDR)]
        assert not missing, (
            f"{env}: {[_name(np) for np in missing]} allow Pod Identity but dropped "
            f"IMDS ({IMDS_CIDR}) — both belong in the shared helper."
        )


def _render_with_managed_db(cluster: str = "review") -> list[dict]:
    """Render a cluster overlay with a managed database host supplied.

    The AWS overlays take `database.host` from `${DB_PROXY_ENDPOINT}`, which only
    exists in SSM at deploy time, so `render_aws_env` leaves it blank and the
    managed-database branch of every policy stays unrendered. Supplying it here
    is what makes those branches observable.
    """
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(CHART_PATH),
            "-f",
            str(CLUSTERS_DIR / cluster / "values.yaml"),
            "--set",
            "database.host=fangorn-db-proxy.proxy-test.us-west-2.rds.amazonaws.com",
            "--namespace",
            "fangorn-platform",
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"{cluster} render failed:\n{result.stderr}"
    return [d for d in yaml.safe_load_all(result.stdout) if d]


class TestManagedDatabaseEgress:
    """A policy that reaches in-cluster Postgres must also reach the managed one.

    In every AWS env the database is RDS behind a proxy endpoint, outside the
    cluster, so a `podSelector` on the postgresql component matches nothing. A
    policy with only that rule blackholes the connection and the client dies on
    a connect timeout, which reads like an outage rather than a policy denial.

    This is what took the entmoot-worker down on review8: chat is executed by the
    worker, and it was crash-looping in `asyncpg.create_pool` on exactly this,
    so the chat-streaming UI E2E tests failed with the platform otherwise green.
    Derived from the render rather than a component list, so the next policy to
    open a Postgres rule is covered when it lands.
    """

    def test_every_postgres_policy_reaches_the_managed_database(self):
        manifests = _render_with_managed_db()
        port = 5432
        offenders = []
        for np in _netpols(manifests):
            in_cluster = any(
                any(p.get("port") == port for p in rule.get("ports", []))
                and any(
                    peer
                    .get("podSelector", {})
                    .get("matchLabels", {})
                    .get("app.kubernetes.io/component")
                    == "postgresql"
                    for peer in (rule.get("to") or [])
                )
                for rule in np.get("spec", {}).get("egress", [])
            )
            if in_cluster and not _allows(np, port, "0.0.0.0/0"):
                offenders.append(_name(np))
        assert not offenders, (
            f"{offenders} can reach in-cluster Postgres but not the managed "
            f"database at database.host, so on an AWS env the connection times "
            f"out. Add the `{{{{- if .Values.database.host }}}}` rule the "
            f"script-scheduler, grant-reaper and mlflow policies carry."
        )


def _mlflow_netpol(*sets: str) -> dict:
    """Render templates/mlflow.yaml and return its NetworkPolicy.

    A focused render rather than ``render_aws_env``: the AWS overlays take
    ``database.host`` from ``${DB_PROXY_ENDPOINT}``, which the helper's envsubst
    blanks because the value only exists in SSM at deploy time. So the managed-DB
    branch is only reachable by setting the value here. Mirrors the render in
    test_mlflow_schema_reset_guard.py.
    """
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn",
            str(CHART_PATH),
            "--set",
            "mlops.enabled=true",
            "--show-only",
            "templates/mlflow.yaml",
            *sets,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, f"mlflow render failed:\n{result.stderr}"
    return next(
        d
        for d in yaml.safe_load_all(result.stdout)
        if d and d.get("kind") == "NetworkPolicy"
    )


class TestMlflowManagedDatabaseEgress:
    """MLflow's backend store is managed RDS in every AWS env, reached through
    the proxy endpoint — which sits outside the cluster, so no podSelector can
    match it. This is the rule whose absence wedged review8's deploy."""

    def test_managed_postgres_reachable_when_db_host_is_set(self):
        netpol = _mlflow_netpol("--set", "database.host=db-proxy.rds.amazonaws.com")
        assert _allows(netpol, 5432, "0.0.0.0/0"), (
            "the mlflow NetworkPolicy restricts 5432 egress to in-cluster "
            "postgresql pods, but with database.host set the backend store is the "
            "RDS proxy endpoint. Every fresh mlflow pod then crash-loops in "
            "db-upgrade and `helm --wait` times out. Gate the rule on "
            "`database.host`, as the scheduler and grant-reaper policies do."
        )

    def test_no_open_egress_without_a_managed_host(self):
        """On local dev the store is the in-cluster pod, so the 0.0.0.0/0 rule
        must not render — it would be egress the deployment has no use for."""
        netpol = _mlflow_netpol()
        assert not _allows(netpol, 5432, "0.0.0.0/0"), (
            "mlflow opens 5432 to 0.0.0.0/0 with no database.host — the rule "
            "must stay gated on the managed-database discriminator."
        )

    def test_credential_endpoint_reachable(self):
        """Independent of where the database lives: the db-upgrade init mints an
        IAM token before it can connect at all."""
        netpol = _mlflow_netpol()
        assert _allows(netpol, 80, POD_IDENTITY_CIDR)
