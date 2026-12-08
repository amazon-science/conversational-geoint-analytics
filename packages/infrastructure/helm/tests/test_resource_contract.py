"""MCP server resource defaults + AWS requests==limits contract.

Helm template render tests (resources). Renders the chart against real cluster
values files so assertions reflect production reality. Shared finders live in
helm_test_helpers (find_manifest / egress_ports).
"""

from __future__ import annotations

import pytest
from helm_test_helpers import (
    AWS_ENV_VALUES_FILES,
    egress_ports,
    find_manifest,
    helm_template_with_values,
    render_aws_env,
)

# Local aliases keep the moved test bodies unchanged.
_find = find_manifest
_egress_ports = egress_ports


# ---------------------------------------------------------------------------
# #391 — MCP server resources should resolve from defaults when not per-server
# ---------------------------------------------------------------------------


class TestMcpServerResourceDefaults:
    """Verify that server resources can be set via defaults.resources.

    Renders the chart with an inline values dict that puts resources on
    defaults (not on the server entry) and asserts the Deployment picks
    them up. This is the pattern required for per-environment overrides
    to work (server-level resources would always win over defaults).
    """

    # Minimal values that produce a renderable MCP server Deployment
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
        "valkey": {"mode": "off"},
        "entmoot": {"enabled": False},
        "xylem": {"enabled": False},
        "warden": {"enabled": False},
        "dbInit": {"enabled": False},
        "mlops": {
            "enabled": False,
            "namespace": "fangorn-mlops",
        },
    }

    def _with_analytics(self, resources_at: str, resources: dict) -> list[dict]:
        """Render with analytics resources at 'server' or 'defaults' level."""
        server = {
            "name": "roots-platform-analytics",
            "displayName": "Analytics",
            "routePath": "analytics",
            "port": 8000,
            "env": {  # nosec B104
                "ROOTS_ANALYTICS_HOST": "0.0.0.0",
                "ROOTS_ANALYTICS_PORT": "8000",
                "ROOTS_ANALYTICS_WARDEN_URL": "http://warden:8010",
            },
        }
        if resources_at == "server":
            server["resources"] = resources

        analytics = {"servers": [server]}
        if resources_at == "defaults":
            analytics["defaults"] = {"resources": resources}

        values = {
            **self._BASE,
            "roots": {"analytics": analytics},
        }
        return helm_template_with_values(values)

    def _analytics_resources(self, manifests: list[dict]) -> dict | None:
        dep = _find(manifests, "Deployment", "roots-platform-analytics")
        if dep is None:
            return None
        containers = (
            dep
            .get("spec", {})
            .get("template", {})
            .get("spec", {})
            .get("containers", [])
        )
        return containers[0].get("resources") if containers else None

    def test_defaults_resources_applied_when_no_server_level_resources(self):
        """Resources from defaults.resources must appear on the Deployment."""
        target = {
            "requests": {"memory": "512Mi", "cpu": "250m"},
            "limits": {"memory": "1Gi", "cpu": "500m"},
        }
        manifests = self._with_analytics("defaults", target)
        resources = self._analytics_resources(manifests)
        if resources is None:
            pytest.skip(
                "roots-platform-analytics Deployment not rendered with minimal values"
            )
        assert resources.get("requests", {}).get("memory") == "512Mi", (
            "defaults.resources not applied to roots-platform-analytics Deployment. "
            "Make sure server entry has no resources key — server-level wins over defaults."
        )

    def test_server_level_resources_override_defaults(self):
        """Explicit server.resources must take precedence over defaults.resources."""
        server_res = {
            "requests": {"memory": "2Gi", "cpu": "1000m"},
            "limits": {"memory": "4Gi", "cpu": "2000m"},
        }
        manifests = self._with_analytics("server", server_res)
        resources = self._analytics_resources(manifests)
        if resources is None:
            pytest.skip(
                "roots-platform-analytics Deployment not rendered with minimal values"
            )
        assert resources.get("requests", {}).get("memory") == "2Gi"


# ---------------------------------------------------------------------------
# #437 — AWS env files must run requests=limits AND every container must
# declare cpu+memory in both requests and limits.
#
# Pods schedule by request and consume by limit. When the chart sets requests
# below limits on EKS, Kubernetes packs nodes by request and the workloads
# burst into limit territory at runtime — node CPU saturates, liveness probes
# fail across unrelated co-tenants, and a single hot service takes the node
# down. (Live failure modes:
#   - review2 entmoot startup-probe kill loop, 2026-06-08 — req<lim cascade.
#   - review2 BestEffort esri/ogc/alerts on hot c6a.large, 2026-06-11 —
#     resource-less pods rendered because the test only loaded the cluster
#     overlay, not values.yaml.tpl + components.yaml. Karpenter saw 0/0
#     requests, never provisioned more capacity, and the pods piled onto
#     whatever node had free room.)
#
# Local k3s is exempt: a single host needs request packing to fit everything,
# the inverse of EKS.
#
# IMPORTANT: this test must compose values the SAME WAY scripts/
# helm-deploy-fangorn.sh does — values.yaml.tpl + config/components.yaml +
# clusters/<env>/values.yaml — otherwise MCP servers gated on components.yaml
# never render and resource-less pods slip past unnoticed.
# ---------------------------------------------------------------------------


class TestAwsEnvResourceContract:
    """Every Deployment container in an AWS env render must:

      1. Declare cpu+memory in BOTH requests and limits (no BestEffort).
      2. Have requests == limits (no overcommit cascade).

    See #437. Adding a new AWS env? Append to AWS_ENV_VALUES_FILES above.
    Adding a new platform service? Either honor the contract in chart base
    values or override per-env. Resource-less pods become BestEffort, which
    silently breaks Karpenter scheduling — the test would skip them under
    the old `if not req or not lim: continue` logic, which is why the
    review2 cascade slipped through.
    """

    @pytest.fixture(params=sorted(AWS_ENV_VALUES_FILES.keys()))
    def env_manifests(self, request):
        env_name = request.param
        return env_name, render_aws_env(env_name)

    @staticmethod
    def _iter_deployment_containers(docs):
        """Yield (deployment_name, container_name, resources) for every
        long-lived pod container. Skips Jobs/CronJobs (one-shot, not part of
        steady-state node footprint)."""
        for d in docs:
            if not isinstance(d, dict):
                continue
            kind = d.get("kind")
            if kind not in ("Deployment", "StatefulSet"):
                continue
            name = d.get("metadata", {}).get("name", "")
            pod_spec = d.get("spec", {}).get("template", {}).get("spec", {})
            for c in pod_spec.get("containers", []):
                yield name, c.get("name", ""), c.get("resources") or {}

    def test_every_container_declares_cpu_and_memory_resources(self, env_manifests):
        """No BestEffort containers — Karpenter needs requests to schedule on."""
        env_name, docs = env_manifests
        gaps: list[str] = []
        for dep, cname, resources in self._iter_deployment_containers(docs):
            req = resources.get("requests") or {}
            lim = resources.get("limits") or {}
            for field in ("cpu", "memory"):
                if not req.get(field):
                    gaps.append(f"{dep}/{cname}: requests.{field} missing")
                if not lim.get(field):
                    gaps.append(f"{dep}/{cname}: limits.{field} missing")
        assert not gaps, (
            f"{env_name}: {len(gaps)} container resource gap(s) — pods would "
            f"render as BestEffort QoS and break Karpenter scheduling. See #437.\n  - "
            + "\n  - ".join(gaps)
        )

    @staticmethod
    def _hpa_managed_deployments(docs):
        """Names of Deployments targeted by a HorizontalPodAutoscaler."""
        managed = set()
        for d in docs:
            if isinstance(d, dict) and d.get("kind") == "HorizontalPodAutoscaler":
                ref = d.get("spec", {}).get("scaleTargetRef", {})
                if ref.get("kind") == "Deployment" and ref.get("name"):
                    managed.add(ref["name"])
        return managed

    def test_deployment_containers_have_matching_requests_and_limits(
        self, env_manifests
    ):
        """requests==limits — always for memory, and for CPU on fixed-replica
        Deployments (Guaranteed QoS, no burst-into-limit node saturation, #437).

        CPU EXEMPTION (#571): a Deployment fronted by an HPA is allowed
        cpu requests < limits. The #437 cascade happened because a bursting pod
        had nowhere to scale — with a working CPU-target HPA (and metrics-server,
        #569) a CPU burst adds replicas instead of saturating the node, so CPU
        burst headroom (request=baseline, limit=peak) is safe and desirable.
        Autoscaled services would otherwise be pinned to their peak CPU
        reservation, which is the over-provisioning this change removes.

        MEMORY IS NOT EXEMPT — even for HPA-managed pods. fangorn.hpa scales on
        CPU only, and memory is non-compressible: a memory burst never triggers
        scale-out, it drives the node into memory pressure and OOM-evicts
        co-tenants (the #437 cascade class reached via memory instead of CPU).
        So memory must stay request==limit (Guaranteed memory QoS) everywhere,
        autoscaled or not. If memory burst headroom is ever genuinely wanted,
        add a memory metric to fangorn.hpa first, then relax this.

        The presence check above still applies to every container (no BestEffort).
        """
        env_name, docs = env_manifests
        hpa_managed = self._hpa_managed_deployments(docs)
        mismatches: list[str] = []
        for dep, cname, resources in self._iter_deployment_containers(docs):
            req = resources.get("requests") or {}
            lim = resources.get("limits") or {}
            # Presence check (other test) means req+lim are populated here. Don't
            # silently `continue` on missing — that's how review2 slipped.
            # CPU: exempt HPA-managed (compressible, scales OUT — #571).
            if dep not in hpa_managed and req.get("cpu") != lim.get("cpu"):
                mismatches.append(
                    f"{dep}/{cname}: cpu request={req.get('cpu')} != limit={lim.get('cpu')}"
                )
            # Memory: enforced for ALL Deployments incl. HPA-managed (see above).
            if req.get("memory") != lim.get("memory"):
                mismatches.append(
                    f"{dep}/{cname}: memory request={req.get('memory')} != "
                    f"limit={lim.get('memory')} (memory must be request==limit "
                    f"even under an HPA — CPU-only scaling can't absorb a memory "
                    f"burst; #571)"
                )
        assert not mismatches, (
            f"{env_name}: {len(mismatches)} container(s) violate requests=limits. "
            f"HPA-managed services may burst CPU (#571) but memory must always "
            f"match (#437); fixed-replica services must match both.\n  - "
            + "\n  - ".join(mismatches)
        )
