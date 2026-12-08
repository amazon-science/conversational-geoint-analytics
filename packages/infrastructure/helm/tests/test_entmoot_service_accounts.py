"""Render tests for Entmoot workload identity and scope isolation."""

from __future__ import annotations

import copy
import json

import pytest
import yaml
from helm_test_helpers import (
    CHART_PATH,
    TEST_NAMESPACE,
    find_manifest,
    helm_template_with_values,
)


class TestEntmootServiceAccounts:
    """Worker and scheduler receive distinct, least-privilege identities."""

    _BASE = {
        "global": {
            "replicaCount": 1,
            "hostSourcePath": "/app",
            "imagePullPolicy": "Never",
        },
        "database": {
            "host": "postgres",
            "name": "fangorn",
            "superuserSecretName": "db",  # pragma: allowlist secret
        },
        "objectStorage": {"bucket": "bucket"},
        "externalAuth": {
            "provider": "keycloak",
            "keycloak": {
                "url": "http://keycloak",
                "issuerUrl": "http://keycloak",
                "realm": "fangorn",
            },
        },
        "serviceAccount": {
            "name": "fangorn-platform",
            "annotations": {},
        },
        "valkey": {"mode": "off", "url": "redis://valkey:6379"},
        "entmoot": {
            "enabled": True,
            "database": {"secretName": "entmoot-db"},  # pragma: allowlist secret
            "awsCredentials": {
                "enabled": True,
                "secretName": "aws-credentials",  # pragma: allowlist secret
            },  # pragma: allowlist secret
        },
        "xylem": {"enabled": False},
        "warden": {  # pragma: allowlist secret
            "enabled": True,
            "serviceToken": {"enabled": True, "audience": "warden"},
        },
        "dbInit": {"enabled": False},
        "mlops": {"enabled": False, "namespace": "fangorn-mlops"},
        "scriptScheduler": {"enabled": True},
    }

    @pytest.fixture
    def manifests(self) -> list[dict]:
        return helm_template_with_values(self._BASE)

    @staticmethod
    def _pod_spec(manifest: dict) -> dict:
        if manifest["kind"] == "Deployment":
            return manifest["spec"]["template"]["spec"]
        return manifest["spec"]["jobTemplate"]["spec"]["template"]["spec"]

    @staticmethod
    def _env_by_name(manifest: dict) -> dict[str, dict]:
        pod_spec = TestEntmootServiceAccounts._pod_spec(manifest)
        return {item["name"]: item for item in pod_spec["containers"][0]["env"]}

    @staticmethod
    def _projected_audiences(manifest: dict) -> list[str]:
        pod_spec = TestEntmootServiceAccounts._pod_spec(manifest)
        return [
            source["serviceAccountToken"]["audience"]
            for volume in pod_spec.get("volumes", [])
            for source in volume.get("projected", {}).get("sources", [])
            if "serviceAccountToken" in source
        ]

    def test_workloads_use_distinct_service_accounts(
        self, manifests: list[dict]
    ) -> None:
        worker = find_manifest(manifests, "Deployment", "entmoot-worker")
        scheduler = find_manifest(manifests, "CronJob", "script-scheduler")
        worker_account = find_manifest(manifests, "ServiceAccount", "entmoot-worker")
        scheduler_account = find_manifest(
            manifests, "ServiceAccount", "script-scheduler"
        )
        assert worker is not None
        assert scheduler is not None
        assert worker_account is not None
        assert scheduler_account is not None

        worker_name = worker_account["metadata"]["name"]
        scheduler_name = scheduler_account["metadata"]["name"]
        assert worker_name != scheduler_name
        assert self._pod_spec(worker)["serviceAccountName"] == worker_name
        assert self._pod_spec(scheduler)["serviceAccountName"] == scheduler_name
        assert worker_account["automountServiceAccountToken"] is False
        assert scheduler_account["automountServiceAccountToken"] is False

    def test_scheduler_does_not_inherit_aws_credentials(
        self, manifests: list[dict]
    ) -> None:
        scheduler_account = find_manifest(
            manifests, "ServiceAccount", "script-scheduler"
        )
        scheduler = find_manifest(manifests, "CronJob", "script-scheduler")
        assert scheduler_account is not None
        assert scheduler is not None

        assert "annotations" not in scheduler_account["metadata"]
        assert not {
            "AWS_ACCESS_KEY_ID",
            "AWS_SECRET_ACCESS_KEY",
            "AWS_SESSION_TOKEN",
            "AWS_ROLE_ARN",
            "AWS_WEB_IDENTITY_TOKEN_FILE",
        }.intersection(self._env_by_name(scheduler))

    @staticmethod
    def _deployment(manifests: list[dict], component: str) -> dict | None:
        # Exact-name lookup: find_manifest substring-matches, and "entmoot"
        # matches fangorn-entmoot-worker (rendered first), so the API
        # deployment would never be the one under test.
        for doc in manifests:
            if (
                doc.get("kind") == "Deployment"
                and doc.get("metadata", {}).get("name") == f"fangorn-{component}"
            ):
                return doc
        return None

    @staticmethod
    def _env_count(manifest: dict, name: str) -> int:
        pod_spec = TestEntmootServiceAccounts._pod_spec(manifest)
        return sum(1 for e in pod_spec["containers"][0]["env"] if e["name"] == name)

    @pytest.mark.parametrize("component", ["entmoot", "entmoot-worker"])
    def test_region_is_emitted_exactly_once_under_iam_db_auth(
        self, component: str
    ) -> None:
        # With awsCredentials on AND IAM DB auth on, dbIamAuthEnv must skip its
        # region entry so the secret-backed AWS_DEFAULT_REGION is the only one —
        # a second (DB-region) entry would win by last-one-wins and mis-sign
        # Bedrock calls. _env_by_name can't see this (a dict collapses dupes).
        values = copy.deepcopy(self._BASE)
        values["database"]["iamAuth"] = True
        values["database"]["region"] = "us-east-1"
        manifests = helm_template_with_values(values)
        workload = self._deployment(manifests, component)
        assert workload is not None
        assert self._env_count(workload, "AWS_DEFAULT_REGION") == 1

    @pytest.mark.parametrize("component", ["entmoot", "entmoot-worker"])
    def test_workloads_receive_the_bedrock_region_from_the_secret(
        self, manifests: list[dict], component: str
    ) -> None:
        # EntmootConfig requires a region with no default, so the API and the
        # worker must both read AWS_DEFAULT_REGION from the credentials secret,
        # alongside the access key / secret / session token.
        workload = self._deployment(manifests, component)
        assert workload is not None
        region = self._env_by_name(workload).get("AWS_DEFAULT_REGION")
        assert region is not None
        secret_ref = region["valueFrom"]["secretKeyRef"]
        assert secret_ref["name"] == "aws-credentials"
        assert secret_ref["key"] == "AWS_DEFAULT_REGION"

    def test_only_the_worker_projects_the_warden_audience(
        self, manifests: list[dict]
    ) -> None:
        """The worker still mints a service token; the scheduler no longer does.

        Scheduled authority is derived at run time, so the scheduler does not call
        Warden and projects no ServiceAccount token at all.
        """
        worker = find_manifest(manifests, "Deployment", "entmoot-worker")
        scheduler = find_manifest(manifests, "CronJob", "script-scheduler")
        assert worker is not None
        assert scheduler is not None
        assert self._projected_audiences(worker) == ["warden"]
        assert self._projected_audiences(scheduler) == []

    def test_scheduler_only_renders_its_service_account(self) -> None:
        values = copy.deepcopy(self._BASE)
        values["entmoot"]["enabled"] = False
        manifests = helm_template_with_values(values)

        assert (
            find_manifest(manifests, "ServiceAccount", "script-scheduler") is not None
        )
        assert find_manifest(manifests, "CronJob", "script-scheduler") is not None
        assert find_manifest(manifests, "ServiceAccount", "entmoot-worker") is None
        assert find_manifest(manifests, "Deployment", "entmoot-worker") is None

    def test_worker_only_renders_its_service_account(self) -> None:
        values = copy.deepcopy(self._BASE)
        values["scriptScheduler"]["enabled"] = False
        manifests = helm_template_with_values(values)

        assert find_manifest(manifests, "ServiceAccount", "entmoot-worker") is not None
        assert find_manifest(manifests, "Deployment", "entmoot-worker") is not None
        assert find_manifest(manifests, "ServiceAccount", "script-scheduler") is None
        assert find_manifest(manifests, "CronJob", "script-scheduler") is None

    def test_warden_default_account_scopes_are_exact(
        self, manifests: list[dict]
    ) -> None:
        worker_account = find_manifest(manifests, "ServiceAccount", "entmoot-worker")
        scheduler_account = find_manifest(
            manifests, "ServiceAccount", "script-scheduler"
        )
        warden = find_manifest(manifests, "Deployment", "warden")
        assert worker_account is not None
        assert scheduler_account is not None
        assert warden is not None
        env = self._env_by_name(warden)

        # Namespace comes from the pinned render namespace, not a hardcoded
        # "default" — `helm template` reads .Release.Namespace from the ambient
        # kube context, which is "gitlab-runner-amd64" on the CI runner.
        worker_subject = (
            f"system:serviceaccount:{TEST_NAMESPACE}:"
            f"{worker_account['metadata']['name']}"
        )
        scheduler_subject = (
            f"system:serviceaccount:{TEST_NAMESPACE}:"
            f"{scheduler_account['metadata']['name']}"
        )
        # The scheduler SA stays in the TokenReview allowlist but is granted no
        # scopes: scheduled authority is derived at run time, so the scheduler
        # never calls Warden's /token/service. Only the worker mints a scope.
        assert json.loads(env["WARDEN_SERVICE_TOKEN_ALLOWED_ACCOUNTS"]["value"]) == [
            worker_subject,
            scheduler_subject,
        ]
        assert json.loads(env["WARDEN_SERVICE_TOKEN_ACCOUNT_SCOPES"]["value"]) == {
            worker_subject: ["worker:execute"]
        }

    def test_explicit_account_scope_map_renders_unchanged(self) -> None:
        values = copy.deepcopy(self._BASE)
        values["warden"]["serviceToken"]["allowedAccounts"] = [
            "system:serviceaccount:custom:worker"
        ]
        values["warden"]["serviceToken"]["accountScopes"] = {
            "system:serviceaccount:custom:worker": ["custom:execute"]
        }
        manifests = helm_template_with_values(values)
        warden = find_manifest(manifests, "Deployment", "warden")
        assert warden is not None
        env = self._env_by_name(warden)

        assert json.loads(env["WARDEN_SERVICE_TOKEN_ACCOUNT_SCOPES"]["value"]) == {
            "system:serviceaccount:custom:worker": ["custom:execute"],
        }


def test_the_deploy_template_does_not_set_irsa_annotations() -> None:
    """Pod Identity handles credentials server-side — no SA annotations needed.

    Previously values.yaml.tpl set eks.amazonaws.com/role-arn on serviceAccount.
    With EKS Pod Identity, CfnPodIdentityAssociation maps roles to SAs in the
    EKS control plane — no annotation propagation required.
    """
    tpl = (CHART_PATH / "values.yaml.tpl").read_text()
    assert "eks.amazonaws.com/role-arn" not in tpl, (
        "values.yaml.tpl still sets an IRSA annotation — Pod Identity does not "
        "need SA annotations, credentials are injected by the Pod Identity Agent"
    )


def test_worker_account_override_stays_in_the_warden_allowlist() -> None:
    """If an environment moves the worker's account, the allowlist must follow.

    The two are independent knobs pointing at the same identity: the pod runs as
    ``workerServiceAccountName``, and Warden's TokenReview check accepts only
    subjects in ``allowedAccounts``. Move one without the other and the worker
    authenticates as a subject Warden refuses — it would trade a Bedrock failure
    for a service-token failure and look like a brand-new bug.

    The override exists because Pod Identity vends AWS credentials per
    (namespace, service account) association, and eks-stack.ts creates one for
    ``fangorn-platform`` only — a pod on any other account gets no credentials at
    all.
    """
    for env in ("review", "integ"):
        overlay = yaml.safe_load(
            (CHART_PATH.parent.parent / "clusters" / env / "values.yaml").read_text()
        )
        service_token = (overlay.get("warden") or {}).get("serviceToken") or {}
        if not service_token.get("enabled"):
            continue
        override = service_token.get("workerServiceAccountName")
        if not override:
            continue
        allowed = service_token.get("allowedAccounts") or []
        scopes = service_token.get("accountScopes") or {}
        subject = f"system:serviceaccount:fangorn-platform:{override}"
        assert subject in allowed, (
            f"{env}: worker runs as {override} but that subject is not in "
            "allowedAccounts — Warden will reject its service token"
        )
        assert scopes.get(subject), (
            f"{env}: {subject} has no accountScopes entry, so it can mint no scopes"
        )
