"""script-scheduler NetworkPolicy egress tests.

Helm template render tests (NetworkPolicy egress). Renders the chart against real cluster
values files so assertions reflect production reality. Shared finders live in
helm_test_helpers (find_manifest / egress_ports).
"""

from __future__ import annotations

import pytest
from helm_test_helpers import (
    egress_ports,
    find_manifest,
    helm_template_with_values,
)

# Local aliases keep the moved test bodies unchanged.
_find = find_manifest
_egress_ports = egress_ports


# ---------------------------------------------------------------------------
# #399 — script-scheduler NetworkPolicy egress must include Valkey
#
# The template is introduced alongside the science SDK and will land in
# mainline when that branch merges. The test guards against regression once
# present: if script-scheduler.yaml doesn't exist yet we skip gracefully.
# ---------------------------------------------------------------------------


class TestScriptSchedulerNetworkPolicy:
    """The script-scheduler CronJob + its NetworkPolicy must let the scheduler
    reach everything it needs (Valkey, Postgres, DNS) — and nothing it does not.

    The scheduler no longer calls Warden: scheduled authority is derived at run
    time and discovery reads entmoot's own Postgres schema directly, so it needs
    neither Warden nor Keycloak egress.

    Rendered with the scheduler explicitly enabled rather than against a
    specific cluster overlay: the egress contract is the same wherever the
    scheduler runs, and an enabled-everywhere render means these assertions
    actually execute instead of skipping in envs that leave it off (the
    earlier skip-when-absent let a broken netpol through unnoticed).
    """

    # Minimal values that render the scheduler + worker NetworkPolicies.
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
            "keycloak": {"url": "http://kc", "issuerUrl": "http://kc", "realm": "r"},
        },
        "valkey": {"mode": "off", "url": "redis://fangorn-data-valkey:6379"},
        "entmoot": {
            "enabled": True,
            "database": {"secretName": "entmoot-db"},
        },  # pragma: allowlist secret
        "xylem": {"enabled": False},
        "warden": {"enabled": True, "serviceToken": {"enabled": True}},
        "dbInit": {"enabled": False},
        "mlops": {"enabled": False, "namespace": "fangorn-mlops"},
        "scriptScheduler": {"enabled": True},
    }

    @pytest.fixture
    def manifests(self) -> list[dict]:
        return helm_template_with_values(self._BASE)

    def _get_scheduler_netpol(self, manifests: list[dict]) -> dict:
        netpol = _find(manifests, "NetworkPolicy", "script-scheduler")
        assert netpol is not None, (
            "script-scheduler NetworkPolicy not rendered with scriptScheduler.enabled "
            "— the scheduler cannot run without it"
        )
        return netpol

    def test_valkey_egress_present(self, manifests: list[dict]):
        """script-scheduler NetworkPolicy must allow egress to port 6379."""
        ports = _egress_ports(self._get_scheduler_netpol(manifests))
        assert 6379 in ports, (
            "script-scheduler missing port 6379 egress — scheduler cannot reach Valkey. "
            "Ensure the egress rule is not gated on valkey.mode != 'off'."
        )

    def test_dns_egress_present(self, manifests: list[dict]):
        """script-scheduler NetworkPolicy must allow DNS egress (port 53)."""
        ports = _egress_ports(self._get_scheduler_netpol(manifests))
        assert 53 in ports

    def test_postgres_egress_present(self, manifests: list[dict]):
        """script-scheduler reads scheduled scripts from Postgres directly.

        This replaced a xylem-egress assertion: discovery used to be an HTTP call
        to xylem's /scripts/scheduled, which no longer exists. Without DB egress
        every tick dies on `ConnectionRefusedError ... 5432` and NOTHING scheduled
        fires — a silent, total failure, so it is worth pinning.
        """
        ports = _egress_ports(self._get_scheduler_netpol(manifests))
        assert 5432 in ports, (
            "script-scheduler missing port 5432 egress — it cannot read scheduled "
            "scripts, so no scheduled script ever fires."
        )

    def test_no_warden_egress(self, manifests: list[dict]):
        """The scheduler no longer calls Warden, so its NetworkPolicy must not
        grant egress to the Warden component — that would be dead, residual reach.

        Scheduled authority is derived at run time and discovery reads entmoot's
        own Postgres schema directly, so there is no /token/service mint to make.
        """
        netpol = self._get_scheduler_netpol(manifests)
        for rule in netpol.get("spec", {}).get("egress", []):
            for peer in rule.get("to", []):
                labels = peer.get("podSelector", {}).get("matchLabels", {})
                assert labels.get("app.kubernetes.io/component") != "warden", (
                    "script-scheduler should not have Warden egress — it no longer "
                    "calls Warden"
                )

    def test_no_keycloak_egress(self, manifests: list[dict]):
        """The scheduler no longer holds an IdP client secret nor talks to
        Keycloak — it authenticates to Warden via its ServiceAccount token.
        A Keycloak egress rule would be dead config (and a smell that the old
        IdP-secret path lingers)."""
        netpol = self._get_scheduler_netpol(manifests)
        for rule in netpol.get("spec", {}).get("egress", []):
            for peer in rule.get("to", []):
                labels = peer.get("podSelector", {}).get("matchLabels", {})
                assert labels.get("app.kubernetes.io/component") != "keycloak", (
                    "script-scheduler should not have Keycloak egress under "
                    "ServiceAccount-token vending"
                )

    def test_projects_no_warden_sa_token(self, manifests: list[dict]):
        """The CronJob must NOT project a Warden-audience ServiceAccount token.

        The scheduler no longer authenticates to Warden, so the projected
        warden-sa-token volume is removed — leaving it would be dead, unused
        privilege (a token the scheduler mints but never presents).
        """
        cronjob = _find(manifests, "CronJob", "script-scheduler")
        assert cronjob is not None
        volumes = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"].get(
            "volumes", []
        )
        projected = [
            src
            for v in volumes
            for src in v.get("projected", {}).get("sources", [])
            if "serviceAccountToken" in src
        ]
        assert not any(
            s["serviceAccountToken"].get("audience") == "warden" for s in projected
        ), "script-scheduler must not project a warden-audience ServiceAccount token"

    def test_scheduler_cronjob_has_correct_label(self, manifests: list[dict]):
        """CronJob pod must carry component=script-scheduler so Valkey ingress matches."""
        cronjob = _find(manifests, "CronJob", "script-scheduler")
        assert cronjob is not None, "script-scheduler CronJob not rendered"
        pod_labels = (
            cronjob
            .get("spec", {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("metadata", {})
            .get("labels", {})
        )
        assert pod_labels.get("app.kubernetes.io/component") == "script-scheduler"

    def test_scheduler_security_context_has_numeric_runasuser(self):
        """In the AWS shape (no hostSourcePath), the scheduler pod sets
        runAsNonRoot AND a numeric runAsUser.

        The fangorn image's USER is the name "fangorn" (non-numeric). With
        runAsNonRoot=true but no numeric runAsUser, the kubelet cannot verify
        the user is non-root and refuses to start the container
        (CreateContainerConfigError) — observed on review4, where the scheduler
        never ran and the auto-execute capability test failed. A numeric
        runAsUser is required for the security context to be satisfiable.
        """
        # Render without hostSourcePath so the prod securityContext branch emits.
        values = dict(self._BASE)
        values.pop("global")  # _BASE sets hostSourcePath=/app; drop it
        values["global"] = {"replicaCount": 1, "imagePullPolicy": "Never"}
        manifests = helm_template_with_values(values)
        cronjob = _find(manifests, "CronJob", "script-scheduler")
        assert cronjob is not None, "script-scheduler CronJob not rendered"
        sc = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"].get(
            "securityContext", {}
        )
        assert sc.get("runAsNonRoot") is True, (
            "scheduler pod must set runAsNonRoot in the prod (non-hostSourcePath) shape"
        )
        assert isinstance(sc.get("runAsUser"), int), (
            "scheduler pod sets runAsNonRoot but no NUMERIC runAsUser — the "
            "kubelet cannot verify the non-numeric image user 'fangorn' is "
            "non-root, so the container fails with CreateContainerConfigError."
        )

    def test_scheduler_command_is_bare_entry_point(self):
        """The scheduler must invoke its installed console entry point directly,
        never via `uv run`.

        The baked prod image has no `uv` on PATH (only local hot-reload does),
        so a `uv run ...` command fails the container with exec: "uv" not found
        (observed on review4). The entry point form works in both prod and local
        — matching entmoot-worker. This is a deterministic guard for a
        manifest-level mistake that otherwise only surfaces via the slow,
        flaky capability test after a deploy.
        """
        cronjob = _find(
            helm_template_with_values(self._BASE), "CronJob", "script-scheduler"
        )
        assert cronjob is not None, "script-scheduler CronJob not rendered"
        command = cronjob["spec"]["jobTemplate"]["spec"]["template"]["spec"][
            "containers"
        ][0].get("command", [])
        assert command and command[0] == "entmoot-scheduler", (
            f"scheduler command must be the bare ['entmoot-scheduler'] entry "
            f"point, got {command!r}"
        )
        assert "uv" not in command, (
            "scheduler command must not use 'uv' — the prod image has no uv on "
            "PATH, so the container fails to start (exec: 'uv' not found)."
        )

    def test_worker_has_warden_egress_not_keycloak(self, manifests: list[dict]):
        """The entmoot-worker resolves a scheduled script's delegated context by
        first minting a service token from Warden (/token/service) with its
        projected ServiceAccount token — so it needs Warden egress and must NOT
        need Keycloak egress (no IdP secret, no Keycloak round-trip)."""
        worker_netpol = _find(manifests, "NetworkPolicy", "entmoot-worker")
        assert worker_netpol is not None, "entmoot-worker NetworkPolicy not rendered"
        ports = _egress_ports(worker_netpol)
        assert 8010 in ports, (
            "entmoot-worker missing port 8010 egress — cannot reach Warden to "
            "mint a service token, so delegated-context resolution fails."
        )
        for rule in worker_netpol.get("spec", {}).get("egress", []):
            for peer in rule.get("to", []):
                labels = peer.get("podSelector", {}).get("matchLabels", {})
                assert labels.get("app.kubernetes.io/component") != "keycloak", (
                    "entmoot-worker should not have Keycloak egress under "
                    "ServiceAccount-token vending"
                )

    def test_warden_has_tokenreview_clusterrolebinding(self, manifests: list[dict]):
        """Warden needs the system:auth-delegator ClusterRole to create
        TokenReviews when service-token vending is enabled."""
        crb = _find(manifests, "ClusterRoleBinding", "warden-tokenreview")
        assert crb is not None, (
            "warden-tokenreview ClusterRoleBinding not rendered with "
            "warden.serviceToken.enabled"
        )
        assert crb["roleRef"]["name"] == "system:auth-delegator"
