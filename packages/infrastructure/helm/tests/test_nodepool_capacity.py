"""NodePool capacity budget validator — CI gate for Helm values.

Regression test for the June 2026 cascading deploy failure where EKS Auto
Mode injected restrictive default limits (768Gi) into a NodePool that omitted
the limits field, preventing Karpenter from provisioning nodes during rolling
updates.

Invariants checked:
  1. Every NodePool renders an explicit limits block (never rely on EKS defaults)
  2. NodePool limits have enough headroom for all pods targeting that pool,
     including rolling update surge (maxSurge per Deployment)
  3. At least one instance type in the pool's requirements can fit the largest
     single pod requesting that pool

Uses the same cluster-iteration pattern as test_duckdb_sizing and
test_valkey_sizing: renders helm template for every cluster directory,
skipping those that don't produce NodePools (karpenter.enabled=false).
"""

from __future__ import annotations

import math
import subprocess  # nosec B404
from dataclasses import dataclass

import pytest
from helm_test_helpers import CLUSTERS_DIR, helm_template, parse_cpu, parse_memory_gi

INSTANCE_TYPES = {
    "r5a.xlarge": {"cpu": 4, "memory_gi": 32},
    "r5a.2xlarge": {"cpu": 8, "memory_gi": 64},
    "r5a.4xlarge": {"cpu": 16, "memory_gi": 128},
    "r5a.8xlarge": {"cpu": 32, "memory_gi": 256},
    "r5a.12xlarge": {"cpu": 48, "memory_gi": 384},
    "r5a.16xlarge": {"cpu": 64, "memory_gi": 512},
    "m5a.xlarge": {"cpu": 4, "memory_gi": 16},
    "m5a.2xlarge": {"cpu": 8, "memory_gi": 32},
    "m5a.4xlarge": {"cpu": 16, "memory_gi": 64},
    "m5a.8xlarge": {"cpu": 32, "memory_gi": 128},
    "m5a.12xlarge": {"cpu": 48, "memory_gi": 192},
    "m5a.16xlarge": {"cpu": 64, "memory_gi": 256},
    "r5.xlarge": {"cpu": 4, "memory_gi": 32},
    "r5.2xlarge": {"cpu": 8, "memory_gi": 64},
    "r5.4xlarge": {"cpu": 16, "memory_gi": 128},
    "r5.8xlarge": {"cpu": 32, "memory_gi": 256},
    "m5.xlarge": {"cpu": 4, "memory_gi": 16},
    "m5.2xlarge": {"cpu": 8, "memory_gi": 32},
    "m5.4xlarge": {"cpu": 16, "memory_gi": 64},
    "m5.8xlarge": {"cpu": 32, "memory_gi": 128},
    "m5.12xlarge": {"cpu": 48, "memory_gi": 192},
    "m5.16xlarge": {"cpu": 64, "memory_gi": 256},
    "r6i.xlarge": {"cpu": 4, "memory_gi": 32},
    "r6i.2xlarge": {"cpu": 8, "memory_gi": 64},
    "r6i.4xlarge": {"cpu": 16, "memory_gi": 128},
    "r6i.8xlarge": {"cpu": 32, "memory_gi": 256},
    "m6i.xlarge": {"cpu": 4, "memory_gi": 16},
    "m6i.2xlarge": {"cpu": 8, "memory_gi": 32},
    "m6i.4xlarge": {"cpu": 16, "memory_gi": 64},
    "m6i.8xlarge": {"cpu": 32, "memory_gi": 128},
}


# ---------------------------------------------------------------------------
# Manifest introspection
# ---------------------------------------------------------------------------


def _deployment_nodepool(dep: dict) -> str | None:
    node_selector = (
        dep.get("spec", {}).get("template", {}).get("spec", {}).get("nodeSelector", {})
    )
    return node_selector.get("karpenter.sh/nodepool")


def _deployment_replicas(dep: dict) -> int:
    return dep.get("spec", {}).get("replicas", 1)


def _deployment_max_surge(dep: dict) -> int:
    strategy = dep.get("spec", {}).get("strategy", {})
    if strategy.get("type") != "RollingUpdate":
        return 0
    max_surge = strategy.get("rollingUpdate", {}).get("maxSurge", "25%")
    replicas = _deployment_replicas(dep)
    if isinstance(max_surge, str) and max_surge.endswith("%"):
        return max(1, math.ceil(replicas * int(max_surge[:-1]) / 100))
    return int(max_surge)


def _deployment_resource_requests(dep: dict) -> tuple[float, float]:
    """Return total (cpu_cores, memory_gi) across all containers in the pod."""
    containers = (
        dep.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    )
    total_cpu = 0.0
    total_mem = 0.0
    for c in containers:
        req = c.get("resources", {}).get("requests", {})
        cpu = req.get("cpu", "0")
        mem = req.get("memory", "0")
        total_cpu += parse_cpu(str(cpu))
        total_mem += parse_memory_gi(str(mem))
    return total_cpu, total_mem


# ---------------------------------------------------------------------------
# Collect test cases — one per cluster that renders NodePools
# ---------------------------------------------------------------------------


@dataclass
class ClusterNodePoolCase:
    cluster: str
    nodepools: list[dict]
    deployments: list[dict]


def _collect_cases() -> list[ClusterNodePoolCase]:
    cases: list[ClusterNodePoolCase] = []

    for cluster_dir in sorted(CLUSTERS_DIR.iterdir()):
        if not cluster_dir.is_dir():
            continue
        cluster = cluster_dir.name

        try:
            manifests = helm_template(cluster)
        except (subprocess.CalledProcessError, FileNotFoundError):
            continue

        nodepools = [d for d in manifests if d.get("kind") == "NodePool"]
        if not nodepools:
            continue

        deployments = [d for d in manifests if d.get("kind") == "Deployment"]
        cases.append(
            ClusterNodePoolCase(
                cluster=cluster,
                nodepools=nodepools,
                deployments=deployments,
            )
        )

    return cases


ALL_CASES = _collect_cases()


def _case_id(case: ClusterNodePoolCase) -> str:
    return case.cluster


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture(params=ALL_CASES, ids=[_case_id(c) for c in ALL_CASES])
def case(request: pytest.FixtureRequest) -> ClusterNodePoolCase:
    return request.param


class TestNodePoolExplicitLimits:
    """Every rendered NodePool must have an explicit limits block."""

    def test_nodepool_has_explicit_limits(self, case: ClusterNodePoolCase):
        """NodePools must not rely on EKS Auto Mode default limits.

        EKS Auto Mode injects restrictive defaults (e.g. 768Gi) when the
        limits field is absent, which can silently prevent node provisioning
        during rolling updates.
        """
        missing_limits = []
        for np in case.nodepools:
            name = np.get("metadata", {}).get("name", "<unnamed>")
            limits = np.get("spec", {}).get("limits")
            if not limits:
                missing_limits.append(name)

        assert not missing_limits, (
            f"{case.cluster}: NodePool(s) {missing_limits} missing explicit limits. "
            f"EKS Auto Mode injects restrictive defaults when limits is absent — "
            f"always set limits explicitly. Use high values (cpu: '1000', memory: 4096Gi) "
            f"for effectively unlimited."
        )


class TestNodePoolCapacityBudget:
    """NodePool limits must accommodate total demand including rolling update surge."""

    def test_nodepool_limits_cover_total_demand_with_surge(
        self, case: ClusterNodePoolCase
    ):
        """Total pod demand (replicas + maxSurge) must fit within NodePool limits.

        During a rolling update, Kubernetes creates surge pods before terminating
        old ones. If the NodePool limit can't accommodate the peak demand,
        Karpenter cannot provision new nodes and the rollout hangs until timeout.
        """
        pool_limits: dict[str, tuple[float, float]] = {}
        for np in case.nodepools:
            name = np.get("metadata", {}).get("name", "")
            limits = np.get("spec", {}).get("limits", {})
            cpu_limit = parse_cpu(str(limits.get("cpu", "1000")))
            mem_limit = parse_memory_gi(str(limits.get("memory", "4096Gi")))
            pool_limits[name] = (cpu_limit, mem_limit)

        pool_demand: dict[str, tuple[float, float]] = {}
        for dep in case.deployments:
            pool_name = _deployment_nodepool(dep)
            if pool_name is None or pool_name not in pool_limits:
                continue
            replicas = _deployment_replicas(dep)
            surge = _deployment_max_surge(dep)
            peak_pods = replicas + surge
            cpu_per_pod, mem_per_pod = _deployment_resource_requests(dep)
            total_cpu = peak_pods * cpu_per_pod
            total_mem = peak_pods * mem_per_pod
            existing = pool_demand.get(pool_name, (0.0, 0.0))
            pool_demand[pool_name] = (
                existing[0] + total_cpu,
                existing[1] + total_mem,
            )

        violations = []
        for pool_name, (cpu_limit, mem_limit) in pool_limits.items():
            demand_cpu, demand_mem = pool_demand.get(pool_name, (0.0, 0.0))
            if demand_cpu > cpu_limit:
                violations.append(
                    f"{pool_name}: peak CPU demand {demand_cpu:.0f} cores "
                    f"> limit {cpu_limit:.0f} cores"
                )
            if demand_mem > mem_limit:
                violations.append(
                    f"{pool_name}: peak memory demand {demand_mem:.0f}Gi "
                    f"> limit {mem_limit:.0f}Gi"
                )

        assert not violations, (
            f"{case.cluster}: NodePool limit(s) cannot accommodate rolling update "
            f"peak demand (replicas + maxSurge):\n  - "
            + "\n  - ".join(violations)
            + "\n\nRaise the NodePool limits in clusters/<env>/values.yaml or "
            "reduce pod resource requests / replica count."
        )

    def test_largest_pod_fits_available_instance_type(self, case: ClusterNodePoolCase):
        """The largest pod targeting a NodePool must fit on at least one allowed instance.

        If a pod requests more CPU or memory than any instance type permitted
        by the NodePool requirements, it can never be scheduled regardless of
        limits or headroom.
        """
        pool_categories: dict[str, list[str]] = {}
        for np in case.nodepools:
            name = np.get("metadata", {}).get("name", "")
            reqs = (
                np
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
                .get("requirements", [])
            )
            categories = []
            for r in reqs:
                if r.get("key") == "eks.amazonaws.com/instance-category":
                    categories = r.get("values", [])
            pool_categories[name] = categories

        violations = []
        for dep in case.deployments:
            pool_name = _deployment_nodepool(dep)
            if pool_name is None or pool_name not in pool_categories:
                continue
            cpu_per_pod, mem_per_pod = _deployment_resource_requests(dep)
            if cpu_per_pod == 0 and mem_per_pod == 0:
                continue

            categories = pool_categories[pool_name]
            max_cpu = 0.0
            max_mem = 0.0
            for itype, specs in INSTANCE_TYPES.items():
                prefix = itype.split(".")[0]
                category = prefix.rstrip("0123456789").rstrip("ai")
                if category in categories:
                    max_cpu = max(max_cpu, specs["cpu"])
                    max_mem = max(max_mem, specs["memory_gi"])

            if max_cpu == 0:
                continue

            dep_name = dep.get("metadata", {}).get("name", "<unnamed>")
            schedulable_cpu = max_cpu * 0.9
            schedulable_mem = max_mem * 0.9
            if cpu_per_pod > schedulable_cpu or mem_per_pod > schedulable_mem:
                violations.append(
                    f"{dep_name} requests {cpu_per_pod:.0f} CPU / {mem_per_pod:.0f}Gi "
                    f"but largest {categories} instance offers "
                    f"~{schedulable_cpu:.0f} CPU / {schedulable_mem:.0f}Gi schedulable"
                )

        assert not violations, (
            f"{case.cluster}: pod(s) exceed largest available instance type:\n  - "
            + "\n  - ".join(violations)
            + "\n\nEither reduce pod resource requests or expand the NodePool "
            "instance-category requirements to include larger families."
        )
