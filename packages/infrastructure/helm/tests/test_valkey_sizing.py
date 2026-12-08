"""Valkey connection pool sizing validator — CI gate for Helm values.

Works backwards from user capacity targets per environment:

  demand = N_users × M_ops_per_user (SSE streams holding pool connections)
  supply = entmoot_replicas × pool_size (total pool slots across the cluster)

Invariants checked:
  1. Pool capacity: cluster-wide pool slots ≥ user demand + operational headroom
  2. Memory capacity: Valkey memory can support the total connection count
  3. Server maxclients: total connections fit within Valkey's default 10000 limit

Each SSE stream (chat, execution, workspace events) holds one connection from
the pool for its entire lifetime. Workers also hold connections for stream
reads and pub/sub. The pool_size must accommodate peak concurrent SSE streams
plus burst command traffic — this is what caused flakiness at pool_size=10.

ElastiCache Serverless (prod/integ): auto-scales connections, so only the
memory check is relevant. Local Valkey (the fangorn-data chart's
ValkeyCluster): default maxclients=10000.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

import pytest
import yaml
from helm_test_helpers import CHART_PATH, CLUSTERS_DIR, helm_template

DATA_CHART_PATH = CHART_PATH.parent / "fangorn-data"

# Memory overhead per Valkey connection (conservative estimate)
BYTES_PER_CONNECTION = 10 * 1024
BYTES_PER_PUBSUB = 50 * 1024

# Reserve 40% of Valkey memory for AOF rewrite, keyspace, and overhead
USABLE_MEMORY_FRACTION = 0.6

# Valkey default maxclients (both local and ElastiCache Serverless)
DEFAULT_MAX_CLIENTS = 10000

# Target concurrent users per environment
USER_CAPACITY: dict[str, int] = {
    "local": 1,
    "integ": 50,
    "review": 20,
}

# Each user holds M concurrent SSE connections at peak:
#   1 chat stream + up to 4 execution/workspace streams
OPS_PER_USER = 5

# Fraction of pool that must remain free for non-SSE commands (xadd, hset, get)
# at peak user load. Prevents contention-induced timeouts.
COMMAND_HEADROOM_FRACTION = 0.15

# Peak Valkey connections held simultaneously per in-flight job on a worker.
# Covers: event publish, lifecycle hset, tool gateway calls, state reads.
CONNECTIONS_PER_JOB = 5


@dataclass
class ValkeyCapacityBudget:
    """Connection capacity budget for a cluster."""

    cluster: str
    memory_limit_bytes: int
    entmoot_replicas: int
    entmoot_worker_replicas: int
    pool_size: int
    worker_concurrency: int
    target_users: int
    ops_per_user: int = OPS_PER_USER

    # Computed fields — API (SSE stream serving)
    user_stream_demand: int = field(init=False)
    api_pool_supply: int = field(init=False)
    api_required: int = field(init=False)
    api_fits: bool = field(init=False)

    # Computed fields — Worker (pool sizing for concurrent jobs)
    worker_pool_demand: int = field(init=False)
    worker_pool_fits: bool = field(init=False)

    # Computed fields — Valkey server capacity
    total_pool_supply: int = field(init=False)
    total_connections: int = field(init=False)
    memory_for_connections: int = field(init=False)
    available_memory: int = field(init=False)
    memory_fits: bool = field(init=False)
    maxclients_fits: bool = field(init=False)

    def __post_init__(self):
        # --- API side: serves SSE streams to users ---
        # Each user holds ops_per_user pubsub connections for stream lifetime.
        # Supply = replicas × pool_size (load-balanced across replicas).
        self.user_stream_demand = self.target_users * self.ops_per_user
        self.api_pool_supply = self.entmoot_replicas * self.pool_size
        self.api_required = int(
            self.user_stream_demand / (1 - COMMAND_HEADROOM_FRACTION)
        )
        self.api_fits = self.api_pool_supply >= self.api_required

        # --- Worker side: pool must fit concurrent job connections ---
        # Each in-flight job holds ~CONNECTIONS_PER_JOB simultaneously.
        # Pool must accommodate (concurrency × connections_per_job) + headroom.
        self.worker_pool_demand = self.worker_concurrency * CONNECTIONS_PER_JOB
        self.worker_pool_fits = self.pool_size >= int(
            self.worker_pool_demand / (1 - COMMAND_HEADROOM_FRACTION)
        )

        # --- Valkey server capacity ---
        worker_pool_supply = self.entmoot_worker_replicas * self.pool_size
        self.total_pool_supply = self.api_pool_supply + worker_pool_supply
        # Workers also hold long-lived pubsub for stream consumer groups
        worker_pubsub = self.entmoot_worker_replicas
        self.total_connections = self.total_pool_supply + worker_pubsub
        self.memory_for_connections = (
            self.total_pool_supply * BYTES_PER_CONNECTION
            + worker_pubsub * BYTES_PER_PUBSUB
        )
        self.available_memory = int(self.memory_limit_bytes * USABLE_MEMORY_FRACTION)
        self.memory_fits = self.memory_for_connections <= self.available_memory
        self.maxclients_fits = self.total_connections <= DEFAULT_MAX_CLIENTS


def _parse_memory(value: str) -> int:
    """Parse Kubernetes memory string to bytes."""
    value = str(value).strip()
    if value.endswith("Gi"):
        return int(float(value[:-2]) * 1024 * 1024 * 1024)
    if value.endswith("Mi"):
        return int(float(value[:-2]) * 1024 * 1024)
    if value.endswith("Ki"):
        return int(float(value[:-2]) * 1024)
    return int(value)


def _local_valkey_memory() -> int:
    """Memory limit of the local ValkeyCluster (helm/fangorn-data).

    Returns:
        The ValkeyCluster's resources.limits.memory in bytes.
    """
    result = subprocess.run(  # nosec B603 B607
        [
            "helm",
            "template",
            "fangorn-data",
            str(DATA_CHART_PATH),
            "--set",
            "valkey.image=valkey:test",
            "--set",
            "postgresql.imageName=postgres:test",
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    clusters = [
        d
        for d in yaml.safe_load_all(result.stdout)
        if d and d.get("kind") == "ValkeyCluster"
    ]
    assert len(clusters) == 1, "fangorn-data must render exactly one ValkeyCluster"
    return _parse_memory(clusters[0]["spec"]["resources"]["limits"]["memory"])


def _build_capacity_budget(cluster: str) -> ValkeyCapacityBudget | None:
    """Build Valkey capacity budget for a cluster."""
    try:
        manifests = helm_template(cluster)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None

    # In-cluster Valkey memory limit. The fangorn chart runs no Valkey; locally
    # it is the fangorn-data chart's ValkeyCluster, so its limit comes from
    # that render. ElastiCache Serverless (AWS) keeps the default.
    valkey_memory = 256 * 1024 * 1024  # default 256Mi
    if cluster == "local":
        valkey_memory = _local_valkey_memory()

    # Find entmoot Deployment replicas, pool size, and worker concurrency
    entmoot_replicas = 0
    worker_replicas = 0
    pool_size = 20  # code default
    worker_concurrency = 1  # code default

    # An HPA-managed Deployment omits the static `replicas` field (the
    # replicas-omission guard), so its steady-state floor is the HPA's
    # minReplicas, not 1. Map scaleTargetRef.name -> minReplicas so the replica
    # count below reflects the real minimum the pool must serve.
    hpa_min = {
        doc.get("spec", {}).get("scaleTargetRef", {}).get("name"): doc.get(
            "spec", {}
        ).get("minReplicas", 1)
        for doc in manifests
        if doc.get("kind") == "HorizontalPodAutoscaler"
    }

    for doc in manifests:
        if doc.get("kind") != "Deployment":
            continue
        name = doc.get("metadata", {}).get("name", "")
        # Static replicas when pinned; else the HPA floor (min) when autoscaled.
        replicas = doc.get("spec", {}).get("replicas")
        if replicas is None:
            replicas = hpa_min.get(name, 1)
        containers = (
            doc
            .get("spec", {})
            .get("template", {})
            .get("spec", {})
            .get("containers", [])
        )

        if "entmoot-worker" in name:
            worker_replicas = replicas
            if containers:
                for env in containers[0].get("env", []):
                    if env.get("name") == "ENTMOOT_WORKER_CONCURRENCY":
                        worker_concurrency = int(env.get("value", 1))
        elif "entmoot" in name and "worker" not in name:
            entmoot_replicas = replicas
            if containers:
                for env in containers[0].get("env", []):
                    if env.get("name") == "ENTMOOT_VALKEY_POOL_SIZE":
                        pool_size = int(env.get("value", 20))

    if entmoot_replicas == 0:
        return None

    target_users = USER_CAPACITY.get(cluster, 10)

    return ValkeyCapacityBudget(
        cluster=cluster,
        memory_limit_bytes=valkey_memory,
        entmoot_replicas=entmoot_replicas,
        entmoot_worker_replicas=worker_replicas,
        pool_size=pool_size,
        worker_concurrency=worker_concurrency,
        target_users=target_users,
    )


def _collect_budgets() -> list[ValkeyCapacityBudget]:
    """Collect Valkey budgets for all clusters."""
    budgets: list[ValkeyCapacityBudget] = []
    for cluster_dir in sorted(CLUSTERS_DIR.iterdir()):
        if not cluster_dir.is_dir():
            continue
        budget = _build_capacity_budget(cluster_dir.name)
        if budget:
            budgets.append(budget)
    return budgets


ALL_VALKEY_BUDGETS = _collect_budgets()


@pytest.fixture(params=ALL_VALKEY_BUDGETS, ids=[b.cluster for b in ALL_VALKEY_BUDGETS])
def valkey_budget(request: pytest.FixtureRequest) -> ValkeyCapacityBudget:
    return request.param


class TestValkeyPoolCapacity:
    """Validate pool can serve target user load without connection starvation."""

    def test_api_pool_supports_sse_streams(self, valkey_budget: ValkeyCapacityBudget):
        """API replicas × pool_size must serve concurrent SSE streams.

        Each concurrent user holds ops_per_user pubsub connections from
        the API pool for the lifetime of their streams. The remaining pool
        slots handle burst command traffic (xadd, hset, publish).

        This is the constraint that caused flakiness at pool_size=10:
        5 concurrent streams exhausted the pool, blocking new operations.
        """
        assert valkey_budget.api_fits, (
            f"{valkey_budget.cluster}: API pool insufficient for "
            f"{valkey_budget.target_users} users × {valkey_budget.ops_per_user} ops. "
            f"Demand: {valkey_budget.user_stream_demand} streams "
            f"(need {valkey_budget.api_required} with "
            f"{COMMAND_HEADROOM_FRACTION:.0%} headroom). "
            f"Supply: {valkey_budget.api_pool_supply} "
            f"({valkey_budget.entmoot_replicas} API replicas × "
            f"{valkey_budget.pool_size} pool_size). "
            f"Fix: increase ENTMOOT_VALKEY_POOL_SIZE or add entmoot replicas."
        )

    def test_worker_pool_fits_concurrent_jobs(
        self, valkey_budget: ValkeyCapacityBudget
    ):
        """Worker pool_size must fit concurrent job connections.

        Each in-flight job holds ~{CONNECTIONS_PER_JOB} connections for event
        publishing, lifecycle hset, and tool calls. Pool must accommodate
        (concurrency × connections_per_job) + headroom.
        """
        assert valkey_budget.worker_pool_fits, (
            f"{valkey_budget.cluster}: Worker pool_size insufficient for "
            f"concurrency={valkey_budget.worker_concurrency}. "
            f"Demand: {valkey_budget.worker_pool_demand} connections "
            f"({valkey_budget.worker_concurrency} concurrent jobs × "
            f"{CONNECTIONS_PER_JOB} conn/job). "
            f"Current pool_size={valkey_budget.pool_size}. "
            f"Fix: increase ENTMOOT_VALKEY_POOL_SIZE or reduce "
            f"ENTMOOT_WORKER_CONCURRENCY."
        )


class TestValkeyMemoryCapacity:
    """Validate Valkey memory can support total connection count."""

    def test_connections_fit_within_memory(self, valkey_budget: ValkeyCapacityBudget):
        """Total connection memory must fit within Valkey's usable memory.

        Each pool connection uses ~10KB for client buffers. Worker pub/sub
        connections use ~50KB due to subscription output buffers. Valkey
        reserves memory for AOF rewrite and keyspace data.
        """
        assert valkey_budget.memory_fits, (
            f"{valkey_budget.cluster}: connection memory "
            f"({valkey_budget.memory_for_connections / 1024 / 1024:.1f}Mi) "
            f"exceeds usable budget "
            f"({valkey_budget.available_memory / 1024 / 1024:.1f}Mi of "
            f"{valkey_budget.memory_limit_bytes / 1024 / 1024:.0f}Mi). "
            f"Total connections: {valkey_budget.total_connections}. "
            f"Fix: increase valkey.resources.limits.memory (helm/fangorn-data "
            f"locally)."
        )


class TestValkeyMaxClients:
    """Validate total connections stay within Valkey maxclients."""

    def test_connections_within_maxclients(self, valkey_budget: ValkeyCapacityBudget):
        """Total connections must not exceed Valkey's maxclients limit.

        Default maxclients is 10000 for both local Valkey and ElastiCache
        Serverless. Exceeding this causes connection refused errors.
        """
        assert valkey_budget.maxclients_fits, (
            f"{valkey_budget.cluster}: total connections "
            f"({valkey_budget.total_connections}) exceed maxclients "
            f"({DEFAULT_MAX_CLIENTS}). "
            f"Fix: reduce replicas × pool_size or configure maxclients."
        )
